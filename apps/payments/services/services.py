import razorpay
import hmac
import hashlib
import logging
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.conf import settings
from django.utils import timezone
from django.contrib.auth import get_user_model
from apps.payments.models import Payment, Escrow, PlatformEarning, PaymentEvent
from apps.bidding.models import Contract
from apps.projects.services import mark_project_completed
from core.exceptions import ValidationError, PermissionDeniedError, NotFoundError
from core.utils import calculate_platform_cut
User = get_user_model()
logger = logging.getLogger("apps.payments")


def __getattr__(name):
    """Lazy module-level attribute access for avoiding circular imports."""
    if name == "process_razorpay_webhook_task":
        from apps.payments.tasks import process_razorpay_webhook_task
        return process_razorpay_webhook_task
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")



def _get_razorpay_client():
    """
    Lazily construct the Razorpay client so it is only instantiated when an
    actual API call is made.  This prevents startup crashes when credentials
    are not yet set (e.g. during unit tests or Django management commands).
    """
    return razorpay.Client(
        auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
    )


def is_mock_payment_allowed() -> bool:
    """
    Return True only when DEBUG or ALLOW_MOCK_PAYMENTS is True and Razorpay key
    is empty or a placeholder. Never allow mock payments in production or when
    real Razorpay keys are configured.
    """
    if not (
        bool(getattr(settings, "DEBUG", False))
        or bool(getattr(settings, "ALLOW_MOCK_PAYMENTS", False))
    ):
        return False
    key_id = getattr(settings, "RAZORPAY_KEY_ID", "") or ""
    return (
        not key_id
        or key_id.startswith("rzp_test_placeholder")
        or key_id == "your_razorpay_key_id"
    )


is_mock_payments_allowed = is_mock_payment_allowed


def _create_razorpay_order_or_fail(order_data: dict) -> dict | None:
    """
    Create a Razorpay order, or return None to allow mock fallback only when
    is_mock_payment_allowed() is True. Raises ValidationError otherwise.
    """
    if is_mock_payment_allowed():
        logger.info(
            "Mock payments enabled; skipping live Razorpay order creation for receipt=%s",
            order_data.get("receipt"),
        )
        return None

    try:
        razorpay_order = _get_razorpay_client().order.create(data=order_data)
    except Exception as e:
        logger.error(
            "Razorpay order creation failed: receipt=%s error=%s",
            order_data.get("receipt"),
            str(e),
            exc_info=True,
        )
        raise ValidationError("Failed to initialize payment gateway order. Please try again.")

    if not razorpay_order:
        logger.error(
            "Razorpay order creation returned empty response: receipt=%s",
            order_data.get("receipt"),
        )
        raise ValidationError("Failed to initialize payment gateway order. Please try again.")
    return razorpay_order


def _create_escrow_payment(
    contract: Contract,
    amount: Decimal,
    order_data: dict,
    milestone=None,
) -> Payment:
    """
    Create a pending Razorpay escrow Payment, or fall back to an immediately
    confirmed mock Payment only when is_mock_payment_allowed() is True.
    """
    razorpay_order = _create_razorpay_order_or_fail(order_data)

    if razorpay_order:
        with transaction.atomic():
            payment = Payment.objects.create(
                contract=contract,
                milestone=milestone,
                total_amount=amount,
                status=Payment.Status.PENDING,
                razorpay_order_id=razorpay_order['id'],
            )
        logger.info(
            "Escrow payment record created: payment_id=%s order_id=%s milestone_id=%s",
            payment.id,
            payment.razorpay_order_id,
            milestone.id if milestone else None,
        )
        return payment

    if not is_mock_payment_allowed():
        logger.error(
            "Razorpay order creation returned empty response: receipt=%s",
            order_data.get("receipt"),
        )
        raise ValidationError("Failed to initialize payment gateway order. Please try again.")

    import uuid
    mock_order_id = f"order_mock_{uuid.uuid4().hex[:12]}"
    mock_payment_id = f"pay_mock_{uuid.uuid4().hex[:12]}"

    with transaction.atomic():
        payment = Payment.objects.create(
            contract=contract,
            milestone=milestone,
            total_amount=amount,
            status=Payment.Status.PENDING,
            razorpay_order_id=mock_order_id,
        )
    payment = confirm_escrow_payment(mock_order_id, mock_payment_id)
    logger.info(
        "Mock escrow payment created and confirmed immediately: contract_id=%s milestone_id=%s payment_id=%s",
        contract.id,
        milestone.id if milestone else None,
        payment.id,
    )
    return payment


