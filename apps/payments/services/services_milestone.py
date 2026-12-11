"""
Payment Milestone Services
Manages milestone-based payments for contracts
"""
from django.db import transaction
from django.db.models import Max, Sum
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal
from apps.payments.models.models_milestone import PaymentMilestone
from apps.payments.models import Payment
from apps.bidding.models import Contract


@transaction.atomic
def create_milestone(contract_id, title, description, amount, user, due_date=None):
    """
    Create a payment milestone for a contract
    
    Args:
        contract_id: ID of the contract
        title: Milestone title
        description: Milestone description
        amount: Payment amount for this milestone
        user: Requesting User instance
        due_date: Optional due date
    
    Returns:
        PaymentMilestone instance
    """
    try:
        contract = Contract.objects.select_related('bid__project').get(id=contract_id)
    except Contract.DoesNotExist:
        raise ValidationError("Contract not found")
        
    if contract.bid.project.client != user:
        raise ValidationError("Only the project client can create milestones.")
    
    amount = Decimal(str(amount))
    
    # Validate amount
    if amount <= 0:
        raise ValidationError("Amount must be positive")
    
    # Check total milestones don't exceed contract amount
    existing_milestones = PaymentMilestone.objects.select_for_update().filter(
        contract=contract
    )
    total_milestones = existing_milestones.aggregate(total=Sum('amount'))['total'] or Decimal('0')
    
    if total_milestones + amount > contract.agreed_amount:
        raise ValidationError(
            f"Total milestones ({total_milestones + amount}) "
            f"exceed contract amount ({contract.agreed_amount})"
        )
    
    last_order = PaymentMilestone.objects.filter(
        contract=contract
    ).aggregate(max_order=Max('order'))['max_order'] or 0
    percentage = (amount / contract.agreed_amount) * Decimal('100')
    
    milestone = PaymentMilestone.objects.create(
        contract=contract,
        title=title,
        description=description,
        amount=amount,
        percentage=percentage,
        order=last_order + 1,
        due_date=due_date,
        status=PaymentMilestone.Status.PENDING
    )
    
    return milestone


@transaction.atomic
def complete_milestone(milestone_id, user, deliverable_description="", deliverable_files=None):
    """
    Mark milestone as completed/submitted (by freelancer)
    
    Args:
        milestone_id: ID of the milestone
        user: User instance (must be freelancer)
        deliverable_description: Text/links submitted
        deliverable_files: List of file links/paths
    
    Returns:
        PaymentMilestone instance
    """
    try:
        milestone = PaymentMilestone.objects.select_related('contract').get(id=milestone_id)
    except PaymentMilestone.DoesNotExist:
        raise ValidationError("Milestone not found")
    
    # Verify user is freelancer
    if milestone.contract.bid.freelancer != user:
        raise ValidationError("Only freelancer can mark milestone as completed")
    
    # Check status (must be funded/IN_PROGRESS)
    if milestone.status != PaymentMilestone.Status.IN_PROGRESS:
        raise ValidationError("Milestone must be funded (In Progress) before submission.")
    
    milestone.deliverable_description = deliverable_description
    if deliverable_files is not None:
        milestone.deliverable_files = deliverable_files
    milestone.status = PaymentMilestone.Status.SUBMITTED
    milestone.submitted_at = timezone.now()
    milestone.save()

    # Push real-time event to both contract participants
    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            milestone.contract_id,
            "milestone_submitted",
            {"milestone_id": milestone.id, "new_status": PaymentMilestone.Status.SUBMITTED},
        )
    except Exception:
        pass

    # Create notification for client
    from apps.notifications.services import create_notification
    from apps.notifications.models import Notification
    
    transaction.on_commit(
        lambda: create_notification(
            recipient=milestone.contract.bid.project.client,
            title="Milestone Deliverables Submitted",
            body=f"Freelancer has submitted deliverables for milestone '{milestone.title}' on '{milestone.contract.bid.project.title}' for your review.",
            notification_type=Notification.Type.LOG_SUBMITTED,
        )
    )

    return milestone


@transaction.atomic
def release_milestone_payment(milestone_id, client):
    """
    Release payment for a completed milestone
    
    Args:
        milestone_id: ID of the milestone
        client: User instance (must be project owner)
    
    Returns:
        Payment instance
    """
    from apps.payments.services import release_payment
    try:
        milestone = PaymentMilestone.objects.select_related(
            'contract', 'contract__bid', 'contract__bid__project'
        ).get(id=milestone_id)
    except PaymentMilestone.DoesNotExist:
        raise ValidationError("Milestone not found")
    
    # Verify user is client
    if milestone.contract.bid.project.client != client:
        raise ValidationError("Only project owner can release milestone payments")
    
    # Check milestone status
    if milestone.status not in [PaymentMilestone.Status.SUBMITTED, PaymentMilestone.Status.APPROVED]:
        raise ValidationError("Milestone must be submitted before payment release")
    
    # Check if already paid
    if milestone.status == PaymentMilestone.Status.PAID or milestone.paid_at:
        raise ValidationError("Milestone already paid")
    
    try:
        payment = milestone.payment_record
    except Payment.DoesNotExist:
        raise ValidationError("Milestone escrow must be funded before milestone release")
    
    if payment.status != Payment.Status.ESCROWED:
        raise ValidationError("Milestone payment must be in escrow before milestone release")
    
    # Link payment to milestone; payout task will mark it PAID after Razorpay payout succeeds.
    milestone.payment_id = str(payment.id)
    milestone.status = PaymentMilestone.Status.APPROVED
    milestone.approved_by = client
    milestone.approved_at = timezone.now()
    milestone.save()

    # Release the milestone escrow through the normal payout path.
    payment = release_payment(milestone.contract, client, payment_id=payment.id)

    # Push real-time approval event to both contract participants
    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            milestone.contract_id,
            "milestone_approved",
            {"milestone_id": milestone.id, "new_status": PaymentMilestone.Status.APPROVED},
        )
    except Exception:
        pass

    return payment


