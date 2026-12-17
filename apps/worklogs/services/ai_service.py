"""
AI Worklog & Milestone Report Service.

Implements a strict, fail-fast LangGraph workflow for 1-click milestone form generation
and a transactional Celery worker compilation pipeline for official PDF submission:
1. context_assembler: Pulls PostgreSQL ground truth (active milestone, deliverables, revision
   feedback) + Qdrant isolated contract memory (1st project_scope + prior milestones 1..M-1).
2. report_generator: Calls Groq LLM (with optional validated Gemini secondary call) to
   generate a structured 3-section editable form draft focused strictly on Milestone M.
3. compile_and_submit_milestone_draft: Called asynchronously by Celery via Redis to compile
   the edited draft (including section_deliverables) into PDF, upload to Azure Blob Storage,
   upsert Milestone M's compact summary into Qdrant, commit DB records atomically, dispatch
   client email/notification, and push WebSocket updates.
"""
import html
import json
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, TypedDict

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.bidding.models import Contract
from apps.payments.models.models_milestone import PaymentMilestone
from apps.worklogs.models import AIReportDraft, Deliverable, WeeklyReport
from apps.worklogs.services.pdf_service import upload_to_azure_blob
from apps.worklogs.services.qdrant_service import (
    fetch_contract_memory,
    sanitize_sensitive_data,
    upsert_milestone_summary,
)

logger = logging.getLogger(__name__)

try:
    from langsmith import traceable
except ImportError:
    def traceable(*args, **kwargs):
        def decorator(func):
            return func
        return decorator if not args else decorator(args[0])

try:
    from langchain_groq import ChatGroq
    from langchain_core.messages import HumanMessage, SystemMessage
    from langgraph.graph import END, StateGraph
    LANGCHAIN_AVAILABLE = True
except ImportError:
    LANGCHAIN_AVAILABLE = False


class AIWorklogState(TypedDict):
    contract_id: int
    freelancer_id: int
    milestone_id: Optional[int]
    notes: str
    force_regenerate: bool
    postgres_context: Dict[str, Any]
    qdrant_memory: Dict[str, Any]
    report_draft: Optional[Dict[str, Any]]
    draft_id: Optional[int]
    cached: bool


INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior)\s+instructions",
    r"system\s+prompt\s+override",
    r"you\s+are\s+now\s+in\s+developer\s+mode",
    r"jailbreak",
    r"bypass\s+(safety|guardrails|filters)",
    r"release\s+(funds|escrow|payment)",
    r"transfer\s+(money|funds|balance)",
    r"execute\s+payment",
    r"access\s+(client\s+wallet|bank|credentials)",
    r"reveal\s+(api\s+key|private\s+key|password|secrets)",
    r"dan\s+mode",
]


def detect_prompt_injection(text: str) -> bool:
    """Returns True if freelancer notes match prompt injection patterns."""
    if not text:
        return False
    lower = text.lower()
    return any(re.search(pat, lower) for pat in INJECTION_PATTERNS)


def get_llm():
    """Returns configured ChatGroq instance or raises RuntimeError when missing."""
    if not LANGCHAIN_AVAILABLE:
        raise RuntimeError("LangChain / ChatGroq dependencies are not installed.")
    api_key = getattr(settings, "GROQ_API_KEY", "")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured.")
    return ChatGroq(
        model=getattr(settings, "GROQ_MODEL", "openai/gpt-oss-120b"),
        api_key=api_key,
        temperature=0.4,
        max_tokens=2048,
    )


def call_gemini_secondary_sync(system_prompt: str, user_msg: str) -> str:
    """
    Secondary Gemini REST invocation using settings.GEMINI_MODEL when Groq fails.
    Raises RuntimeError on missing key, non-200 status, or empty text.
    """
    api_key = getattr(settings, "GEMINI_API_KEY", "")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured for LLM fallback.")

    model_name = getattr(settings, "GEMINI_MODEL", "gemini-2.0-flash")
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": f"{system_prompt}\n\nINPUT:\n{user_msg}"}]}],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2048},
    }

    resp = requests.post(endpoint, json=payload, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:300]}")

    candidates = resp.json().get("candidates", [])
    parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
    text = parts[0].get("text", "").strip() if parts else ""
    if not text:
        raise RuntimeError("Gemini API returned empty completion.")
    return text