def create_milestone_escrow(contract: Contract, client, milestone) -> Payment:
    """
    Create escrow payment for a specific milestone.
    Client pays milestone amount which is held in escrow.
    """
    if contract.client != client:
        raise PermissionDeniedError("Only the client can fund a milestone.")

    if milestone.contract != contract:
        raise ValidationError("Milestone does not belong to this contract.")

    # Check if a payment record already exists for this milestone
    if hasattr(milestone, 'payment_record'):
        if milestone.payment_record.status == Payment.Status.PENDING:
            return milestone.payment_record
        raise ValidationError("Payment already exists or is in progress for this milestone.")

    logger.info(
        "Creating Razorpay escrow order for milestone: contract_id=%s milestone_id=%s amount=%s",
        contract.id, milestone.id, milestone.amount,
    )

    order_data = {
        'amount': int(milestone.amount * 100),  # paise
        'currency': 'INR',
        'receipt': f'milestone_{milestone.id}',
        'notes': {
            'contract_id': contract.id,
            'milestone_id': milestone.id,
            'project_title': contract.bid.project.title,
            'milestone_title': milestone.title
        },
    }
    return _create_escrow_payment(
        contract=contract,
        amount=milestone.amount,
        order_data=order_data,
        milestone=milestone,
    )


def create_escrow(contract: Contract, client) -> Payment:
    """
    Create escrow payment for a contract (non-milestone legacy fallback).
    Client pays full amount which is held in escrow.
    """
    if contract.client != client:
        raise PermissionDeniedError("Only the client can create escrow.")

    if contract.payments.filter(milestone__isnull=True).exists():
        raise ValidationError("Payment already exists for this contract.")

    logger.info(
        "Creating Razorpay escrow order: contract_id=%s client_id=%s amount=%s",
        contract.id, client.id, contract.agreed_amount,
    )

    order_data = {
        'amount': int(contract.agreed_amount * 100),  # paise
        'currency': 'INR',
        'receipt': f'contract_{contract.id}',
        'notes': {
            'contract_id': contract.id,
            'project_title': contract.bid.project.title,
        },
    }
    return _create_escrow_payment(
        contract=contract,
        amount=contract.agreed_amount,
        order_data=order_data,
    )


def confirm_escrow_payment(
    razorpay_order_id: str,
    razorpay_payment_id: str,
    client=None,
) -> Payment:
    """
    Confirm that escrow payment has been received (called by webhook or after payment verification).
    """
    from apps.payments.models.models_milestone import PaymentMilestone
    with transaction.atomic():
        try:
            payment = Payment.objects.select_for_update().get(
                razorpay_order_id=razorpay_order_id
            )
        except Payment.DoesNotExist:
            logger.error(
                "confirm_escrow_payment: order_id=%s not found in DB",
                razorpay_order_id,
            )
            raise NotFoundError("Payment not found.")

        if client is not None and payment.contract.client != client:
            raise PermissionDeniedError("Only the contract client can verify this payment.")

        if payment.status != Payment.Status.PENDING:
            logger.warning(
                "confirm_escrow_payment: payment_id=%s already in status=%s, skipping",
                payment.id, payment.status,
            )
            raise ValidationError("Payment is not pending.")

        payment.status = Payment.Status.ESCROWED
        payment.razorpay_payment_id = razorpay_payment_id
        payment.save()

        Escrow.objects.create(
            payment=payment,
            held_amount=payment.total_amount,
        )

        if payment.milestone:
            milestone = payment.milestone
            milestone.status = PaymentMilestone.Status.IN_PROGRESS
            milestone.save()

        from apps.notifications.services import notify_escrow_created
        contract = payment.contract
        transaction.on_commit(
            lambda: notify_escrow_created(
                freelancer=contract.bid.freelancer,
                project_title=contract.bid.project.title,
                amount=float(payment.total_amount),
            )
        )

    logger.info(
        "Escrow confirmed: payment_id=%s razorpay_payment_id=%s amount=%s",
        payment.id, razorpay_payment_id, payment.total_amount,
    )
    return payment


