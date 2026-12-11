"""
Security unit tests for Task 1: Escrow, signature verification, ownership checks,
payment views, webhook idempotency, and withdrawal payout tasks.
"""
import hashlib
import hmac
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.db import IntegrityError
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.payments.models import (
    Escrow,
    Payment,
    PaymentEvent,
    PaymentMilestone,
    Wallet,
    WithdrawalRequest,
)
from apps.payments.services import (
    confirm_escrow_payment,
    create_escrow,
    create_milestone_escrow,
    is_mock_payments_allowed,
    verify_razorpay_signature,
)
from apps.payments.tasks import (
    process_razorpay_webhook_task,
    razorpay_payout_withdrawal_task,
)
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)
from core.exceptions import NotFoundError, PermissionDeniedError, ValidationError


def _sign_razorpay(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode(),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256,
    ).hexdigest()


class IsMockPaymentsAllowedTests(TestCase):
    @override_settings(DEBUG=False, ALLOW_MOCK_PAYMENTS=False, RAZORPAY_KEY_ID="")
    def test_false_when_debug_false_and_empty_key(self):
        self.assertFalse(is_mock_payments_allowed())

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_test_placeholder_123",
    )
    def test_false_when_debug_false_and_placeholder_key(self):
        self.assertFalse(is_mock_payments_allowed())

    @override_settings(
        DEBUG=True,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_realkey123",
    )
    def test_false_when_debug_true_and_real_key(self):
        self.assertFalse(is_mock_payments_allowed())

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="rzp_test_placeholder_abc")
    def test_true_when_debug_true_and_placeholder_key(self):
        self.assertTrue(is_mock_payments_allowed())

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="your_razorpay_key_id")
    def test_true_when_debug_true_and_default_placeholder_key(self):
        self.assertTrue(is_mock_payments_allowed())

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="")
    def test_true_when_debug_true_and_empty_key(self):
        self.assertTrue(is_mock_payments_allowed())

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=True,
        RAZORPAY_KEY_ID="rzp_test_placeholder_abc",
    )
    def test_true_when_allow_mock_payments_true_and_placeholder_key(self):
        self.assertTrue(is_mock_payments_allowed())

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=True,
        RAZORPAY_KEY_ID="rzp_live_realkey123",
    )
    def test_false_when_allow_mock_payments_true_but_real_key(self):
        self.assertFalse(is_mock_payments_allowed())


class CreateEscrowSecurityTests(TestCase):
    def setUp(self):
        self.client_user = make_client(email="escrow_cl@sec.test")
        self.freelancer = make_freelancer(email="escrow_fl@sec.test")
        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)
        self.milestone = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Milestone 1",
            description="Initial milestone",
            amount=Decimal("2500.00"),
            percentage=Decimal("50.00"),
            order=1,
        )

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="real_secret",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_escrow_fails_closed_when_razorpay_errors(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Gateway down")

        with self.assertRaises(ValidationError) as ctx:
            create_escrow(self.contract, self.client_user)

        self.assertIn("Failed to initialize payment gateway order", str(ctx.exception))
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="real_secret",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_milestone_escrow_fails_closed_when_razorpay_errors(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Gateway down")

        with self.assertRaises(ValidationError) as ctx:
            create_milestone_escrow(self.contract, self.client_user, self.milestone)

        self.assertIn("Failed to initialize payment gateway order", str(ctx.exception))
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="real_secret",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_escrow_creates_pending_payment_with_real_order(self, mock_client):
        mock_client.return_value.order.create.return_value = {"id": "order_real_123"}

        payment = create_escrow(self.contract, self.client_user)

        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.razorpay_order_id, "order_real_123")
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(
        DEBUG=True,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_escrow_uses_mock_when_allowed_without_api_call(self, mock_client):
        payment = create_escrow(self.contract, self.client_user)

        mock_client.assert_not_called()
        self.assertEqual(payment.status, Payment.Status.ESCROWED)
        self.assertTrue(payment.razorpay_order_id.startswith("order_mock_"))
        self.assertTrue(Escrow.objects.filter(payment=payment).exists())

    @override_settings(
        DEBUG=True,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_milestone_escrow_uses_mock_when_allowed_without_api_call(self, mock_client):
        payment = create_milestone_escrow(self.contract, self.client_user, self.milestone)

        mock_client.assert_not_called()
        self.assertEqual(payment.status, Payment.Status.ESCROWED)
        self.assertTrue(payment.razorpay_order_id.startswith("order_mock_"))
        self.milestone.refresh_from_db()
        self.assertEqual(self.milestone.status, PaymentMilestone.Status.IN_PROGRESS)


class VerifyRazorpaySignatureSecurityTests(TestCase):
    @override_settings(RAZORPAY_KEY_SECRET="")
    def test_empty_secret_always_returns_false(self):
        forged_sig = _sign_razorpay("order_1", "pay_1", "")
        self.assertFalse(verify_razorpay_signature("order_1", "pay_1", forged_sig))

    @override_settings(RAZORPAY_KEY_SECRET="valid_secret")
    def test_empty_inputs_return_false(self):
        self.assertFalse(verify_razorpay_signature("", "pay_1", "sig"))
        self.assertFalse(verify_razorpay_signature("order_1", "", "sig"))
        self.assertFalse(verify_razorpay_signature("order_1", "pay_1", ""))
        self.assertFalse(verify_razorpay_signature(None, "pay_1", "sig"))

    @override_settings(RAZORPAY_KEY_SECRET="valid_secret")
    def test_valid_signature_returns_true(self):
        sig = _sign_razorpay("order_1", "pay_1", "valid_secret")
        self.assertTrue(verify_razorpay_signature("order_1", "pay_1", sig))


class ConfirmEscrowPaymentOwnershipTests(TestCase):
    def setUp(self):
        self.client_user = make_client(email="owner_cl@sec.test")
        self.other_client = make_client(email="other_cl@sec.test")
        self.freelancer = make_freelancer(email="owner_fl@sec.test")
        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)
        self.payment = Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id="order_own_001",
        )

    def test_wrong_client_raises_permission_denied(self):
        with self.assertRaises(PermissionDeniedError):
            confirm_escrow_payment("order_own_001", "pay_1", client=self.other_client)

        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PENDING)
        self.assertFalse(Escrow.objects.filter(payment=self.payment).exists())

    def test_contract_client_succeeds(self):
        updated = confirm_escrow_payment("order_own_001", "pay_1", client=self.client_user)
        self.assertEqual(updated.status, Payment.Status.ESCROWED)
        self.assertTrue(Escrow.objects.filter(payment=updated).exists())

    def test_none_client_succeeds_for_webhook_compatibility(self):
        updated = confirm_escrow_payment("order_own_001", "pay_1", client=None)
        self.assertEqual(updated.status, Payment.Status.ESCROWED)