def get_contract_milestones(contract_id):
    """Get all milestones for a contract"""
    return PaymentMilestone.objects.filter(
        contract_id=contract_id
    ).select_related(
        'contract__bid__project',
        'contract__bid__freelancer'
    ).order_by('due_date', 'created_at')


def get_milestone_progress(contract_id):
    """
    Get milestone progress for a contract
    
    Returns:
        Dict with total/completed/paid amounts and counts
    """
    from django.db.models import Sum, Count, Q
    stats = PaymentMilestone.objects.filter(
        contract_id=contract_id
    ).aggregate(
        total_amount=Sum('amount'),
        total_count=Count('id'),
        completed_count=Count('id', filter=Q(status__in=[PaymentMilestone.Status.SUBMITTED, PaymentMilestone.Status.APPROVED])),
        paid_count=Count('id', filter=Q(status=PaymentMilestone.Status.PAID)),
        paid_amount=Sum('amount', filter=Q(status=PaymentMilestone.Status.PAID))
    )
    
    return stats


def get_upcoming_milestones(user, days=30, limit=10):
    """Get upcoming milestones for a user (client or freelancer)"""
    from datetime import timedelta
    from django.utils import timezone
    
    end_date = timezone.now().date() + timedelta(days=days)
    
    # Get contracts where user is involved
    from apps.bidding.models import Bid
    if user.role == 'CLIENT':
        contract_ids = Contract.objects.filter(
            bid__project__client=user
        ).values_list('id', flat=True)
    else:
        contract_ids = Contract.objects.filter(
            bid__freelancer=user
        ).values_list('id', flat=True)
    
    return PaymentMilestone.objects.filter(
        contract_id__in=contract_ids,
        status=PaymentMilestone.Status.PENDING,
        due_date__lte=end_date
    ).select_related(
        'contract__bid__project',
        'contract__bid__freelancer'
    ).order_by('due_date')[:limit]


@transaction.atomic
def reject_milestone(milestone_id, client, feedback=""):
    """
    Reject milestone deliverable submission and request changes (by client)
    """
    try:
        milestone = PaymentMilestone.objects.select_related(
            'contract', 'contract__bid', 'contract__bid__project'
        ).get(id=milestone_id)
    except PaymentMilestone.DoesNotExist:
        raise ValidationError("Milestone not found")
        
    # Verify client is the contract project client
    if milestone.contract.bid.project.client != client:
        raise ValidationError("Only project owner can request changes")
        
    # Verify status is SUBMITTED
    if milestone.status != PaymentMilestone.Status.SUBMITTED:
        raise ValidationError("Milestone must be submitted for review before requesting changes")
        
    # Clean up rejected PDF from Azure Blob Storage if present
    if milestone.deliverable_description and "| Link:" in milestone.deliverable_description:
        try:
            pdf_url = milestone.deliverable_description.split("| Link:")[1].strip()
            from apps.worklogs.services.pdf_service import delete_from_azure_blob
            delete_from_azure_blob(pdf_url)
        except Exception:
            pass

    milestone.status = PaymentMilestone.Status.IN_PROGRESS
    milestone.client_feedback = feedback
    milestone.deliverable_description = ""
    milestone.submitted_at = None
    milestone.save()

    # Reset any submitted Deliverable and approved AIReportDraft scoped to this milestone
    try:
        from django.db.models import Q
        from apps.worklogs.models import Deliverable, AIReportDraft
        Deliverable.objects.filter(
            contract=milestone.contract,
            status=Deliverable.Status.SUBMITTED
        ).update(status=Deliverable.Status.REVISION_REQUESTED, pdf_url="")

        AIReportDraft.objects.filter(
            contract=milestone.contract,
            status=AIReportDraft.Status.APPROVED
        ).filter(
            Q(milestone=milestone) | Q(milestone__isnull=True)
        ).update(status=AIReportDraft.Status.REJECTED)
    except Exception:
        pass

    # Push real-time rejection event to both contract participants
    try:
        from apps.payments.consumers import push_contract_event
        push_contract_event(
            milestone.contract_id,
            "milestone_rejected",
            {"milestone_id": milestone.id, "new_status": PaymentMilestone.Status.IN_PROGRESS, "feedback": feedback},
        )
    except Exception:
        pass

    return milestone
