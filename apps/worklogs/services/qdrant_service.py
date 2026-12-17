"""
Qdrant Vector Service for FreelanceFlow Worklogs.

Maintains isolated vector collections per contract per freelancer:
    collection_name = contract_{contract_id}_fl_{freelancer_id}

Strict Architecture Rules:
- Project Foundation: stores project_scope + proposal_approach on contract activation.
- Milestone Memory: stores compact 3-4 line milestone_summary points when each milestone is
  approved & submitted (built from the freelancer's final edited draft).
- Client Revisions: stores client_feedback when revisions are requested.
- End-of-Contract Cleanup: deletes the entire Qdrant collection when the contract finishes or
  terminates while PostgreSQL & Azure Blob preserve permanent audit history.
- Fail-Fast Policy: missing credentials, embedding failures, or Qdrant HTTP errors raise
  explicit RuntimeError exceptions (no silent local/PostgreSQL fallbacks).
"""
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional

import requests
from django.conf import settings
from django.utils import timezone

from apps.bidding.models import Contract
from apps.worklogs.models import QdrantCollection

logger = logging.getLogger(__name__)

# Vector dimension for Google Gemini gemini-embedding-001
EMBEDDING_DIM = 3072


def sanitize_sensitive_data(text: str) -> str:
    """
    Strips credit card numbers, API/bearer tokens, private keys, and password assignments
    before sending text to embeddings or external LLM providers.
    """
    if not text:
        return ""
    text = re.sub(r"\b(?:\d[ -]*?){13,19}\b", "[REDACTED_CARD]", text)
    text = re.sub(r"(?:rzp_[a-zA-Z0-9_]+|Bearer\s+[a-zA-Z0-9_\-\.]+|sk-[a-zA-Z0-9]{20,})", "[REDACTED_TOKEN]", text)
    text = re.sub(r"-----BEGIN[ A-Z_-]+PRIVATE KEY-----[\s\S]+?-----END[ A-Z_-]+PRIVATE KEY-----", "[REDACTED_KEY]", text)
    text = re.sub(r"(?:password|passwd|secret)\s*[:=]\s*\S+", "[REDACTED_SECRET]", text, flags=re.IGNORECASE)
    return text