def release_payment(contract: Contract, client, payment_id: int = None) -> Payment:
    """
    Release payment to freelancer's platform wallet (minus platform cut).
    """
    from apps.payments.models import Wallet
    
    if contract.client != client:
        raise PermissionDeniedError("Only the client can release payment.")

    with transaction.atomic():
        try:
            if payment_id:
                payment = Payment.objects.select_for_update().get(id=payment_id, contract=contract)
            else:
                payment = Payment.objects.select_for_update().get(contract=contract)
        except Payment.DoesNotExist:
            raise NotFoundError("Payment not found.")

        if payment.status != Payment.Status.ESCROWED:
            raise ValidationError("Payment is not in escrow.")

        cut_info = calculate_platform_cut(
            payment.total_amount,
            settings.PLATFORM_CUT_PERCENTAGE
        )

        # Update Payment status to RELEASED
        payment.status = Payment.Status.RELEASED
        payment.razorpay_payout_id = "payout_wallet_credited"
        payment.save()

        # Credit the freelancer's wallet balance
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=contract.bid.freelancer)
        wallet.balance = Decimal(str(wallet.balance)) + Decimal(str(cut_info['freelancer_amount']))
        wallet.save()

        # Record Platform Earning
        PlatformEarning.objects.get_or_create(
            payment=payment,
            defaults={
                "cut_percentage": cut_info["cut_percentage"],
                "cut_amount": cut_info["cut_amount"],
            },
        )

        # Update Escrow
        if hasattr(payment, 'escrow'):
            escrow = payment.escrow
            escrow.released_at = timezone.now()
            escrow.save()

        # If milestone payment, update milestone status to PAID
        if payment.milestone:
            milestone = payment.milestone
            milestone.status = milestone.Status.PAID
            milestone.paid_at = timezone.now()
            milestone.client_feedback = ""
            milestone.save()

        # Check if all contract milestones are paid to close contract
        from apps.payments.models.models_milestone import PaymentMilestone
        all_milestones = PaymentMilestone.objects.filter(contract=contract)
        if all_milestones.exists() and all(m.status == PaymentMilestone.Status.PAID for m in all_milestones):
            contract.is_active = False
            contract.status = Contract.Status.COMPLETED
            contract.end_date = timezone.now()
            contract.save()
            from apps.projects.models import Project
            from apps.projects.services import mark_project_completed
            if contract.bid.project.status == Project.Status.IN_PROGRESS:
                mark_project_completed(contract.bid.project)
            # Free Qdrant vector DB collection storage after transaction commit
            def _cleanup_qdrant(cid=contract.id):
                try:
                    from apps.worklogs.tasks import delete_qdrant_collection_task
                    delete_qdrant_collection_task.delay(cid)
                except Exception as qe:
                    logger.warning("Failed to enqueue Qdrant cleanup on contract close: %s", qe)

            transaction.on_commit(_cleanup_qdrant)

            # Auto-delete closed contract messaging conversation
            try:
                from apps.messaging.services.services import delete_conversation_for_contract
                delete_conversation_for_contract(contract.id)
            except Exception as me:
                logger.warning("Failed to delete messaging conversation on contract close: %s", me)
        elif not all_milestones.exists():
            contract.is_active = False
            contract.status = Contract.Status.COMPLETED
            contract.end_date = timezone.now()
            contract.save()
            from apps.projects.models import Project
            from apps.projects.services import mark_project_completed
            if contract.bid.project.status == Project.Status.IN_PROGRESS:
                mark_project_completed(contract.bid.project)
            # Free Qdrant vector DB collection storage after transaction commit
            def _cleanup_qdrant(cid=contract.id):
                try:
                    from apps.worklogs.tasks import delete_qdrant_collection_task
                    delete_qdrant_collection_task.delay(cid)
                except Exception as qe:
                    logger.warning("Failed to enqueue Qdrant cleanup on contract close: %s", qe)

            transaction.on_commit(_cleanup_qdrant)

            # Auto-delete closed contract messaging conversation
            try:
                from apps.messaging.services.services import delete_conversation_for_contract
                delete_conversation_for_contract(contract.id)
            except Exception as me:
                logger.warning("Failed to delete messaging conversation on contract close: %s", me)

    # Trigger notification & delivery proof generation
    try:
        from apps.notifications.services import create_notification
        from apps.notifications.models import Notification
        create_notification(
            recipient=contract.bid.freelancer,
            title="Wallet Balance Credited",
            body=f"Payment for {contract.bid.project.title} has been released to your wallet.",
            notification_type=Notification.Type.PAYMENT_RELEASED,
        )
    except Exception as e:
        logger.warning("Failed to create notification: %s", str(e))

    try:
        from apps.worklogs.services import generate_delivery_proof
        generate_delivery_proof(contract.id)
    except Exception as e:
        logger.warning("Failed to generate delivery proof: %s", str(e))

    logger.info(
        "Escrow released to wallet successfully: payment_id=%s contract_id=%s amount=%s freelancer_amount=%s",
        payment.id, contract.id, payment.total_amount, cut_info['freelancer_amount']
    )
    return payment


