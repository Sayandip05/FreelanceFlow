"""
Signals for worklogs app.
Triggers asynchronous Qdrant vector collection lifecycle on Contract activation and closure.
"""
import logging
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from apps.bidding.models import Contract
from apps.worklogs.models import WorkLog, Deliverable, QdrantCollection

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Contract)
def on_contract_status_changed(sender, instance, created, **kwargs):
    """
    When a contract becomes ACTIVE (and is not yet vectorized), schedule Qdrant initialization.
    When a contract closes or terminates, schedule Qdrant collection deletion while
    preserving PostgreSQL and Azure audit records.
    """
    is_active = bool(getattr(instance, "is_active", False)) and getattr(instance, "status", "ACTIVE") == Contract.Status.ACTIVE

    if is_active:
        def _enqueue_init(cid=instance.id):
            try:
                if not QdrantCollection.objects.filter(contract_id=cid, is_initialized=True).exists():
                    from apps.worklogs.tasks import initialize_qdrant_collection_task
                    initialize_qdrant_collection_task.delay(cid)
            except Exception as e:
                logger.warning("Could not enqueue Qdrant init task for Contract #%s: %s", cid, e)

        transaction.on_commit(_enqueue_init)
    elif getattr(instance, "status", "") in [Contract.Status.COMPLETED, Contract.Status.TERMINATED] or not getattr(instance, "is_active", True):
        def _enqueue_cleanup(cid=instance.id):
            try:
                if QdrantCollection.objects.filter(contract_id=cid, is_initialized=True).exists():
                    from apps.worklogs.tasks import delete_qdrant_collection_task
                    delete_qdrant_collection_task.delay(cid)
            except Exception as e:
                logger.warning("Could not enqueue Qdrant cleanup task for Contract #%s: %s", cid, e)

        transaction.on_commit(_enqueue_cleanup)


@receiver(post_save, sender=WorkLog)
def on_worklog_saved(sender, instance, created, **kwargs):
    """Broadcast work log updates to contract view."""
    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            contract_id=instance.contract_id,
            event_type="worklog_update",
            payload={"worklog_id": instance.id}
        )
    except Exception as e:
        logger.warning("Failed to push worklog update event: %s", e)


@receiver(post_save, sender=Deliverable)
def on_deliverable_saved(sender, instance, created, **kwargs):
    """Broadcast deliverable updates to contract view."""
    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            contract_id=instance.contract_id,
            event_type="worklog_update",
            payload={"deliverable_id": instance.id}
        )
    except Exception as e:
        logger.warning("Failed to push deliverable update event: %s", e)
