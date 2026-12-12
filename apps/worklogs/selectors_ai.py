"""
Selectors for AI Worklog System.
Strict ORM rule: select_related/prefetch_related on every queryset touching related models.
"""
from typing import Dict, Any, Optional
from django.db.models import Sum
from apps.bidding.models import Contract
from apps.payments.models.models_milestone import PaymentMilestone
from apps.worklogs.models import (
    WorkLog,
    Deliverable,
    WeeklyReport,
    AIReportDraft,
)


def get_ai_context_bundle(contract_id: int, user_id: int) -> Optional[Dict[str, Any]]:
    """
    Assembles complete context bundle for the split-screen AI milestone workspace.
    """
    try:
        contract = (
            Contract.objects.select_related("bid__project__client", "bid__freelancer")
            .prefetch_related("deliverables", "milestones", "qdrant_collection")
            .get(id=contract_id)
        )
    except Contract.DoesNotExist:
        return None

    is_freelancer = contract.bid.freelancer_id == user_id
    is_client = contract.bid.project.client_id == user_id
    if not (is_freelancer or is_client):
        return None

    project = contract.bid.project
    client = project.client
    freelancer = contract.bid.freelancer

    deliverables = list(contract.deliverables.all().order_by("-created_at"))
    milestones_qs = list(contract.milestones.all().order_by("order", "created_at"))
    milestones = [
        {
            "id": m.id,
            "order": m.order,
            "title": m.title,
            "description": m.description,
            "status": m.status,
            "amount": str(m.amount),
            "due_date": m.due_date.isoformat() if m.due_date else None,
            "client_feedback": m.client_feedback or "",
            "deliverable_description": m.deliverable_description or "",
        }
        for m in milestones_qs
    ]

    total_hours = WorkLog.objects.filter(contract=contract).aggregate(total=Sum("hours_worked"))["total"] or 0
    approved_deliv_count = sum(1 for d in deliverables if d.status == Deliverable.Status.APPROVED)
    total_deliv_count = len(deliverables)

    stats = {
        "total_hours_logged": float(total_hours),
        "total_deliverables": total_deliv_count,
        "approved_deliverables": approved_deliv_count,
        "completion_rate": int((approved_deliv_count / total_deliv_count * 100)) if total_deliv_count > 0 else 0,
    }

    active_milestone_obj = (
        PaymentMilestone.objects.filter(
            contract=contract,
            status__in=[PaymentMilestone.Status.IN_PROGRESS, PaymentMilestone.Status.SUBMITTED],
        )
        .order_by("order", "created_at")
        .first()
    )
    if not active_milestone_obj:
        active_milestone_obj = (
            PaymentMilestone.objects.filter(contract=contract, status=PaymentMilestone.Status.PENDING)
            .order_by("order", "created_at")
            .first()
        )

    past_drafts = list(
        AIReportDraft.objects.filter(contract=contract, status=AIReportDraft.Status.APPROVED)
        .select_related("milestone")
        .order_by("-approved_at", "-created_at")[:15]
    )
    past_weekly = list(WeeklyReport.objects.filter(contract=contract).order_by("-week_start")[:10])

    previous_reports = []
    seen_urls = set()

    for d in past_drafts:
        if active_milestone_obj and d.milestone_id == active_milestone_obj.id:
            continue
        if d.pdf_url and d.pdf_url not in seen_urls:
            seen_urls.add(d.pdf_url)
            previous_reports.append({
                "id": d.id,
                "milestone_id": d.milestone_id,
                "milestone_title": d.milestone.title if d.milestone else "",
                "title": d.title,
                "created_at": d.created_at.isoformat(),
                "pdf_url": d.pdf_url,
                "hours_worked": float(d.hours_worked),
                "type": "Milestone Progress Report",
            })

    for w in past_weekly:
        if w.pdf_url and w.pdf_url not in seen_urls:
            seen_urls.add(w.pdf_url)
            previous_reports.append({
                "id": w.id,
                "milestone_id": None,
                "milestone_title": "",
                "title": f"Progress Report ({w.week_start} to {w.week_end})",
                "created_at": w.created_at.isoformat(),
                "pdf_url": w.pdf_url,
                "hours_worked": float(w.total_hours),
                "type": "Progress Report",
            })

    milestone_drafts = list(
        AIReportDraft.objects.filter(contract=contract, freelancer=freelancer)
        .exclude(status=AIReportDraft.Status.REJECTED)
        .order_by("-updated_at")
    )

    active_draft = None
    if active_milestone_obj:
        active_draft = next(
            (
                d
                for d in milestone_drafts
                if d.milestone_id == active_milestone_obj.id
                and d.status in [AIReportDraft.Status.DRAFT, AIReportDraft.Status.COMPILING]
            ),
            None,
        )
    if not active_draft:
        active_draft = next(
            (d for d in milestone_drafts if d.status in [AIReportDraft.Status.DRAFT, AIReportDraft.Status.COMPILING]),
            None,
        )

    qdrant_obj = getattr(contract, "qdrant_collection", None)
    qdrant_status = {
        "is_initialized": bool(qdrant_obj and qdrant_obj.is_initialized),
        "collection_name": qdrant_obj.collection_name if qdrant_obj else f"contract_{contract.id}_fl_{freelancer.id}",
        "vectors_count": qdrant_obj.vectors_count if qdrant_obj else 0,
    }

    return {
        "contract": {
            "id": contract.id,
            "title": project.title,
            "description": project.description,
            "client_name": client.get_full_name() or client.username,
            "client_avatar": getattr(client, "avatar_url", "") or "",
            "freelancer_name": freelancer.get_full_name() or freelancer.username,
            "rate": str(getattr(contract, "agreed_amount", 0)),
            "status": getattr(contract, "status", "ACTIVE"),
            "created_at": contract.created_at.isoformat() if hasattr(contract, "created_at") and contract.created_at else None,
        },
        "deliverables": deliverables,
        "milestones": milestones,
        "stats": stats,
        "previous_reports": previous_reports,
        "active_draft": active_draft,
        "milestone_drafts": milestone_drafts,
        "qdrant_status": qdrant_status,
    }


def get_contract_ai_history(contract_id: int, user_id: int) -> Optional[Dict[str, Any]]:
    """Retrieves past AI report drafts for an authorized contract participant."""
    try:
        contract = Contract.objects.select_related("bid__project", "bid__freelancer").get(id=contract_id)
    except Contract.DoesNotExist:
        return None

    if user_id not in (contract.bid.freelancer_id, contract.bid.project.client_id):
        return None

    drafts = list(
        AIReportDraft.objects.filter(contract_id=contract_id)
        .select_related("milestone")
        .order_by("-created_at")
    )
    return {"drafts": drafts}