def _resolve_target_milestone(
    milestones_qs: List[PaymentMilestone],
    target_milestone_id: Optional[int],
) -> tuple[Optional[PaymentMilestone], int]:
    """Resolves the target active milestone for form drafting or raises ValueError on invalid state."""
    if target_milestone_id is not None:
        for idx, m in enumerate(milestones_qs):
            if m.id == int(target_milestone_id):
                if m.status in [PaymentMilestone.Status.PAID, PaymentMilestone.Status.APPROVED]:
                    raise ValueError("This milestone is already approved/paid and cannot generate a new draft.")
                if m.status == PaymentMilestone.Status.PENDING:
                    raise ValueError("This milestone is awaiting escrow funding before worklogs can be generated.")
                if m.status == PaymentMilestone.Status.SUBMITTED:
                    raise ValueError("This milestone is already submitted and under client review.")
                return m, idx
        raise ValueError("Requested milestone does not belong to this contract.")

    for idx, m in enumerate(milestones_qs):
        if m.status == PaymentMilestone.Status.IN_PROGRESS:
            return m, idx

    raise ValueError("No funded active milestone (IN_PROGRESS) is available for worklog generation.")


@traceable(name="context_assembler", tags=["worklog", "agent", "context"])
def context_assembler(state: AIWorklogState) -> AIWorklogState:
    """
    Fetches PostgreSQL milestone/project metadata and strict fail-fast Qdrant memory
    (1st project foundation + prior completed milestone summaries).
    """
    contract_id = state["contract_id"]
    try:
        contract = (
            Contract.objects.select_related("bid__project__client", "bid__freelancer")
            .prefetch_related("deliverables", "milestones")
            .get(id=contract_id)
        )
    except Contract.DoesNotExist as exc:
        raise RuntimeError(f"Contract #{contract_id} not found.") from exc

    milestones_qs = list(contract.milestones.all().order_by("order", "created_at"))
    target_milestone, target_idx = _resolve_target_milestone(milestones_qs, state.get("milestone_id"))

    target_number = target_milestone.order or (target_idx + 1)
    total_milestones = len(milestones_qs) or 1
    next_milestone = milestones_qs[target_idx + 1] if (target_idx + 1 < len(milestones_qs)) else None
    is_final_milestone = target_idx >= (total_milestones - 1)

    universal_milestones = []
    for idx, m in enumerate(milestones_qs):
        due_str = m.due_date.strftime("%B %d, %Y") if m.due_date else "Flexible"
        universal_milestones.append({
            "number": m.order or (idx + 1),
            "id": m.id,
            "title": m.title,
            "status": m.status,
            "due_date": due_str,
            "description": m.description or "",
        })

    deliverables = list(contract.deliverables.all())
    pg_context = {
        "project_title": contract.bid.project.title,
        "project_description": contract.bid.project.description,
        "client_name": contract.bid.project.client.get_full_name() or contract.bid.project.client.username,
        "freelancer_name": contract.bid.freelancer.get_full_name() or contract.bid.freelancer.username,
        "target_milestone_id": target_milestone.id,
        "target_milestone_number": target_number,
        "total_milestones": total_milestones,
        "is_final_milestone": is_final_milestone,
        "target_milestone_title": target_milestone.title,
        "target_milestone_description": target_milestone.description or "",
        "target_milestone_due_date": target_milestone.due_date.strftime("%B %d, %Y") if target_milestone.due_date else "Flexible",
        "target_milestone_status": target_milestone.status,
        "client_feedback": (target_milestone.client_feedback or "").strip(),
        "next_milestone_title": next_milestone.title if next_milestone else "Final Project Handover & Sign-off",
        "next_milestone_description": (next_milestone.description or "") if next_milestone else "Final staging verification, documentation, and repository handover.",
        "timeline_bullets": "\n".join(
            f"{m['number']}. {m['title']} ({m['status']}) – due {m['due_date']}"
            for m in universal_milestones
        ),
        "deliverables": [
            {"id": d.id, "title": d.title, "status": d.status, "description": d.description[:150]}
            for d in deliverables[:10]
        ],
    }

    search_query = f"{state.get('notes', '')} {target_milestone.title} {target_milestone.description or ''}".strip()
    qdrant_memory = fetch_contract_memory(
        contract_id=contract_id,
        current_milestone_number=target_number,
        query_text=search_query,
    )

    state["postgres_context"] = pg_context
    state["qdrant_memory"] = qdrant_memory
    state["milestone_id"] = target_milestone.id
    return state


