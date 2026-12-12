"""
API Views for 1-Click AI Worklog & Milestone Report System.

- GET  /api/worklogs/ai/context/?contract={id}  -> Split-screen workspace bundle
- POST /api/worklogs/ai/generate/               -> Synchronous 1-click AI form draft generation (fail-fast)
- POST /api/worklogs/ai/approve/                -> Async Redis/Celery PDF build, Azure upload & submit (202 Accepted)
- GET  /api/worklogs/ai/history/?contract={id}  -> Draft & report history
"""
import logging
from django.db import transaction
from rest_framework import permissions, status, views
from rest_framework.response import Response

from apps.bidding.models import Contract
from apps.payments.models.models_milestone import PaymentMilestone
from apps.worklogs.models import AIReportDraft
from apps.worklogs.selectors_ai import get_ai_context_bundle, get_contract_ai_history
from apps.worklogs.serializers.serializers_ai import (
    AIApproveRequestSerializer,
    AIContextBundleSerializer,
    AIDraftSerializer,
    AIGenerateRequestSerializer,
)
from apps.worklogs.services.ai_service import generate_milestone_worklog_draft

logger = logging.getLogger("apps.worklogs")


class AIContextView(views.APIView):
    """
    GET /api/worklogs/ai/context/?contract={id}
    Returns complete context bundle for the split-screen milestone worklog workspace.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        contract_id = request.query_params.get("contract") or request.query_params.get("contract_id")
        if not contract_id:
            return Response(
                {"error": "contract query parameter is required", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            contract_id = int(contract_id)
        except ValueError:
            return Response(
                {"error": "Invalid contract ID", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        bundle = get_ai_context_bundle(contract_id, request.user.id)
        if not bundle:
            return Response(
                {"error": "Contract not found or access denied", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = AIContextBundleSerializer(bundle)
        return Response(serializer.data, status=status.HTTP_200_OK)


class AIGenerateDraftView(views.APIView):
    """
    POST /api/worklogs/ai/generate/
    Synchronously generates a structured 3-section editable milestone worklog form
    from PostgreSQL ground truth and strict Qdrant memory. Fails loudly on errors.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = AIGenerateRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        contract_id = serializer.validated_data["contract"]
        milestone_id = serializer.validated_data.get("milestone_id")
        notes = serializer.validated_data.get("notes", "")
        force_regenerate = serializer.validated_data.get("force_regenerate", False)

        try:
            contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
        except Contract.DoesNotExist:
            return Response(
                {"error": "Contract not found", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if contract.bid.freelancer_id != request.user.id:
            return Response(
                {"error": "Only the assigned freelancer may generate milestone worklogs.", "code": "forbidden"},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            result = generate_milestone_worklog_draft(
                contract_id=contract_id,
                freelancer_id=request.user.id,
                milestone_id=milestone_id,
                notes=notes,
                force_regenerate=force_regenerate,
            )
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as val_exc:
            return Response(
                {"error": str(val_exc), "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            logger.error("Synchronous worklog form generation failed for contract %s: %s", contract_id, exc, exc_info=True)
            return Response(
                {"error": str(exc), "code": "generation_failed"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )


class AIApproveDraftView(views.APIView):
    """
    POST /api/worklogs/ai/approve/
    Saves freelancer's edited form fields, locks draft in COMPILING state,
    and enqueues Redis/Celery worker (compile_ai_draft_pdf_task) returning 202 Accepted.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = AIApproveRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        contract_id = serializer.validated_data["contract"]
        draft_id = serializer.validated_data.get("draft_id")
        milestone_id = serializer.validated_data.get("milestone_id")
        draft_data = serializer.validated_data.get("draft_data")

        try:
            contract = Contract.objects.select_related("bid__freelancer").get(id=contract_id)
        except Contract.DoesNotExist:
            return Response(
                {"error": "Contract not found", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if contract.bid.freelancer_id != request.user.id:
            return Response(
                {"error": "Permission denied", "code": "forbidden"},
                status=status.HTTP_403_FORBIDDEN,
            )

        if draft_id:
            draft = AIReportDraft.objects.filter(id=draft_id, contract_id=contract_id).first()
            if not draft:
                return Response(
                    {"error": "Draft not found or does not belong to this contract.", "code": "not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if draft.freelancer_id != request.user.id:
                return Response(
                    {"error": "Draft not found or does not belong to this freelancer.", "code": "forbidden"},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            draft = (
                AIReportDraft.objects.filter(contract_id=contract_id, freelancer=request.user)
                .order_by("-created_at")
                .first()
            )
            if not draft:
                return Response(
                    {"error": "No generated worklog draft found to submit.", "code": "not_found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

        if draft.status == AIReportDraft.Status.APPROVED:
            return Response(
                {"error": "This milestone draft has already been approved and submitted.", "code": "conflict"},
                status=status.HTTP_409_CONFLICT,
            )
        if draft.status == AIReportDraft.Status.COMPILING:
            return Response(
                {"error": "PDF compilation is already in progress for this draft.", "code": "conflict"},
                status=status.HTTP_409_CONFLICT,
            )

        target_mid = milestone_id or draft.milestone_id
        milestone = (
            PaymentMilestone.objects.filter(contract_id=contract_id, id=target_mid).first()
            if target_mid
            else PaymentMilestone.objects.filter(
                contract_id=contract_id,
                status=PaymentMilestone.Status.IN_PROGRESS,
            ).order_by("order", "created_at").first()
        )
        if not milestone:
            return Response(
                {"error": "Target milestone not found for this contract.", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if milestone.status != PaymentMilestone.Status.IN_PROGRESS:
            return Response(
                {"error": "Only an In-Progress funded milestone can be submitted.", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            locked_draft = AIReportDraft.objects.select_for_update().get(id=draft.id)
            if locked_draft.status in (AIReportDraft.Status.APPROVED, AIReportDraft.Status.COMPILING):
                return Response(
                    {"error": "Draft is already compiling or submitted.", "code": "conflict"},
                    status=status.HTTP_409_CONFLICT,
                )

            if isinstance(draft_data, dict):
                if draft_data.get("title"):
                    locked_draft.title = str(draft_data["title"])[:255]
                if draft_data.get("section_summary"):
                    locked_draft.section_summary = str(draft_data["section_summary"])
                if isinstance(draft_data.get("section_deliverables"), list):
                    locked_draft.section_deliverables = draft_data["section_deliverables"]
                if draft_data.get("section_next_steps"):
                    locked_draft.section_next_steps = str(draft_data["section_next_steps"])

            locked_draft.milestone = milestone
            locked_draft.status = AIReportDraft.Status.COMPILING
            locked_draft.last_error = ""
            locked_draft.save()

        from apps.worklogs.tasks import compile_ai_draft_pdf_task
        try:
            compile_ai_draft_pdf_task.delay(
                contract_id=contract_id,
                freelancer_id=request.user.id,
                draft_id=draft.id,
                milestone_id=milestone.id,
            )
        except Exception as broker_exc:
            logger.error("Failed to enqueue Redis/Celery task for draft %s: %s", draft.id, broker_exc, exc_info=True)
            AIReportDraft.objects.filter(id=draft.id, status=AIReportDraft.Status.COMPILING).update(
                status=AIReportDraft.Status.DRAFT,
                last_error=f"Queue dispatch failed: {broker_exc}",
            )
            return Response(
                {"error": f"Background worker dispatch failed: {broker_exc}", "code": "queue_unavailable"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "success": True,
                "message": "PDF compilation & submission queued with background worker.",
                "draft_id": draft.id,
                "milestone_id": milestone.id,
                "status": "COMPILING",
            },
            status=status.HTTP_202_ACCEPTED,
        )


class AIHistoryView(views.APIView):
    """
    GET /api/worklogs/ai/history/?contract={id}
    Returns past AI report drafts for an authorized contract user.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        contract_id = request.query_params.get("contract")
        if not contract_id:
            return Response(
                {"error": "contract query parameter is required", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            contract_id = int(contract_id)
        except ValueError:
            return Response(
                {"error": "Invalid contract ID", "code": "validation_error"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        history = get_contract_ai_history(contract_id, request.user.id)
        if not history:
            return Response(
                {"error": "Contract not found or access denied", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {"drafts": AIDraftSerializer(history["drafts"], many=True).data},
            status=status.HTTP_200_OK,
        )
