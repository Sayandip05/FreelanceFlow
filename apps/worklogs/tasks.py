"""
Celery background tasks for the worklogs app.

Task Architecture
-----------------
All tasks are intentionally async — no HTTP request ever blocks on these.

Queue routing (defined in config/celery.py):
  - HIGH priority:   payment tasks (see apps/payments/tasks.py) & client report email/notification
  - DEFAULT:         notification tasks, log submitted
  - LOW priority:    PDF generation, Qdrant vectorization, milestone draft PDF compilation

Milestone Report Flow:
  When a freelancer approves an AI milestone draft (`pdf_builder` / `compile_ai_draft_pdf_task`),
  the PDF is uploaded to Azure Blob Storage and `notify_client_new_report.delay(report.id)`
  dispatches the client in-app notification and email with the download URL.
"""
from celery import shared_task

from apps.worklogs.models import WorkLog, WeeklyReport



# ─────────────────────────────────────────────────────────────────────────────
# Core PDF Generation
# ─────────────────────────────────────────────────────────────────────────────


@shared_task(
    bind=True,
    max_retries=2,
    default_retry_delay=120,  # 2 min before retry
    queue="freelanceflow_low_priority",
)
def generate_pdf_task(self, object_id: int, object_type: str):
    """
    Generate PDF for a report or delivery proof and upload to Azure Blob Storage.

    Args:
        object_id:   ID of WeeklyReport or DeliveryProof
        object_type: 'weekly_report' or 'delivery_proof'

    Returns:
        Azure Blob SAS URL of the generated PDF
    """
    from apps.worklogs.services.pdf_service import (
        generate_weekly_report_pdf,
        generate_delivery_proof_pdf,
    )
    try:
        if object_type == "weekly_report":
            pdf_url = generate_weekly_report_pdf(object_id)
            # Chain: Once PDF is successfully uploaded to Azure Blob Storage, automatically dispatch email & notifications to client
            notify_client_new_report.delay(object_id)
            return pdf_url
        elif object_type == "delivery_proof":
            return generate_delivery_proof_pdf(object_id)
        else:
            raise ValueError(f"Unknown object_type: {object_type!r}")
    except Exception as exc:
        raise self.retry(exc=exc)




@shared_task(queue="freelanceflow_low_priority")
def generate_proof_pdf_task(proof_id: int):
    """Generate PDF for delivery proof and upload to Azure Blob Storage."""
    pdf_url = generate_delivery_proof_pdf(proof_id)

    # Notify client that proof is ready
    from apps.notifications.services import notify_proof_ready
    from apps.worklogs.models import DeliveryProof
    try:
        proof = DeliveryProof.objects.select_related("contract__bid__project__client").get(id=proof_id)
        notify_proof_ready(
            client=proof.contract.bid.project.client,
            project_title=proof.contract.bid.project.title,
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Failed to notify client for proof_id=%s: %s", proof_id, e)

    return pdf_url


# ─────────────────────────────────────────────────────────────────────────────
# Notifications
# ─────────────────────────────────────────────────────────────────────────────

@shared_task
def notify_freelancer_report_ready(report_id: int):
    """
    Notify freelancer that a progress report has been generated.
    Called after AI report + PDF are complete.
    """
    from apps.notifications.services import notify_report_ready
    try:
        report = WeeklyReport.objects.select_related(
            "contract__bid__project",
            "contract__bid__freelancer",
        ).get(id=report_id)

        notify_report_ready(
            user=report.contract.bid.freelancer,
            project_title=report.contract.bid.project.title,
            week_str=f"{report.week_start} to {report.week_end}",
        )
    except WeeklyReport.DoesNotExist:
        pass


@shared_task(queue="freelanceflow_high_priority")
def notify_client_new_report(report_id: int):
    """
    Notify client that a new progress report PDF is available to view.
    Dispatches in-app notification AND sends automated email with Azure Blob SAS download URL.
    Called after PDF has been successfully uploaded to Azure Blob Storage.
    """
    from apps.notifications.services import (
        notify_client_report_available,
        send_client_weekly_report_email,
    )
    from django.conf import settings
    try:
        report = WeeklyReport.objects.select_related(
            "contract__bid__project__client",
            "contract__bid__freelancer",
        ).get(id=report_id)

        client = report.contract.bid.project.client
        freelancer = report.contract.bid.freelancer
        project = report.contract.bid.project

        # 1. Dispatch In-App Notification
        notify_client_report_available(
            client=client,
            project_title=project.title,
            report_id=report.id,
            pdf_url=report.pdf_url,
            contract_id=report.contract.id,
        )

        # 2. Dispatch Automated Email to Client with Azure Blob SAS link
        if client.email and report.pdf_url:
            frontend_url = getattr(settings, "FRONTEND_URL", "http://localhost:5173").rstrip("/")
            dashboard_url = f"{frontend_url}/client/contracts/{report.contract.id}"

            send_client_weekly_report_email(
                recipient_email=client.email,
                client_name=client.get_full_name() or client.username,
                freelancer_name=freelancer.get_full_name() or freelancer.username,
                project_title=project.title,
                week_start=str(report.week_start),
                week_end=str(report.week_end),
                total_hours=str(report.total_hours),
                pdf_url=report.pdf_url,
                dashboard_url=dashboard_url,
            )

        # 3. Mark as sent to client
        from django.utils import timezone
        report.sent_to_client_at = timezone.now()
        report.save(update_fields=["sent_to_client_at"])

    except WeeklyReport.DoesNotExist:
        pass
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("Failed to dispatch client report notification for report_id=%s: %s", report_id, exc)



@shared_task
def notify_client_log_submitted(log_id: int):
    """
    Notify client that a work log was submitted by the freelancer.
    """
    from apps.notifications.services import notify_log_submitted
    try:
        log = WorkLog.objects.select_related(
            "contract__bid__project__client",
        ).get(id=log_id)

        notify_log_submitted(
            client=log.contract.bid.project.client,
            project_title=log.contract.bid.project.title,
            date_str=str(log.date),
        )
    except WorkLog.DoesNotExist:
        pass


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    queue="freelanceflow_low_priority",
)
def initialize_qdrant_collection_task(self, contract_id: int):
    """
    Asynchronously vectorizes initial contract scope and proposal into an isolated Qdrant collection.
    """
    from apps.worklogs.services.qdrant_service import initialize_collection
    try:
        success = initialize_collection(contract_id)
        return {"contract_id": contract_id, "initialized": success}
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(120, 15 * (2 ** self.request.retries)))


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    queue="freelanceflow_low_priority",
)
def delete_qdrant_collection_task(self, contract_id: int):
    """
    Asynchronously deletes a closed/terminated contract's Qdrant vector collection
    while keeping all PostgreSQL reports and Azure Blob PDFs permanently intact.
    """
    from apps.worklogs.services.qdrant_service import delete_contract_collection
    try:
        deleted = delete_contract_collection(contract_id)
        return {"contract_id": contract_id, "deleted": deleted}
    except Exception as exc:
        raise self.retry(exc=exc, countdown=min(120, 15 * (2 ** self.request.retries)))