class GeminiEmbeddingService:
    """
    Generates 3072-dimensional semantic embeddings via the Google Gemini Embeddings API.
    Fails loudly if GEMINI_API_KEY is missing or the API returns an error.
    """

    @classmethod
    def get_embedding(cls, text: str) -> List[float]:
        if not text or not text.strip():
            raise ValueError("Cannot generate embedding for empty text.")

        api_key = getattr(settings, "GEMINI_API_KEY", "")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured; cannot generate Qdrant embeddings.")

        model_name = getattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:embedContent?key={api_key}"
        payload = {"content": {"parts": [{"text": text.strip()}]}}

        try:
            resp = requests.post(url, json=payload, timeout=10)
        except Exception as exc:
            raise RuntimeError(f"Gemini Embedding request failed: {exc}") from exc

        if resp.status_code != 200:
            raise RuntimeError(
                f"Gemini Embedding API returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        data = resp.json()
        values = data.get("embedding", {}).get("values", [])
        if not values:
            raise RuntimeError("Gemini Embedding API returned empty vector values.")

        if len(values) < EMBEDDING_DIM:
            return values + [0.0] * (EMBEDDING_DIM - len(values))
        return values[:EMBEDDING_DIM]


# Backward-compatible alias for imports/tests
FastEmbeddingService = GeminiEmbeddingService


class QdrantClientWrapper:
    """
    Fail-fast REST client for Qdrant Cloud collections, upserts, search, and scrolling.
    """

    def __init__(self):
        self.url = getattr(settings, "QDRANT_URL", "").rstrip("/")
        self.api_key = getattr(settings, "QDRANT_API_KEY", "")

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.api_key)

    def _require_configured(self) -> None:
        if not self.is_configured:
            raise RuntimeError("QDRANT_URL and QDRANT_API_KEY must be configured.")

    def _make_request(
        self,
        endpoint: str,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
        *,
        allow_not_found: bool = False,
    ) -> Optional[Dict[str, Any]]:
        self._require_configured()
        url = f"{self.url}{endpoint}"
        headers = {
            "Content-Type": "application/json",
            "api-key": self.api_key,
        }

        try:
            method_upper = method.upper()
            if method_upper == "GET":
                resp = requests.get(url, headers=headers, timeout=10)
            elif method_upper == "PUT":
                resp = requests.put(url, headers=headers, json=payload, timeout=10)
            elif method_upper == "POST":
                resp = requests.post(url, headers=headers, json=payload, timeout=10)
            elif method_upper == "DELETE":
                resp = requests.delete(url, headers=headers, timeout=10)
            else:
                resp = requests.request(method_upper, url, headers=headers, json=payload, timeout=10)
        except Exception as exc:
            raise RuntimeError(f"Qdrant connection error on {method} {endpoint}: {exc}") from exc

        if allow_not_found and resp.status_code == 404:
            return None
        if resp.status_code in (200, 201):
            return resp.json() if resp.text else {"status": "ok"}
        if resp.status_code == 409:
            return {"status": "already_exists"}

        raise RuntimeError(
            f"Qdrant HTTP {resp.status_code} on {method} {endpoint}: {resp.text[:300]}"
        )

    def ensure_collection(self, collection_name: str) -> bool:
        """Create collection if absent or recreate if vector dimension mismatches."""
        check = self._make_request(
            f"/collections/{collection_name}",
            method="GET",
            allow_not_found=True,
        )
        if check and check.get("result"):
            res = check.get("result", {})
            existing_size = (
                res.get("config", {}).get("params", {}).get("vectors", {}).get("size")
            )
            if existing_size == EMBEDDING_DIM and res.get("status") in ["green", "yellow", "ok"]:
                return True
            if existing_size and existing_size != EMBEDDING_DIM:
                logger.info(
                    "Recreating collection %s for dimension %s -> %s",
                    collection_name,
                    existing_size,
                    EMBEDDING_DIM,
                )
                self._make_request(
                    f"/collections/{collection_name}",
                    method="DELETE",
                    allow_not_found=True,
                )

        payload = {"vectors": {"size": EMBEDDING_DIM, "distance": "Cosine"}}
        res = self._make_request(f"/collections/{collection_name}", method="PUT", payload=payload)
        if not (res and (res.get("result") is True or res.get("status") in ["ok", "already_exists"])):
            raise RuntimeError(f"Failed to create Qdrant collection '{collection_name}': {res}")
        return True

    def delete_collection(self, collection_name: str) -> bool:
        """Delete collection from Qdrant Cloud to free 100% of vector storage."""
        res = self._make_request(
            f"/collections/{collection_name}",
            method="DELETE",
            allow_not_found=True,
        )
        if res is None:
            return True
        return bool(res.get("result") is True or res.get("status") in ["ok", "completed"])

    def upsert_points(self, collection_name: str, points: List[Dict[str, Any]]) -> bool:
        """Upsert vector points into collection."""
        if not points:
            return True
        res = self._make_request(
            f"/collections/{collection_name}/points?wait=true",
            method="PUT",
            payload={"points": points},
        )
        status_val = (res or {}).get("result", {}).get("status") if isinstance((res or {}).get("result"), dict) else None
        if status_val not in ("completed", "acknowledged") and (res or {}).get("status") != "ok":
            raise RuntimeError(f"Qdrant upsert failed for '{collection_name}': {res}")
        return True

    def search_points(self, collection_name: str, vector: List[float], limit: int = 5) -> List[Dict[str, Any]]:
        """Semantic nearest-neighbor search in collection."""
        payload = {
            "vector": vector,
            "limit": limit,
            "with_payload": True,
        }
        res = self._make_request(
            f"/collections/{collection_name}/points/search",
            method="POST",
            payload=payload,
        )
        result = (res or {}).get("result")
        return result if isinstance(result, list) else []

    def scroll_points(self, collection_name: str, limit: int = 30) -> List[Dict[str, Any]]:
        """Retrieve stored memory points for an isolated contract collection without re-embedding."""
        res = self._make_request(
            f"/collections/{collection_name}/points/scroll",
            method="POST",
            payload={"limit": limit, "with_payload": True, "with_vector": False},
            allow_not_found=True,
        )
        if not res:
            return []
        result = res.get("result", {})
        if isinstance(result, dict) and isinstance(result.get("points"), list):
            return result["points"]
        return []


def get_collection_name(contract_id: int, freelancer_id: int) -> str:
    """Format isolated collection name per contract and freelancer."""
    return f"contract_{contract_id}_fl_{freelancer_id}"


def delete_contract_collection(contract_id: int) -> bool:
    """
    Deletes the Qdrant vector collection for a completed or terminated contract
    to free 100% of vector storage while preserving PostgreSQL & Azure audit history.
    """
    try:
        contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found during Qdrant cleanup.") from exc

    collection_name = get_collection_name(contract.id, contract.bid.freelancer.id)
    qdrant = QdrantClientWrapper()
    qdrant.delete_collection(collection_name)
    logger.info("Deleted Qdrant vector collection %s for closed contract #%s", collection_name, contract_id)

    QdrantCollection.objects.filter(contract=contract).update(
        is_initialized=False,
        vectors_count=0,
        last_synced_at=timezone.now(),
    )
    return True