class PaymentViewsSecurityTests(TestCase):
    def setUp(self):
        self.client_user = make_client(email="view_cl@sec.test")
        self.other_client = make_client(email="view_other@sec.test")
        self.freelancer = make_freelancer(email="view_fl@sec.test")
        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_real",
        RAZORPAY_KEY_SECRET="test_key_secret",
    )
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_escrow_returns_inr_currency(self, mock_client):
        mock_client.return_value.order.create.return_value = {"id": "order_inr_001"}
        api_client = APIClient()
        api_client.force_authenticate(user=self.client_user)

        resp = api_client.post(
            "/api/payments/escrow/",
            {"contract_id": self.contract.id},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["currency"], "INR")
        self.assertEqual(resp.data["razorpay_order_id"], "order_inr_001")

    @override_settings(RAZORPAY_KEY_SECRET="verify_secret")
    def test_verify_payment_enforces_client_ownership_and_404(self):
        Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id="order_verify_001",
        )

        # Other client with valid signature must receive 403
        other_api = APIClient()
        other_api.force_authenticate(user=self.other_client)
        sig = _sign_razorpay("order_verify_001", "pay_verify_001", "verify_secret")
        resp_403 = other_api.post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": "order_verify_001",
                "razorpay_payment_id": "pay_verify_001",
                "razorpay_signature": sig,
            },
            format="json",
        )
        self.assertEqual(resp_403.status_code, status.HTTP_403_FORBIDDEN)

        # Unknown order with valid signature must receive 404
        owner_api = APIClient()
        owner_api.force_authenticate(user=self.client_user)
        missing_sig = _sign_razorpay("order_missing_999", "pay_verify_001", "verify_secret")
        resp_404 = owner_api.post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": "order_missing_999",
                "razorpay_payment_id": "pay_verify_001",
                "razorpay_signature": missing_sig,
            },
            format="json",
        )
        self.assertEqual(resp_404.status_code, status.HTTP_404_NOT_FOUND)

        # Contract client with valid signature succeeds with 200
        resp_200 = owner_api.post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": "order_verify_001",
                "razorpay_payment_id": "pay_verify_001",
                "razorpay_signature": sig,
            },
            format="json",
        )
        self.assertEqual(resp_200.status_code, status.HTTP_200_OK)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="wh_secret")
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_webhook_invalid_signature_does_not_log_raw_signature(self, mock_client):
        import razorpay

        mock_client.return_value.utility.verify_webhook_signature.side_effect = (
            razorpay.errors.SignatureVerificationError("bad", "sig")
        )
        raw_sig = "secret_header_value_do_not_log_12345"
        payload = {"event": "payment.captured", "payload": {}}

        with self.assertLogs("apps.payments.views", level="WARNING") as cm:
            resp = APIClient().post(
                "/api/payments/webhook/",
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_X_RAZORPAY_SIGNATURE=raw_sig,
                HTTP_X_RAZORPAY_EVENT_ID="evt_bad_sig_1",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["reason"], "invalid_signature")
        joined_logs = "\n".join(cm.output)
        self.assertIn("evt_bad_sig_1", joined_logs)
        self.assertNotIn(raw_sig, joined_logs)