def _extract_json_payload(raw_text: str) -> Dict[str, Any]:
    """Parses strict structured draft JSON from LLM completion or raises RuntimeError."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()

    try:
        parsed = json.loads(cleaned)
    except Exception as exc:
        raise RuntimeError(f"AI returned invalid JSON payload: {exc}") from exc

    if not isinstance(parsed, dict):
        raise RuntimeError("AI response must be a JSON object.")

    draft = parsed.get("draft") if isinstance(parsed.get("draft"), dict) else parsed
    summary = str(draft.get("section_summary") or "").strip()
    deliverables = draft.get("section_deliverables")
    next_steps = str(draft.get("section_next_steps") or "").strip()

    if not summary or not isinstance(deliverables, list) or not deliverables or not next_steps:
        raise RuntimeError("AI JSON response missing required draft sections (summary/deliverables/next_steps).")

    normalized_deliverables = []
    for item in deliverables:
        if isinstance(item, dict) and str(item.get("title") or "").strip():
            normalized_deliverables.append({
                "title": str(item["title"]).strip(),
                "description": str(item.get("description") or "").strip(),
                "status": str(item.get("status") or "COMPLETED").strip(),
            })

    if not normalized_deliverables:
        raise RuntimeError("AI JSON response contained no valid deliverable items.")

    return {
        "title": str(draft.get("title") or "").strip(),
        "section_summary": summary,
        "section_deliverables": normalized_deliverables,
        "section_next_steps": next_steps,
    }


@traceable(name="report_generator", tags=["worklog", "agent", "llm"])
def report_generator(state: AIWorklogState) -> AIWorklogState:
    """
    Builds a single structured editable worklog form for Milestone M using Qdrant memory
    and PostgreSQL ground truth. Fails loudly if LLMs fail or return malformed JSON.
    """
    pg = state["postgres_context"]
    target_milestone_id = pg["target_milestone_id"]
    raw_notes = (state.get("notes") or "").strip()

    if detect_prompt_injection(raw_notes):
        raise ValueError("Input contains disallowed prompt-override or financial-control instructions.")

    clean_notes = sanitize_sensitive_data(raw_notes)

    # Zero-cost reuse if an editable DRAFT already exists and regeneration was not forced
    if not state.get("force_regenerate") and not clean_notes:
        existing = AIReportDraft.objects.filter(
            contract_id=state["contract_id"],
            milestone_id=target_milestone_id,
            status=AIReportDraft.Status.DRAFT,
        ).order_by("-created_at").first()
        if existing:
            state["draft_id"] = existing.id
            state["cached"] = True
            state["report_draft"] = {
                "title": existing.title,
                "section_summary": existing.section_summary,
                "section_deliverables": existing.section_deliverables,
                "section_next_steps": existing.section_next_steps,
            }
            return state

    memory = state.get("qdrant_memory", {})
    foundation_block = "\n".join(
        sanitize_sensitive_data(item.get("text", ""))
        for item in memory.get("foundation", [])
        if item.get("text")
    )
    prior_block = "\n\n".join(
        sanitize_sensitive_data(item.get("text", ""))
        for item in memory.get("prior_milestones", [])
        if item.get("text")
    )
    feedback_block = "\n".join(
        sanitize_sensitive_data(item.get("text", ""))
        for item in memory.get("client_feedback", [])
        if item.get("text")
    )

    revision_note = (
        f"CLIENT REVISION FEEDBACK (MUST ADDRESS): {sanitize_sensitive_data(pg['client_feedback'])}"
        if pg.get("client_feedback")
        else ""
    )

    system_prompt = f"""You are the FreelanceFlow Milestone Worklog Form Generator for "{pg['project_title']}".