def summarize_project_description(description: str) -> str:
    """Creates a proportional technical summary from project description within a 1,000-char budget."""
    if not description:
        return ""
    cleaned = description.strip()
    if len(cleaned) <= 1200:
        return cleaned

    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    summary_parts = []
    total_len = 0
    max_len = 1000

    for line in lines:
        if total_len + len(line) <= max_len:
            summary_parts.append(line)
            total_len += len(line) + 1
        else:
            remaining = max_len - total_len
            if remaining > 50:
                summary_parts.append(line[:remaining].rstrip() + "...")
            break

    return "\n".join(summary_parts) if summary_parts else cleaned[:1000]


def compress_milestone_summary(
    milestone_number: int,
    milestone_title: str,
    edited_summary: str,
    deliverables: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Deterministically compresses a freelancer's approved & edited milestone report into
    a compact 3-4 line summary ($0 extra LLM cost) for Qdrant continuity in later milestones.
    """
    clean_title = sanitize_sensitive_data(milestone_title or f"Milestone {milestone_number}").strip()
    clean_body = sanitize_sensitive_data(edited_summary or "").strip()

    # Take first 3 sentences or cap to ~360 characters cleanly
    sentences = re.split(r"(?<=[.!?])\s+", clean_body) if clean_body else []
    compact_sentences: List[str] = []
    total_chars = 0
    for sentence in sentences[:3]:
        s = sentence.strip()
        if not s:
            continue
        if total_chars + len(s) <= 360:
            compact_sentences.append(s)
            total_chars += len(s) + 1
        else:
            break
    summary_excerpt = " ".join(compact_sentences) if compact_sentences else clean_body[:360].strip()

    deliv_titles = [
        sanitize_sensitive_data(str(item.get("title", "")).strip())
        for item in (deliverables or [])
        if isinstance(item, dict) and item.get("title")
    ]
    deliv_line = f"\nShipped Deliverables: {', '.join(deliv_titles[:6])}" if deliv_titles else ""

    return (
        f"Completed Milestone {milestone_number} ({clean_title}):\n"
        f"{summary_excerpt}"
        f"{deliv_line}"
    ).strip()


def initialize_collection(contract_id: int) -> bool:
    """
    Initializes isolated Qdrant collection with the 1st foundation context
    (project_scope + proposal_approach). Fails loudly on Qdrant/embedding errors.
    """
    try:
        contract = (
            Contract.objects.select_related("bid__project__client", "bid__freelancer")
            .prefetch_related("bid__project__skills")
            .get(id=contract_id)
        )
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found for Qdrant initialization.") from exc

    freelancer_id = contract.bid.freelancer.id
    collection_name = get_collection_name(contract.id, freelancer_id)
    project = contract.bid.project

    qdrant = QdrantClientWrapper()
    qdrant.ensure_collection(collection_name)

    points: List[Dict[str, Any]] = []
    summary_text = summarize_project_description(project.description)

    raw_skills = list(project.skills.values_list("skill_name", flat=True)) if hasattr(project, "skills") else []
    skills_text = ", ".join(raw_skills) if raw_skills else "General"

    project_doc = sanitize_sensitive_data(
        f"Project: {project.title}\n"
        f"Category: {getattr(project, 'category', 'General')} | Skills: {skills_text}\n"
        f"Technical Summary & Scope:\n{summary_text}"
    )
    points.append({
        "id": 1,
        "vector": GeminiEmbeddingService.get_embedding(project_doc),
        "payload": {
            "type": "project_scope",
            "title": project.title,
            "text": project_doc,
            "contract_id": contract.id,
        },
    })

    if contract.bid and contract.bid.cover_letter:
        bid_snippet = sanitize_sensitive_data(contract.bid.cover_letter.strip()[:400])
        bid_doc = f"Agreed Proposal Approach: {bid_snippet}"
        points.append({
            "id": 2,
            "vector": GeminiEmbeddingService.get_embedding(bid_doc),
            "payload": {
                "type": "proposal_approach",
                "text": bid_doc,
                "contract_id": contract.id,
            },
        })

    qdrant.upsert_points(collection_name, points)

    QdrantCollection.objects.update_or_create(
        contract=contract,
        defaults={
            "collection_name": collection_name,
            "is_initialized": True,
            "vectors_count": len(points),
            "last_synced_at": timezone.now(),
        },
    )
    logger.info("Qdrant collection %s initialized with %s points", collection_name, len(points))
    return True


def upsert_milestone_summary(
    contract_id: int,
    milestone_id: int,
    milestone_number: int,
    milestone_title: str,
    edited_summary: str,
    deliverables: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """
    Compresses an approved/submitted milestone report and upserts it into the contract's
    Qdrant collection so subsequent milestones retain full technical continuity at minimal cost.
    """
    try:
        contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found for milestone summary vectorization.") from exc

    collection_name = get_collection_name(contract.id, contract.bid.freelancer.id)
    qdrant = QdrantClientWrapper()
    qdrant.ensure_collection(collection_name)

    summary_doc = compress_milestone_summary(
        milestone_number=milestone_number,
        milestone_title=milestone_title,
        edited_summary=edited_summary,
        deliverables=deliverables,
    )
    point_id = 1_000_000 + int(milestone_id)
    vector = GeminiEmbeddingService.get_embedding(summary_doc)
    payload = {
        "type": "milestone_summary",
        "contract_id": contract.id,
        "milestone_id": int(milestone_id),
        "milestone_number": int(milestone_number),
        "title": milestone_title,
        "text": summary_doc,
        "updated_at": timezone.now().isoformat(),
    }

    qdrant.upsert_points(collection_name, [{"id": point_id, "vector": vector, "payload": payload}])

    stored_points = qdrant.scroll_points(collection_name, limit=50)
    QdrantCollection.objects.update_or_create(
        contract=contract,
        defaults={
            "collection_name": collection_name,
            "is_initialized": True,
            "vectors_count": len(stored_points) or 1,
            "last_synced_at": timezone.now(),
        },
    )
    return True


def query_context(contract_id: int, query_text: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """
    Fail-fast semantic search on Qdrant for a contract collection.
    """
    try:
        contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found.") from exc

    collection_name = get_collection_name(contract.id, contract.bid.freelancer.id)
    qdrant = QdrantClientWrapper()
    query_vector = GeminiEmbeddingService.get_embedding(query_text)
    results = qdrant.search_points(collection_name, query_vector, limit=top_k)

    return [
        {
            "score": item.get("score", 0.0),
            "type": item.get("payload", {}).get("type", "context"),
            "text": item.get("payload", {}).get("text", ""),
            "title": item.get("payload", {}).get("title", ""),
        }
        for item in results
        if item.get("payload")
    ]


def fetch_contract_memory(
    contract_id: int,
    current_milestone_number: int,
    query_text: str,
) -> Dict[str, Any]:
    """
    Retrieves isolated contract memory strictly from Qdrant:
    - Auto-initializes collection via Qdrant + Gemini if missing for an active contract.
    - Returns initial foundation context (project_scope + proposal_approach),
      ordered summaries of completed prior milestones (1..M-1), semantic matches,
      and client feedback points.
    Fails loudly if Qdrant or Gemini embeddings are unavailable.
    """
    try:
        contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found.") from exc

    collection_name = get_collection_name(contract.id, contract.bid.freelancer.id)
    qdrant = QdrantClientWrapper()
    qdrant.ensure_collection(collection_name)

    points = qdrant.scroll_points(collection_name, limit=50)
    if not points:
        initialize_collection(contract_id)
        points = qdrant.scroll_points(collection_name, limit=50)

    foundation_items: List[Dict[str, Any]] = []
    prior_milestones: List[Dict[str, Any]] = []
    feedback_items: List[Dict[str, Any]] = []

    for pt in points:
        payload = pt.get("payload") or {}
        ptype = payload.get("type", "context")
        if ptype in ("project_scope", "proposal_approach"):
            foundation_items.append(payload)
        elif ptype == "milestone_summary":
            m_num = int(payload.get("milestone_number") or 0)
            if m_num < current_milestone_number:
                prior_milestones.append(payload)
        elif ptype == "client_feedback":
            feedback_items.append(payload)

    prior_milestones.sort(key=lambda item: int(item.get("milestone_number") or 0))
    semantic_matches = query_context(contract_id, query_text, top_k=5) if query_text.strip() else []

    return {
        "foundation": foundation_items,
        "prior_milestones": prior_milestones,
        "client_feedback": feedback_items[-3:],
        "semantic_matches": semantic_matches,
    }


def add_feedback(
    contract_id: int,
    feedback_text: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Vectorizes sanitized client revision/feedback notes into Qdrant.
    Fails loudly if Qdrant or Gemini embeddings fail.
    """
    if not feedback_text or not feedback_text.strip():
        raise ValueError("Feedback text cannot be empty.")

    try:
        contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found.") from exc

    collection_name = get_collection_name(contract.id, contract.bid.freelancer.id)
    qdrant = QdrantClientWrapper()
    qdrant.ensure_collection(collection_name)

    clean_feedback = sanitize_sensitive_data(feedback_text.strip())
    point_id = int(
        hashlib.md5(f"{clean_feedback}_{timezone.now().isoformat()}".encode("utf-8")).hexdigest()[:8],
        16,
    )
    vector = GeminiEmbeddingService.get_embedding(clean_feedback)
    payload = {
        "type": "client_feedback",
        "text": f"Client Revision Feedback: {clean_feedback}",
        "contract_id": contract.id,
        **(metadata or {}),
    }

    qdrant.upsert_points(collection_name, [{"id": point_id, "vector": vector, "payload": payload}])
    return True