class WebhookAndWithdrawalTasksSecurityTests(TestCase):
    def setUp(self):
        self.client_user = make_client(email="task_cl@sec.test")
        self.freelancer = make_freelancer(email="task_fl@sec.test")
        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)
        self.payment = Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id="order_task_001",
        )
        self.wallet = Wallet.objects.create(
            user=self.freelancer,
            balance=Decimal("1000.00"),
            withdrawn_amount=Decimal("500.00"),
        )
        self.withdrawal = WithdrawalRequest.objects.create(
            freelancer=self.freelancer,
            amount=Decimal("500.00"),
            status=WithdrawalRequest.Status.PENDING,
        )

    def test_webhook_task_handles_duplicate_payment_event_integrity_error(self):
        PaymentEvent.objects.create(
            payment=self.payment,
            razorpay_event_id="evt_race_001",
            event_type="payment.failed",
        )

        # Simulate concurrent duplicate bypassing initial check
        with patch(
            "apps.payments.services.has_payment_event_been_processed",
            return_value=False,
        ):
            process_razorpay_webhook_task(
                "evt_race_001",
                "payment.failed",
                {"payment": {"entity": {"order_id": "order_task_001"}}},
            )

        self.assertEqual(
            PaymentEvent.objects.filter(razorpay_event_id="evt_race_001").count(),
            1,
        )

    def test_webhook_task_captured_handles_integrity_error_on_record_payment_event(self):
        with patch(
            "apps.payments.tasks.confirm_escrow_payment",
            return_value=self.payment,
        ), patch(
            "apps.payments.tasks.record_payment_event",
            side_effect=IntegrityError("duplicate key"),
        ):
            # Must not raise
            process_razorpay_webhook_task(
                "evt_race_002",
                "payment.captured",
                {"payment": {"entity": {"id": "pay_1", "order_id": "order_task_001"}}},
            )

    @patch("apps.payments.tasks._get_razorpay_client")
    def test_withdrawal_task_skips_non_pending_request(self, mock_client):
        self.withdrawal.status = WithdrawalRequest.Status.FAILED
        self.withdrawal.save()

        razorpay_payout_withdrawal_task(self.withdrawal.id)

        mock_client.assert_not_called()
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("1000.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("500.00"))

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_real",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_withdrawal_task_never_simulates_in_prod_when_missing_config(self, mock_client):
        razorpay_payout_withdrawal_task(self.withdrawal.id)

        mock_client.assert_not_called()
        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))

    @override_settings(
        DEBUG=True,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    def test_withdrawal_task_simulates_when_mock_payments_allowed(self):
        razorpay_payout_withdrawal_task(self.withdrawal.id)

        self.withdrawal.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.COMPLETED)
        self.assertEqual(self.withdrawal.razorpay_payout_id, "payout_mock_simulated")

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_real",
        RAZORPAY_ACCOUNT_NUMBER="acc_real_123",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_withdrawal_task_retries_without_refund_before_max_retries(self, mock_client):
        self.freelancer.freelancer_profile.razorpay_fund_account_id = "fa_real_123"
        self.freelancer.freelancer_profile.save()

        mock_client.return_value.payout.create.side_effect = RuntimeError("Transient timeout")

        with patch.object(
            razorpay_payout_withdrawal_task,
            "retry",
            side_effect=RuntimeError("RetryTriggered"),
        ) as mock_retry, patch.object(
            razorpay_payout_withdrawal_task,
            "request_stack",
        ) as mock_stack:
            mock_stack.top = SimpleNamespace(retries=0)
            with self.assertRaises(RuntimeError):
                razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        mock_retry.assert_called_once()
        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.PENDING)
        self.assertEqual(self.wallet.balance, Decimal("1000.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("500.00"))

    @override_settings(
        DEBUG=False,
        ALLOW_MOCK_PAYMENTS=False,
        RAZORPAY_KEY_ID="rzp_live_real",
        RAZORPAY_ACCOUNT_NUMBER="acc_real_123",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_withdrawal_task_refunds_only_when_retries_exhausted_and_does_not_retry(self, mock_client):
        self.freelancer.freelancer_profile.razorpay_fund_account_id = "fa_real_123"
        self.freelancer.freelancer_profile.save()

        mock_client.return_value.payout.create.side_effect = RuntimeError("Permanent failure")

        with patch.object(
            razorpay_payout_withdrawal_task,
            "retry",
        ) as mock_retry, patch.object(
            razorpay_payout_withdrawal_task,
            "request_stack",
        ) as mock_stack:
            mock_stack.top = SimpleNamespace(retries=razorpay_payout_withdrawal_task.max_retries)
            razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        mock_retry.assert_not_called()
        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))
