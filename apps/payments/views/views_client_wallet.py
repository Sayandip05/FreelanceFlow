from rest_framework import views, permissions, status
from rest_framework.response import Response
from decimal import Decimal, InvalidOperation
import logging
import uuid
from django.db import transaction
from apps.payments.models import (
    ClientWallet,
    ClientDeposit,
    Payment,
    PaymentMilestone,
    WithdrawalRequest,
)
from apps.payments.services.services import (
    _get_razorpay_client,
    fund_milestone_from_wallet_service,
    is_mock_payment_allowed,
    verify_razorpay_signature,
)

logger = logging.getLogger("apps.payments.client_wallet")

class ClientWalletDetailView(views.APIView):
    """
    GET /api/payments/client-wallet/
    Get the client's current wallet balance and deposit history.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        if request.user.role != 'CLIENT':
            return Response(
                {"error": "Only clients have access to funding wallets."},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        wallet, _ = ClientWallet.objects.get_or_create(client=request.user)
        deposits = ClientDeposit.objects.filter(client=request.user)
        
        # Also fetch direct milestone payments made from the wallet (identified by mock order id)
        milestone_payments = Payment.objects.filter(
            contract__bid__project__client=request.user,
            razorpay_order_id__startswith="order_wallet_"
        ).select_related('milestone')
        
        history = []
        for d in deposits:
            history.append({
                "type": "DEPOSIT",
                "id": d.id,
                "amount": float(d.amount),
                "status": d.status,
                "created_at": d.created_at.isoformat(),
                "description": f"Loaded funds via Razorpay"
            })
            
        for p in milestone_payments:
            history.append({
                "type": "PAYMENT",
                "id": p.id,
                "amount": float(p.total_amount),
                "status": "COMPLETED" if p.status == Payment.Status.ESCROWED else p.status,
                "created_at": p.created_at.isoformat(),
                "description": f"Funded Milestone: {p.milestone.title if p.milestone else 'N/A'}"
            })
            
        # Sort history by date descending
        history.sort(key=lambda x: x["created_at"], reverse=True)

        return Response({
            "balance": float(wallet.balance),
            "history": history
        }, status=status.HTTP_200_OK)


class ClientWalletDepositView(views.APIView):
    """
    POST /api/payments/client-wallet/deposit/
    Initiate loading funds into the client's wallet.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        if request.user.role != 'CLIENT':
            return Response(
                {"error": "Only clients can add funds to wallets."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        amount = request.data.get("amount")
        milestone_id = request.data.get("auto_fund_milestone_id")

        if amount is None or str(amount).strip() == "":
            return Response(
                {"error": "Deposit amount is required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            amount_dec = Decimal(str(amount))
        except (InvalidOperation, ValueError, TypeError):
            return Response(
                {"error": "Invalid deposit amount format."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not amount_dec.is_finite() or amount_dec <= 0:
            return Response(
                {"error": "Amount must be greater than zero."},
                status=status.HTTP_400_BAD_REQUEST
            )

        milestone = None
        if milestone_id is not None and milestone_id != "":
            try:
                milestone = PaymentMilestone.objects.select_related(
                    "contract__bid__project"
                ).get(id=milestone_id)
            except (PaymentMilestone.DoesNotExist, ValueError, TypeError):
                return Response(
                    {"error": "Milestone not found."},
                    status=status.HTTP_404_NOT_FOUND
                )
            if milestone.contract.bid.project.client != request.user:
                return Response(
                    {"error": "You do not have permission to fund this milestone."},
                    status=status.HTTP_403_FORBIDDEN
                )

        allow_mock = is_mock_payment_allowed()
        razorpay_order = None
        if not allow_mock:
            try:
                order_data = {
                    'amount': int(amount_dec * 100),  # paise
                    'currency': 'INR',
                    'receipt': f'deposit_{uuid.uuid4().hex[:10]}',
                }
                razorpay_order = _get_razorpay_client().order.create(data=order_data)
                order_id = razorpay_order['id']
            except Exception as e:
                logger.error("Failed to create Razorpay order for client deposit: %s", e, exc_info=True)
                return Response(
                    {"error": "Payment gateway unavailable. Please try again."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE
                )
        else:
            order_id = f"order_dep_{uuid.uuid4().hex[:12]}"

        # Save Deposit Request
        ClientDeposit.objects.create(
            client=request.user,
            amount=amount_dec,
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id=order_id,
            auto_fund_milestone=milestone
        )

        return Response({
            "order_id": order_id,
            "amount": float(amount_dec),
            "is_mock": allow_mock
        }, status=status.HTTP_201_CREATED)


class ClientWalletConfirmDepositView(views.APIView):
    """
    POST /api/payments/client-wallet/deposit/confirm/
    Verify and confirm payment for loading wallet balance.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        order_id = request.data.get("razorpay_order_id")
        payment_id = request.data.get("razorpay_payment_id")

        if not order_id or not payment_id:
            return Response(
                {"error": "Order ID and Payment ID are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        is_mock_order = isinstance(order_id, str) and order_id.startswith("order_dep_")
        if is_mock_order and not is_mock_payment_allowed():
            return Response(
                {"error": "Mock deposits are disabled."},
                status=status.HTTP_403_FORBIDDEN
            )

        is_valid_mock_payment = (
            is_mock_order
            and is_mock_payment_allowed()
            and isinstance(payment_id, str)
            and payment_id.startswith("pay_mock_")
        )
        if not is_valid_mock_payment:
            signature = request.data.get("razorpay_signature")
            if not signature or not isinstance(signature, str):
                return Response(
                    {"error": "Payment signature is required.", "code": "invalid_signature"},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if not verify_razorpay_signature(order_id, payment_id, signature):
                return Response(
                    {"error": "Invalid payment signature.", "code": "invalid_signature"},
                    status=status.HTTP_400_BAD_REQUEST
                )

        with transaction.atomic():
            try:
                deposit = ClientDeposit.objects.select_for_update().get(
                    razorpay_order_id=order_id,
                    client=request.user
                )
            except ClientDeposit.DoesNotExist:
                return Response(
                    {"error": "Deposit transaction not found."},
                    status=status.HTTP_404_NOT_FOUND
                )

            if deposit.status != ClientDeposit.Status.PENDING:
                return Response(
                    {"error": "Deposit has already been processed."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if deposit.auto_fund_milestone_id:
                milestone = deposit.auto_fund_milestone
                if milestone.contract.bid.project.client != request.user:
                    return Response(
                        {"error": "You do not have permission to fund this milestone."},
                        status=status.HTTP_403_FORBIDDEN
                    )

            # Update deposit status
            deposit.status = ClientDeposit.Status.COMPLETED
            deposit.razorpay_payment_id = payment_id
            deposit.save(update_fields=["status", "razorpay_payment_id", "updated_at"])

            # Lock wallet & update balance
            wallet, _ = ClientWallet.objects.select_for_update().get_or_create(client=request.user)
            current_balance = (
                wallet.balance if isinstance(wallet.balance, Decimal) else Decimal(str(wallet.balance))
            )
            wallet.balance = current_balance + deposit.amount
            wallet.save(update_fields=["balance", "updated_at"])

            # If this deposit was triggered by a "Top-up & Pay" flow, automatically fund the milestone
            if deposit.auto_fund_milestone_id:
                milestone = deposit.auto_fund_milestone
                if wallet.balance >= milestone.amount:
                    fund_milestone_from_wallet_service(milestone, request.user)
                    wallet.refresh_from_db()
                    logger.info("Automatically funded milestone %s after top-up deposit %s", milestone.id, deposit.id)

        return Response({
            "message": "Deposit confirmed successfully and wallet balance updated.",
            "balance": float(wallet.balance)
        }, status=status.HTTP_200_OK)


class DownloadTransactionReceiptView(views.APIView):
    """
    GET /api/payments/transactions/<id>/receipt/?type=<deposit|withdrawal|payment>
    Generates and downloads a styled PDF transaction receipt.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id, *args, **kwargs):

        tx_type = request.query_params.get("type", "payment").lower()
        
        # Load transaction details based on type
        amount = 0.0
        tx_id = f"TXN-{id}"
        date_str = ""
        description = ""
        user_name = request.user.get_full_name() or request.user.email
        
        if tx_type == "deposit":
            try:
                deposit = ClientDeposit.objects.get(id=id, client=request.user)
                amount = float(deposit.amount)
                date_str = deposit.created_at.strftime("%Y-%m-%d %H:%M:%S")
                description = f"Wallet Deposit (Order: {deposit.razorpay_order_id})"
                tx_id = f"DEP-{deposit.id}"
            except ClientDeposit.DoesNotExist:
                return Response({"error": "Deposit transaction not found."}, status=status.HTTP_404_NOT_FOUND)
                
        elif tx_type == "withdrawal":
            try:
                withdrawal = WithdrawalRequest.objects.get(id=id, freelancer=request.user)
                amount = float(withdrawal.amount)
                date_str = withdrawal.created_at.strftime("%Y-%m-%d %H:%M:%S")
                description = f"Wallet Withdrawal (Payout: {withdrawal.razorpay_payout_id or 'Simulated'})"
                tx_id = f"WTH-{withdrawal.id}"
            except WithdrawalRequest.DoesNotExist:
                return Response({"error": "Withdrawal transaction not found."}, status=status.HTTP_404_NOT_FOUND)
                
        else:
            try:
                payment = Payment.objects.get(id=id)
                # Verify that either the client or freelancer belongs to this contract
                if payment.contract.client != request.user and payment.contract.bid.freelancer != request.user:
                    return Response({"error": "Access denied."}, status=status.HTTP_403_FORBIDDEN)
                amount = float(payment.total_amount)
                date_str = payment.created_at.strftime("%Y-%m-%d %H:%M:%S")
                description = f"Milestone Escrow Funding: {payment.milestone.title if payment.milestone else 'Project Milestone'}"
                tx_id = f"PAY-{payment.id}"
            except Payment.DoesNotExist:
                return Response({"error": "Payment transaction not found."}, status=status.HTTP_404_NOT_FOUND)

        # Enqueue background task
        from apps.payments.tasks import generate_receipt_pdf_task
        generate_receipt_pdf_task.delay(id, tx_type, request.user.id)
        
        return Response({
            "status": "processing",
            "message": "Receipt generation started. You will be notified when it is ready.",
            "tx_id": tx_id
        }, status=status.HTTP_202_ACCEPTED)