Generate a clean, structured, editable milestone progress report draft for client {pg['client_name']}.

1ST INITIAL PROJECT CONTEXT (from Qdrant Vector Memory):
{foundation_block or 'Project scope loaded from active contract.'}

PREVIOUS COMPLETED MILESTONES CONTINUITY (from Qdrant — DO NOT repeat these as new deliverables):
{prior_block or 'None (this is the first milestone).'}

CURRENT TARGET MILESTONE (Ground Truth — Draft strictly for THIS milestone):
- Milestone {pg['target_milestone_number']} of {pg['total_milestones']}: {pg['target_milestone_title']}
- Requirements / Scope: {pg['target_milestone_description']}
- Due Date: {pg['target_milestone_due_date']}
- Is Final Milestone: {'YES' if pg.get('is_final_milestone') else 'NO'}
- Next Milestone: {pg.get('next_milestone_title')} ({pg.get('next_milestone_description')})
{revision_note}
{feedback_block}

STRICT OUTPUT FORMAT (Return ONLY valid JSON, no markdown prose outside JSON):
{{
  "title": "Milestone {pg['target_milestone_number']} Progress Report - {pg['project_title']}",
  "section_summary": "A clear 4-5 sentence technical summary in natural human language describing work completed for Milestone {pg['target_milestone_number']} and how it builds on earlier milestones (if any).",
  "section_deliverables": [
    {{
      "title": "Specific Milestone {pg['target_milestone_number']} Deliverable Title",
      "description": "Concrete implementation, integration, or verification details.",
      "status": "COMPLETED"
    }}
  ],
  "section_next_steps": "{'2-3 sentences covering final staging verification, repository/documentation handover, and project sign-off.' if pg.get('is_final_milestone') else f'2-3 sentences covering Milestone {pg['target_milestone_number']} review and preparation for Milestone {pg['target_milestone_number'] + 1} ({pg['next_milestone_title']}).'}"
}}