def verify_razorpay_signature(order_id: str, payment_id: str, signature: str) -> bool:
    """
    Verify Razorpay payment signature.
    
    Args:
        order_id: Razorpay Order ID
        payment_id: Razorpay Payment ID
        signature: Razorpay signature
    
    Returns:
        True if signature is valid
    """
    secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
    if not secret or not order_id or not payment_id or not signature:
        return False
    if not isinstance(order_id, str) or not isinstance(payment_id, str) or not isinstance(signature, str):
        return False

    generated_signature = hmac.new(
        secret.encode(),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256
    ).hexdigest()
    
    return hmac.compare_digest(generated_signature, signature)


def process_razorpay_webhook(
    payload: dict,
    raw_body: bytes,
    signature: str,
    event_id: str | None = None,
) -> bool:
    """
    Process Razorpay webhook event with signature verification.
    
    Args:
        payload: Request body (dict)
        raw_body: Raw request body (bytes) - required for signature verification
        signature: Razorpay signature header
        event_id: Unique Razorpay webhook event ID header
    
    Returns:
        True if processed successfully
    """
    import apps.payments.tasks as _payment_tasks
    # Verify webhook signature using raw request body
    # Razorpay's verify_webhook_signature expects a string, not bytes
    body_str = raw_body.decode('utf-8') if isinstance(raw_body, bytes) else raw_body
    try:
        _get_razorpay_client().utility.verify_webhook_signature(
            body_str,
            signature,
            settings.RAZORPAY_WEBHOOK_SECRET
        )
    except razorpay.errors.SignatureVerificationError:
        raise PermissionDeniedError("Invalid signature")
    
    if not event_id:
        raise ValidationError("Missing Razorpay event ID.")
    
    event_type = payload.get('event')
    
    # Check idempotency
    if has_payment_event_been_processed(event_id):
        return True
    
    # Process event asynchronously via module reference (allows mocking in tests)
    _payment_tasks.process_razorpay_webhook_task.delay(
        event_id,
        event_type,
        payload.get('payload')
    )
    
    return True


def has_payment_event_been_processed(razorpay_event_id: str) -> bool:
    """Check if event has been processed."""
    return PaymentEvent.objects.filter(razorpay_event_id=razorpay_event_id).exists()


def record_payment_event(payment: Payment, razorpay_event_id: str, event_type: str):
    """Record processed payment event for idempotency."""
    PaymentEvent.objects.create(
        payment=payment,
        razorpay_event_id=razorpay_event_id,
        event_type=event_type,
    )