def _revert_draft_on_worker_failure(draft_id: int, contract_id: int, milestone_id: int | None, error_msg: str):
    """Restores draft from COMPILING back to DRAFT and pushes WebSocket failure event."""
    from apps.worklogs.models import AIReportDraft

    if draft_id:
        AIReportDraft.objects.filter(
            id=draft_id,
            contract_id=contract_id,
            status=AIReportDraft.Status.COMPILING,
        ).update(status=AIReportDraft.Status.DRAFT, last_error=error_msg[:1000])

    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            contract_id=contract_id,
            event_type="ai_draft_pdf_error",
            payload={
                "draft_id": draft_id,
                "milestone_id": milestone_id,
                "error": error_msg,
            },
        )
    except Exception:
        pass


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=15,
    queue="freelanceflow_low_priority",
)
def compile_ai_draft_pdf_task(
    self,
    contract_id: int,
    freelancer_id: int,
    draft_id: int,
    milestone_id: int = None,
):
    """
    Async Redis/Celery worker task for milestone submission:
    1. Compiles edited AIReportDraft PDF
    2. Uploads PDF to Azure Blob Storage
    3. Vectorizes Milestone summary into Qdrant
    4. Atomically submits PaymentMilestone + creates WeeklyReport/Deliverable
    5. Sends client email notification & pushes WebSocket event
    """
    import logging
    from apps.worklogs.services.ai_service import compile_and_submit_milestone_draft

    logger = logging.getLogger(__name__)
    try:
        return compile_and_submit_milestone_draft(
            contract_id=contract_id,
            freelancer_id=freelancer_id,
            draft_id=draft_id,
            milestone_id=milestone_id,
        )
    except ValueError as val_exc:
        logger.error("Non-retryable validation failure for draft %s: %s", draft_id, val_exc)
        _revert_draft_on_worker_failure(draft_id, contract_id, milestone_id, str(val_exc))
        raise
    except Exception as exc:
        logger.error(
            "Worker error compiling draft %s (attempt %s/%s): %s",
            draft_id,
            self.request.retries + 1,
            self.max_retries + 1,
            exc,
            exc_info=True,
        )
        if self.request.retries >= self.max_retries:
            _revert_draft_on_worker_failure(draft_id, contract_id, milestone_id, str(exc))
            raise
        countdown = min(60, 10 * (2 ** self.request.retries))
        raise self.retry(exc=exc, countdown=countdown)