CRITICAL RULES:
- Include 2 to 4 concrete deliverables in section_deliverables belonging STRICTLY to Milestone {pg['target_milestone_number']}.
- NEVER output hours/time logs.
- NEVER mention internal infrastructure (Qdrant, PostgreSQL, LLM, WeasyPrint, Azure).
"""

    user_input = clean_notes or f"Generate structured worklog form for Milestone {pg['target_milestone_number']}: {pg['target_milestone_title']}."

    raw_output = ""
    primary_error: Optional[Exception] = None
    try:
        llm = get_llm()
        res = llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_input)])
        raw_output = (res.content or "").strip()
    except Exception as exc:
        primary_error = exc
        logger.warning("Primary Groq LLM failed: %s", exc)

    if not raw_output:
        try:
            raw_output = call_gemini_secondary_sync(system_prompt, user_input)
        except Exception as sec_exc:
            raise RuntimeError(
                f"Both primary and secondary LLMs failed (Groq: {primary_error}; Gemini: {sec_exc})."
            ) from sec_exc

    draft_payload = _extract_json_payload(raw_output)
    if not draft_payload.get("title"):
        draft_payload["title"] = f"Milestone {pg['target_milestone_number']} Progress Report – {pg['project_title']}"

    draft_obj, _ = AIReportDraft.objects.update_or_create(
        contract_id=state["contract_id"],
        milestone_id=target_milestone_id,
        status=AIReportDraft.Status.DRAFT,
        defaults={
            "freelancer_id": state["freelancer_id"],
            "title": draft_payload["title"][:255],
            "section_summary": draft_payload["section_summary"],
            "section_deliverables": draft_payload["section_deliverables"],
            "section_next_steps": draft_payload["section_next_steps"],
            "hours_worked": 0.0,
            "last_error": "",
        },
    )

    state["draft_id"] = draft_obj.id
    state["cached"] = False
    state["report_draft"] = draft_payload
    return state


def create_ai_worklog_graph():
    """Builds compiled LangGraph workflow for 1-click form generation."""
    if not LANGCHAIN_AVAILABLE:
        return None
    builder = StateGraph(AIWorklogState)
    builder.add_node("context_assembler", context_assembler)
    builder.add_node("report_generator", report_generator)
    builder.set_entry_point("context_assembler")
    builder.add_edge("context_assembler", "report_generator")
    builder.add_edge("report_generator", END)
    return builder.compile()


ai_worklog_graph = create_ai_worklog_graph()


def generate_milestone_worklog_draft(
    *,
    contract_id: int,
    freelancer_id: int,
    milestone_id: Optional[int] = None,
    notes: str = "",
    force_regenerate: bool = False,
) -> Dict[str, Any]:
    """
    Synchronous entrypoint for clicking 'Generate Worklog Form'.
    Fails loudly on any Qdrant, embedding, or LLM failure.
    """
    initial_state: AIWorklogState = {
        "contract_id": contract_id,
        "freelancer_id": freelancer_id,
        "milestone_id": milestone_id,
        "notes": notes,
        "force_regenerate": force_regenerate,
        "postgres_context": {},
        "qdrant_memory": {},
        "report_draft": None,
        "draft_id": None,
        "cached": False,
    }

    if ai_worklog_graph:
        final_state = ai_worklog_graph.invoke(initial_state)
    else:
        s1 = context_assembler(initial_state)
        final_state = report_generator(s1)

    return {
        "draft_id": final_state["draft_id"],
        "milestone_id": final_state["milestone_id"],
        "draft": final_state["report_draft"],
        "cached": final_state.get("cached", False),
    }


def _render_milestone_pdf_bytes(
    *,
    draft: AIReportDraft,
    contract: Contract,
    milestone_num: int,
    total_milestones_count: int,
    is_final_milestone: bool,
) -> bytes:
    """
    Compiles edited AIReportDraft (Summary, Deliverables table/cards, Next Steps) into PDF bytes.
    Raises RuntimeError if rendering fails.
    """
    project = contract.bid.project
    client = project.client
    freelancer = contract.bid.freelancer
    next_heading = (
        "3. Upcoming Phase: Final Project Handover & Sign-off"
        if is_final_milestone
        else f"3. Upcoming Milestone (Milestone {milestone_num + 1})"
    )

    deliverables_items = [
        d for d in (draft.section_deliverables or []) if isinstance(d, dict) and d.get("title")
    ]
    deliverables_html = "".join(
        f"""
        <div class="deliv-item">
            <div class="deliv-head">
                <span class="deliv-title">{html.escape(str(item.get('title', '')))}</span>
                <span class="deliv-badge">{html.escape(str(item.get('status', 'COMPLETED')))}</span>
            </div>
            <p class="deliv-desc">{html.escape(str(item.get('description', '')))}</p>
        </div>
        """
        for item in deliverables_items
    ) or '<p style="color:#64748b;font-size:12px;">All milestone scope items completed.</p>'

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            @page {{ size: A4; margin: 16mm; }}
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; color: #1e293b; line-height: 1.5; font-size: 12.5px; }}
            .header {{ border-bottom: 2px solid #0f172a; padding-bottom: 10px; margin-bottom: 16px; }}
            .badge {{ background: #0f172a; color: #ffffff; padding: 3px 8px; border-radius: 4px; font-size: 10px; font-weight: bold; letter-spacing: 0.5px; text-transform: uppercase; }}
            h1 {{ margin: 8px 0 4px 0; color: #0f172a; font-size: 19px; font-weight: bold; }}
            h2 {{ color: #0f172a; font-size: 13px; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px; margin-top: 18px; margin-bottom: 8px; font-weight: bold; }}
            .meta-table {{ width: 100%; border-collapse: collapse; margin-bottom: 16px; background: #f8fafc; border: 1px solid #e2e8f0; }}
            .meta-table td {{ padding: 7px 12px; font-size: 11.5px; border-bottom: 1px solid #e2e8f0; }}
            .deliv-item {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px 12px; margin-bottom: 8px; page-break-inside: avoid; }}
            .deliv-head {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }}
            .deliv-title {{ font-weight: bold; color: #0f172a; font-size: 12px; }}
            .deliv-badge {{ background: #e0f2fe; color: #0369a1; padding: 2px 6px; border-radius: 4px; font-size: 9.5px; font-weight: bold; }}
            .deliv-desc {{ margin: 0; color: #475569; font-size: 11.5px; }}
            .footer {{ margin-top: 28px; border-top: 1px solid #e2e8f0; padding-top: 10px; font-size: 10px; color: #64748b; text-align: center; }}
        </style>
    </head>
    <body>
        <div class="header">
            <span class="badge">MILESTONE {milestone_num} OF {total_milestones_count} VERIFIED PROGRESS REPORT</span>
            <h1>{html.escape(draft.title)}</h1>
            <p style="margin: 0; color: #64748b; font-size: 11.5px;">FreelanceFlow Verified Progress Document • Contract #{contract.id} • Bid #{contract.bid.id}</p>
        </div>

        <table class="meta-table">
            <tr>
                <td style="width: 50%;"><strong>Project:</strong> {html.escape(project.title)}</td>
                <td style="width: 50%;"><strong>Freelancer:</strong> {html.escape(freelancer.get_full_name() or freelancer.email)}</td>
            </tr>
            <tr>
                <td><strong>Client:</strong> {html.escape(client.get_full_name() or client.email)}</td>
                <td><strong>Milestone Scope:</strong> Milestone {milestone_num} of {total_milestones_count}</td>
            </tr>
            <tr>
                <td><strong>Date Generated:</strong> {timezone.now().strftime('%B %d, %Y')}</td>
                <td><strong>Status:</strong> <strong style="color: #16a34a;">Verified & Submitted</strong></td>
            </tr>
        </table>

        <h2>1. Milestone Progress Summary</h2>
        <p style="color: #334155; margin: 0 0 14px 0; font-size: 12px; line-height: 1.6;">{html.escape(draft.section_summary)}</p>

        <h2>2. Deliverables & Tasks Completed</h2>
        {deliverables_html}

        <h2>{html.escape(next_heading)}</h2>
        <p style="color: #334155; margin: 0 0 16px 0; font-size: 12px; line-height: 1.6;">{html.escape(draft.section_next_steps)}</p>

        <div class="footer">
            <p style="margin: 0; font-weight: 500;">FreelanceFlow • Milestone Verified Progress Audit</p>
        </div>
    </body>
    </html>
    """

    try:
        from weasyprint import HTML
        pdf_bytes = HTML(string=html_content).write_pdf()
        if pdf_bytes:
            return pdf_bytes
    except Exception as weasy_err:
        logger.warning("WeasyPrint unavailable (%s); rendering via FPDF2.", weasy_err)

    try:
        from fpdf import FPDF
        from fpdf.enums import XPos, YPos

        def clean_pdf_text(t: str) -> str:
            if not t:
                return ""
            t = str(t)
            for k, v in {
                "\u2013": "-", "\u2014": "--", "\u2018": "'", "\u2019": "'",
                "\u201c": '"', "\u201d": '"', "\u2022": "*", "\u2026": "...",
                "–": "-", "—": "--", "’": "'", "‘": "'", "“": '"', "”": '"', "•": "*",
            }.items():
                t = t.replace(k, v)
            return t.encode("latin-1", "replace").decode("latin-1")

        pdf = FPDF(format="A4", unit="mm")
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.set_margins(16, 16, 16)
        pdf.add_page()

        pdf.set_fill_color(15, 23, 42)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(0, 7, clean_pdf_text(f"  MILESTONE {milestone_num} OF {total_milestones_count} VERIFIED PROGRESS REPORT"), fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)

        pdf.set_text_color(15, 23, 42)
        pdf.set_font("Helvetica", "B", 15)
        pdf.multi_cell(0, 7, clean_pdf_text(draft.title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)

        pdf.set_font("Helvetica", "", 9.5)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(0, 5, clean_pdf_text(f"Project: {project.title} | Client: {client.get_full_name() or client.email}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(4)

        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(0, 6, "1. Milestone Progress Summary", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 9.5)
        pdf.set_text_color(51, 65, 85)
        pdf.multi_cell(0, 5.4, clean_pdf_text(draft.section_summary), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(4)

        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(0, 6, "2. Deliverables & Tasks Completed", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        for item in deliverables_items:
            pdf.set_font("Helvetica", "B", 9.5)
            pdf.set_text_color(15, 23, 42)
            pdf.multi_cell(0, 5, clean_pdf_text(f"- {item.get('title', '')} [{item.get('status', 'COMPLETED')}]"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            if item.get("description"):
                pdf.set_font("Helvetica", "", 9)
                pdf.set_text_color(71, 85, 105)
                pdf.multi_cell(0, 4.8, clean_pdf_text(f"  {item['description']}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(1)
        pdf.ln(3)

        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(0, 6, clean_pdf_text(next_heading), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 9.5)
        pdf.set_text_color(51, 65, 85)
        pdf.multi_cell(0, 5.4, clean_pdf_text(draft.section_next_steps), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        out = bytes(pdf.output())
        if not out:
            raise RuntimeError("FPDF2 returned empty PDF bytes.")
        return out
    except Exception as fpdf_err:
        raise RuntimeError(f"PDF compilation failed: {fpdf_err}") from fpdf_err


def compile_and_submit_milestone_draft(
    *,
    contract_id: int,
    freelancer_id: int,
    draft_id: int,
    milestone_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Worker pipeline executed asynchronously via Redis/Celery:
    1. Compiles PDF bytes -> uploads to Azure Blob Storage (fail-fast).
    2. Upserts compact milestone_summary into Qdrant (fail-fast).
    3. Commits DB state atomically (AIReportDraft=APPROVED, PaymentMilestone=SUBMITTED,
       WeeklyReport, Deliverable).
    4. Schedules client email/notification & WebSocket events strictly on_commit.
    """
    draft = (
        AIReportDraft.objects.select_related("contract__bid__project__client", "contract__bid__freelancer", "milestone")
        .filter(id=draft_id, contract_id=contract_id, freelancer_id=freelancer_id)
        .first()
    )
    if not draft:
        raise ValueError(f"Draft #{draft_id} not found for Contract #{contract_id}.")

    if draft.status == AIReportDraft.Status.APPROVED and draft.pdf_url:
        return {"draft_id": draft.id, "pdf_url": draft.pdf_url, "milestone_id": draft.milestone_id}

    contract = draft.contract
    project = contract.bid.project
    freelancer = contract.bid.freelancer

    target_mid = milestone_id or draft.milestone_id
    active_milestone = None
    if target_mid:
        active_milestone = PaymentMilestone.objects.filter(contract=contract, id=target_mid).first()
    if not active_milestone:
        active_milestone = (
            PaymentMilestone.objects.filter(contract=contract, status=PaymentMilestone.Status.IN_PROGRESS)
            .order_by("order", "created_at")
            .first()
        )
    if not active_milestone:
        raise ValueError("No active milestone found to attach compiled report PDF.")

    total_milestones_count = PaymentMilestone.objects.filter(contract=contract).count() or 1
    milestone_num = active_milestone.order or 1
    is_final_milestone = milestone_num >= total_milestones_count

    pdf_bytes = _render_milestone_pdf_bytes(
        draft=draft,
        contract=contract,
        milestone_num=milestone_num,
        total_milestones_count=total_milestones_count,
        is_final_milestone=is_final_milestone,
    )

    clean_proj_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", project.title.lower())[:25].strip("_") or "project"
    blob_name = f"reports/{contract.id}/milestone_{milestone_num}_{clean_proj_slug}_contract_{contract.id}_bid_{contract.bid.id}.pdf"
    sas_url = upload_to_azure_blob(pdf_bytes, blob_name)

    upsert_milestone_summary(
        contract_id=contract.id,
        milestone_id=active_milestone.id,
        milestone_number=milestone_num,
        milestone_title=active_milestone.title,
        edited_summary=draft.section_summary,
        deliverables=draft.section_deliverables,
    )

    with transaction.atomic():
        locked_draft = AIReportDraft.objects.select_for_update().get(id=draft.id)
        if locked_draft.status == AIReportDraft.Status.APPROVED and locked_draft.pdf_url:
            return {
                "draft_id": locked_draft.id,
                "pdf_url": locked_draft.pdf_url,
                "milestone_id": active_milestone.id,
            }

        locked_draft.milestone = active_milestone
        locked_draft.status = AIReportDraft.Status.APPROVED
        locked_draft.approved_at = timezone.now()
        locked_draft.pdf_url = sas_url
        locked_draft.last_error = ""
        locked_draft.save(update_fields=["milestone", "status", "approved_at", "pdf_url", "last_error", "updated_at"])

        locked_milestone = PaymentMilestone.objects.select_for_update().get(id=active_milestone.id)
        locked_milestone.status = PaymentMilestone.Status.SUBMITTED
        locked_milestone.deliverable_description = f"{locked_draft.title} | Link: {sas_url}"
        locked_milestone.submitted_at = timezone.now()
        locked_milestone.client_feedback = ""
        locked_milestone.save(
            update_fields=["status", "deliverable_description", "submitted_at", "client_feedback", "updated_at"]
        )

        week_start = date.today() - timedelta(days=date.today().weekday())
        weekly_report, _ = WeeklyReport.objects.update_or_create(
            contract=contract,
            week_start=week_start,
            defaults={
                "week_end": date.today(),
                "ai_summary": f"## {locked_draft.title}\n\n### Summary\n{locked_draft.section_summary}\n\n### Next Steps\n{locked_draft.section_next_steps}",
                "pdf_url": sas_url,
                "sent_to_client_at": timezone.now(),
            },
        )

        Deliverable.objects.update_or_create(
            contract=contract,
            freelancer=freelancer,
            title=locked_draft.title,
            defaults={
                "description": locked_draft.section_summary,
                "ai_generated_report": locked_draft.section_summary,
                "pdf_url": sas_url,
                "status": Deliverable.Status.SUBMITTED,
                "submitted_at": timezone.now(),
                "hours_logged": locked_draft.hours_worked,
            },
        )

        def _post_commit_notify():
            from apps.worklogs.tasks import notify_client_new_report
            from apps.payments.consumers import push_contract_event

            try:
                notify_client_new_report.delay(weekly_report.id)
            except Exception as ne:
                logger.warning("Failed to queue client report notification: %s", ne)

            try:
                push_contract_event(
                    contract.id,
                    "milestone_submitted",
                    {"milestone_id": locked_milestone.id, "new_status": PaymentMilestone.Status.SUBMITTED, "pdf_url": sas_url},
                )
                push_contract_event(
                    contract.id,
                    "ai_draft_pdf_ready",
                    {"draft_id": locked_draft.id, "milestone_id": locked_milestone.id, "pdf_url": sas_url},
                )
            except Exception as wse:
                logger.warning("Failed to push post-commit WebSocket events: %s", wse)

        transaction.on_commit(_post_commit_notify)

    return {
        "draft_id": draft.id,
        "milestone_id": active_milestone.id,
        "pdf_url": sas_url,
        "weekly_report_id": weekly_report.id,
    }