def process_contract_termination_payment(
    payment,
    refund_percentage: float
) -> None:
    """
    Process payment for terminated contract.
    
    Args:
        payment: Payment instance
        refund_percentage: Percentage to refund to client (0-100)
    """
    from decimal import Decimal
    if payment.status != Payment.Status.ESCROWED:
        raise ValidationError("Payment is not in escrow.")

    # Use Decimal arithmetic throughout to avoid floating-point precision loss.
    refund_amount = payment.total_amount * (
        Decimal(str(refund_percentage)) / Decimal('100')
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    freelancer_amount = payment.total_amount - refund_amount
    
    with transaction.atomic():
        # Update payment status
        payment.status = Payment.Status.REFUNDED
        payment.refund_amount = refund_amount
        payment.save()
        
        # Update escrow
        escrow = payment.escrow
        escrow.released_at = timezone.now()
        escrow.refund_amount = refund_amount
        escrow.save()
        
        # Process refund if any
        if refund_amount > 0:
            # Schedule refund task
            from apps.payments.tasks import process_razorpay_refund_task
            transaction.on_commit(
                lambda: process_razorpay_refund_task.delay(
                    payment.id,
                    float(refund_amount)
                )
            )
        
        # Process freelancer payment if any
        if freelancer_amount > 0:
            from apps.payments.tasks import razorpay_transfer_to_freelancer_task
            cut_info = calculate_platform_cut(
                freelancer_amount,
                settings.PLATFORM_CUT_PERCENTAGE
            )
            
            PlatformEarning.objects.create(
                payment=payment,
                cut_percentage=cut_info['cut_percentage'],
                cut_amount=cut_info['cut_amount'],
            )
            
            transaction.on_commit(
                lambda: razorpay_transfer_to_freelancer_task.delay(
                    payment.id,
                    float(cut_info['freelancer_amount'])
                )
            )


def process_refund(
    payment_id: int,
    refund_amount: float,
    reason: str = "Contract termination"
) -> dict:
    """
    Process a refund for a payment.
    
    Args:
        payment_id: Payment ID
        refund_amount: Amount to refund
        reason: Refund reason
    
    Returns:
        Refund details
    """
    try:
        payment = Payment.objects.get(id=payment_id)
    except Payment.DoesNotExist:
        raise NotFoundError("Payment not found.")
    
    if not payment.razorpay_payment_id:
        raise ValidationError("No payment ID found for refund.")
    
    try:
        # Create refund via Razorpay
        refund = _get_razorpay_client().payment.refund(
            payment.razorpay_payment_id,
            {
                'amount': int(refund_amount * 100),  # Convert to paise
                'notes': {
                    'reason': reason,
                    'payment_id': payment.id,
                }
            }
        )
        
        # Record refund
        payment.refund_amount = refund_amount
        payment.razorpay_refund_id = refund['id']
        payment.save()
        
        return refund
        
    except razorpay.errors.BadRequestError as e:
        raise ValidationError(f"Refund processing error: {str(e)}")


def initiate_payment_dispute(
    payment_id: int,
    disputer: User,
    reason: str,
    description: str,
) -> dict:
    """
    Initiate a payment dispute.
    
    Args:
        payment_id: Payment ID
        disputer: User initiating dispute
        reason: Dispute reason
        description: Detailed description
    
    Returns:
        Dispute details
    """
    try:
        payment = Payment.objects.get(id=payment_id)
    except Payment.DoesNotExist:
        raise NotFoundError("Payment not found.")
    
    contract = payment.contract
    
    # Verify disputer is part of contract
    if disputer not in [contract.bid.freelancer, contract.bid.project.client]:
        raise PermissionDeniedError("You are not part of this contract.")
    
    # Check if dispute already exists
    if hasattr(payment, 'dispute'):
        raise ValidationError("Dispute already exists for this payment.")
    
    from apps.payments.models.models_dispute import PaymentDispute
    with transaction.atomic():
        dispute = PaymentDispute.objects.create(
            payment=payment,
            disputer=disputer,
            reason=reason,
            description=description,
            status=PaymentDispute.Status.OPEN,
        )
        
        # Notify the other party
        other_party = (
            contract.bid.project.client 
            if disputer == contract.bid.freelancer 
            else contract.bid.freelancer
        )
        
        from apps.notifications.services import create_notification
        create_notification(
            recipient=other_party,
            title="Payment Dispute Initiated",
            body=f"{disputer.get_full_name()} has initiated a payment dispute.",
            notification_type="PAYMENT_DISPUTE",
            data={
                "payment_id": payment.id,
                "dispute_id": dispute.id
            }
        )
        
        # Notify admin
        from django.contrib.auth import get_user_model
        User = get_user_model()
        admins = User.objects.filter(is_staff=True)
        for admin in admins:
            create_notification(
                recipient=admin,
                title="New Payment Dispute",
                body=f"Payment dispute initiated for contract {contract.id}.",
                notification_type="PAYMENT_DISPUTE_ADMIN",
                data={
                    "payment_id": payment.id,
                    "dispute_id": dispute.id
                }
            )
        
        return {
            'dispute_id': dispute.id,
            'status': dispute.status,
            'created_at': dispute.created_at,
        }


def initiate_contract_dispute(
    contract_id: int,
    disputer: User,
    reason: str,
    description: str,
) -> dict:
    """
    Initiate a dispute at contract level by linking to the contract's latest
    escrowed/disputable payment and marking the contract status DISPUTED.
    """
    try:
        contract = Contract.objects.select_related('bid__project__client', 'bid__freelancer').get(id=contract_id)
    except Contract.DoesNotExist:
        raise NotFoundError("Contract not found.")

    if disputer not in [contract.bid.freelancer, contract.bid.project.client]:
        raise PermissionDeniedError("You are not part of this contract.")

    if not contract.is_active:
        raise ValidationError("Cannot raise a dispute on a closed or terminated contract.")

    from apps.payments.models.models_dispute import PaymentDispute
    if PaymentDispute.objects.filter(payment__contract=contract, status__in=[PaymentDispute.Status.OPEN, PaymentDispute.Status.UNDER_REVIEW]).exists():
        raise ValidationError("An active dispute is already open for this contract.")

    payment = (
        Payment.objects.filter(contract=contract, status=Payment.Status.ESCROWED)
        .order_by('-created_at')
        .first()
        or Payment.objects.filter(contract=contract).exclude(status=Payment.Status.REFUNDED).order_by('-created_at').first()
    )
    if not payment:
        raise ValidationError("At least one funded payment is required on this contract before raising a payment dispute.")

    with transaction.atomic():
        res = initiate_payment_dispute(
            payment_id=payment.id,
            disputer=disputer,
            reason=(reason or "OTHER").strip()[:200],
            description=(description or "").strip(),
        )
        contract.status = Contract.Status.DISPUTED
        contract.save(update_fields=['status'])
        return res


def withdraw_funds(user, amount) -> "WithdrawalRequest":
    """
    Request manual fund withdrawal from the user's platform wallet.
    """
    from decimal import Decimal
    from apps.payments.models import Wallet, WithdrawalRequest
    from apps.payments.tasks import razorpay_payout_withdrawal_task
    from django.db import transaction

    if user.role != "FREELANCER":
        raise ValidationError("Only freelancers can withdraw funds.")

    amount_dec = Decimal(str(amount))
    if amount_dec <= 0:
        raise ValidationError("Withdrawal amount must be greater than zero.")

    # Check if they have linked bank details (razorpay_fund_account_id)
    fund_account_id = getattr(
        getattr(user, "freelancer_profile", None),
        "razorpay_fund_account_id",
        "",
    )
    use_simulation = is_mock_payments_allowed() or (
        bool(settings.DEBUG)
        and (not fund_account_id or not getattr(settings, "RAZORPAY_ACCOUNT_NUMBER", ""))
    )

    if not use_simulation and not fund_account_id:
        raise ValidationError("Please link your bank account/UPI ID in your onboarding or profile settings before withdrawing.")

    with transaction.atomic():
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        if wallet.balance < amount_dec:
            raise ValidationError(f"Insufficient funds. Maximum available balance is ₹{wallet.balance}.")

        # Deduct from wallet
        wallet.balance -= amount_dec
        wallet.withdrawn_amount += amount_dec
        wallet.save()

        # Create request
        withdrawal = WithdrawalRequest.objects.create(
            freelancer=user,
            amount=amount_dec,
            status=WithdrawalRequest.Status.PENDING
        )

    # Queue payout task after transaction commits
    def after_commit():
        razorpay_payout_withdrawal_task.delay(withdrawal.id)

    transaction.on_commit(after_commit)

    logger.info(
        "Withdrawal request initiated: user_id=%s amount=%s withdrawal_id=%s",
        user.id, amount_dec, withdrawal.id
    )
    return withdrawal


def fund_milestone_from_wallet_service(milestone, client) -> Payment:
    """
    Fund escrow for a specific milestone using the Client's platform wallet balance.
    """
    from apps.payments.models import Payment, Escrow, ClientWallet
    from apps.payments.models.models_milestone import PaymentMilestone
    from apps.notifications.services import notify_escrow_created
    import uuid

    if milestone.contract.client != client:
        raise PermissionDeniedError("Only the client can fund a milestone.")

    if hasattr(milestone, 'payment_record'):
        if milestone.payment_record.status != Payment.Status.PENDING:
            raise ValidationError("Payment already exists or is in progress for this milestone.")

    with transaction.atomic():
        wallet, _ = ClientWallet.objects.select_for_update().get_or_create(client=client)
        if wallet.balance < milestone.amount:
            raise ValidationError(f"Insufficient wallet balance. Milestone costs ₹{milestone.amount} but your wallet has ₹{wallet.balance}.")

        # Deduct from wallet
        wallet.balance -= milestone.amount
        wallet.save()

        # Create/Update Payment record in ESCROWED state
        payment_id = f"pay_wallet_{uuid.uuid4().hex[:12]}"
        mock_order_id = f"order_wallet_{uuid.uuid4().hex[:12]}"
        
        if hasattr(milestone, 'payment_record'):
            payment = milestone.payment_record
            payment.status = Payment.Status.ESCROWED
            payment.razorpay_order_id = mock_order_id
            payment.razorpay_payment_id = payment_id
            payment.save()
        else:
            payment = Payment.objects.create(
                contract=milestone.contract,
                milestone=milestone,
                total_amount=milestone.amount,
                status=Payment.Status.ESCROWED,
                razorpay_order_id=mock_order_id,
                razorpay_payment_id=payment_id,
            )

        Escrow.objects.create(
            payment=payment,
            held_amount=payment.total_amount,
        )

        milestone.status = PaymentMilestone.Status.IN_PROGRESS
        milestone.save()

        contract = payment.contract
        transaction.on_commit(
            lambda: notify_escrow_created(
                freelancer=contract.bid.freelancer,
                project_title=contract.bid.project.title,
                amount=float(payment.total_amount),
            )
        )

    logger.info("Milestone funded from Client Wallet: milestone_id=%s payment_id=%s", milestone.id, payment.id)
    return payment

def generate_transaction_receipt_pdf(tx_id: int, tx_type: str, user_id: int) -> str:
    """
    Generate PDF for a transaction receipt and upload to Azure Blob Storage.
    Args:
        tx_id: Transaction ID (numeric)
        tx_type: 'deposit', 'withdrawal', or 'payment'
        user_id: ID of the user requesting the receipt
    Returns:
        Azure Blob SAS URL of the generated PDF (7-day expiry)
    """
    from apps.payments.models import ClientDeposit, Payment, WithdrawalRequest
    from django.contrib.auth import get_user_model
    import datetime
    
    User = get_user_model()
    
    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        raise ValueError(f"User {user_id} not found")

    amount = 0.0
    receipt_tx_id = f"TXN-{tx_id}"
    date_str = ""
    description = ""
    user_name = user.get_full_name() or user.email
    tx_type = tx_type.lower()
    
    if tx_type == "deposit":
        deposit = ClientDeposit.objects.get(id=tx_id, client=user)
        amount = float(deposit.amount)
        date_str = deposit.created_at.strftime("%Y-%m-%d %H:%M:%S")
        description = f"Wallet Deposit (Order: {deposit.razorpay_order_id})"
        receipt_tx_id = f"DEP-{deposit.id}"
            
    elif tx_type == "withdrawal":
        withdrawal = WithdrawalRequest.objects.get(id=tx_id, freelancer=user)
        amount = float(withdrawal.amount)
        date_str = withdrawal.created_at.strftime("%Y-%m-%d %H:%M:%S")
        description = f"Wallet Withdrawal (Payout: {withdrawal.razorpay_payout_id or 'Simulated'})"
        receipt_tx_id = f"WTH-{withdrawal.id}"
            
    elif tx_type == "payment":
        payment = Payment.objects.get(id=tx_id)
        if payment.contract.client != user and payment.contract.bid.freelancer != user:
            raise PermissionError("Access denied.")
        amount = float(payment.total_amount)
        date_str = payment.created_at.strftime("%Y-%m-%d %H:%M:%S")
        description = f"Milestone Escrow Funding: {payment.milestone.title if payment.milestone else 'Project Milestone'}"
        receipt_tx_id = f"PAY-{payment.id}"
    else:
        raise ValueError(f"Unknown transaction type: {tx_type}")

    # Generate styled HTML
    html_content = f"""
    <html>
    <head>
        <style>
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; color: #333; margin: 40px; }}
            .receipt-box {{ border: 1px solid #eee; padding: 30px; border-radius: 10px; max-width: 800px; margin: auto; }}
            .logo {{ font-size: 24px; font-weight: bold; color: #1e3a8a; }}
            .title {{ font-size: 20px; font-weight: bold; color: #3b82f6; text-align: right; }}
            .details-table {{ width: 100%; margin-top: 30px; border-collapse: collapse; }}
            .details-table th, .details-table td {{ text-align: left; padding: 12px; border-bottom: 1px solid #eee; }}
            .details-table th {{ background-color: #f8fafc; font-weight: bold; color: #475569; }}
            .total-box {{ margin-top: 30px; text-align: right; font-size: 18px; font-weight: bold; color: #1e3a8a; }}
            .footer {{ margin-top: 50px; text-align: center; font-size: 12px; color: #94a3b8; border-top: 1px solid #eee; padding-top: 20px; }}
        </style>
    </head>
    <body>
        <div class="receipt-box">
            <table style="width: 100%;">
                <tr>
                    <td>
                        <div class="logo">Freelance<span style="color:#3b82f6;">Flow</span></div>
                        <div style="font-size: 12px; color: #64748b; margin-top: 5px;">Secure Platform Payouts</div>
                    </td>
                    <td style="text-align: right;">
                        <div class="title">TRANSACTION RECEIPT</div>
                        <div style="font-size: 12px; color: #64748b; margin-top: 5px;">Invoice ID: {receipt_tx_id}</div>
                    </td>
                </tr>
            </table>
            
            <hr style="border: 0; border-top: 2px solid #3b82f6; margin: 20px 0;">

            <table style="width: 100%; font-size: 14px; color: #475569;">
                <tr>
                    <td>
                        <strong>Billed To:</strong><br>
                        {user_name}<br>
                        Platform Account ID: {user.id}
                    </td>
                    <td style="text-align: right;">
                        <strong>Transaction Details:</strong><br>
                        Date: {date_str}<br>
                        Gateway: Razorpay Escrow
                    </td>
                </tr>
            </table>

            <table class="details-table">
                <thead>
                    <tr>
                        <th>Description</th>
                        <th style="text-align: right;">Amount</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>{description}</td>
                        <td style="text-align: right; font-weight: bold;">₹{amount:.2f} INR</td>
                    </tr>
                </tbody>
            </table>

            <div class="total-box">
                Total: ₹{amount:.2f} INR
            </div>

            <div class="footer">
                Thank you for choosing FreelanceFlow. If you have any questions, please contact support@freelanceflow.com.<br>
                This is a computer-generated transaction receipt. No signature required.
            </div>
        </div>
    </body>
    </html>
    """

    from xhtml2pdf import pisa
    from io import BytesIO
    from apps.worklogs.services.pdf_service import upload_to_azure_blob
    
    pdf_buffer = BytesIO()
    pisa_status = pisa.CreatePDF(html_content, dest=pdf_buffer)
    
    if pisa_status.err:
        raise Exception("PDF generation failed with xhtml2pdf errors.")
        
    blob_name = f"receipts/{user_id}/receipt_{receipt_tx_id}.pdf"
    pdf_url = upload_to_azure_blob(pdf_buffer.getvalue(), blob_name)
    return pdf_url



