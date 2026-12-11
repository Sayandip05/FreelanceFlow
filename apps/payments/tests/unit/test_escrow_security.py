"""
Security unit tests for escrow creation, payment verification ownership,
currency alignment, and webhook signature log redaction.
"""
import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

import razorpay
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.payments.models import Escrow, Payment
from apps.payments.models.models_milestone import PaymentMilestone
from apps.payments.services import (
    confirm_escrow_payment,
    create_escrow,
    create_milestone_escrow,
    is_mock_payment_allowed,
    verify_razorpay_signature,
)
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)
from core.exceptions import PermissionDeniedError, ValidationError


def _build_signature(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode(),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256,
    ).hexdigest()


class EscrowSecurityTest(TestCase):

    def setUp(self):
        self.api_client = APIClient()
        self.client_user = make_client(email="client@escrowsec.test")
        self.other_client = make_client(email="other@escrowsec.test")
        self.freelancer = make_freelancer(email="fl@escrowsec.test")
        self.project = make_project(self.client_user, budget=Decimal("5000.00"))
        self.bid = make_bid(self.project, self.freelancer, amount=Decimal("5000.00"))
        self.contract = make_contract(self.bid, agreed_amount=Decimal("5000.00"))
        self.milestone = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Milestone 1",
            description="Initial deliverable",
            amount=Decimal("2500.00"),
            percentage=Decimal("50.00"),
            order=1,
        )

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="rzp_test_placeholder")
    def test_is_mock_payment_allowed_matrix(self):
        self.assertTrue(is_mock_payment_allowed())

        with override_settings(DEBUG=True, RAZORPAY_KEY_ID=""):
            self.assertTrue(is_mock_payment_allowed())

        with override_settings(DEBUG=True, RAZORPAY_KEY_ID="your_razorpay_key_id"):
            self.assertTrue(is_mock_payment_allowed())

        with override_settings(DEBUG=True, RAZORPAY_KEY_ID="rzp_live_real_key_123"):
            self.assertFalse(is_mock_payment_allowed())

        with override_settings(DEBUG=False, RAZORPAY_KEY_ID="rzp_test_placeholder"):
            self.assertFalse(is_mock_payment_allowed())

        with override_settings(DEBUG=False, RAZORPAY_KEY_ID=""):
            self.assertFalse(is_mock_payment_allowed())

    def test_verify_razorpay_signature_rejects_empty_secret_and_invalid_inputs(self):
        with override_settings(RAZORPAY_KEY_SECRET=""):
            self.assertFalse(verify_razorpay_signature("order_1", "pay_1", "sig_1"))

        with override_settings(RAZORPAY_KEY_SECRET="secret_123"):
            self.assertFalse(verify_razorpay_signature("", "pay_1", "sig_1"))
            self.assertFalse(verify_razorpay_signature("order_1", "", "sig_1"))
            self.assertFalse(verify_razorpay_signature("order_1", "pay_1", ""))
            self.assertFalse(verify_razorpay_signature(None, "pay_1", "sig_1"))
            self.assertFalse(verify_razorpay_signature("order_1", 123, "sig_1"))
            self.assertFalse(verify_razorpay_signature("order_1", "pay_1", ["sig"]))

    @override_settings(DEBUG=False, RAZORPAY_KEY_ID="rzp_test_placeholder")
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_milestone_escrow_fails_closed_when_debug_false(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Razorpay error")

        self.assertFalse(is_mock_payment_allowed())
        with self.assertRaises(ValidationError):
            create_milestone_escrow(self.contract, self.client_user, self.milestone)

        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(DEBUG=False, RAZORPAY_KEY_ID="rzp_test_placeholder")
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_escrow_fails_closed_when_debug_false(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Razorpay error")

        with self.assertRaises(ValidationError):
            create_escrow(self.contract, self.client_user)

        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="rzp_live_real_key_123")
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_milestone_escrow_fails_closed_with_live_key_even_in_debug(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Razorpay error")

        self.assertFalse(is_mock_payment_allowed())
        with self.assertRaises(ValidationError):
            create_milestone_escrow(self.contract, self.client_user, self.milestone)

        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    @override_settings(DEBUG=True, RAZORPAY_KEY_ID="rzp_test_placeholder")
    @patch("apps.payments.services.services._get_razorpay_client")
    def test_create_milestone_escrow_allows_mock_when_debug_true_and_placeholder(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Local dev offline")

        self.assertTrue(is_mock_payment_allowed())
        payment = create_milestone_escrow(self.contract, self.client_user, self.milestone)

        payment.refresh_from_db()
        self.assertTrue(payment.razorpay_order_id.startswith("order_mock_"))
        self.assertEqual(payment.status, Payment.Status.ESCROWED)
        self.assertTrue(Escrow.objects.filter(payment=payment).exists())

    @override_settings(RAZORPAY_KEY_SECRET="verify_test_secret")
    def test_verify_payment_rejects_non_contract_client_even_with_valid_signature(self):
        order_id = "order_verify_ownership_001"
        payment_id = "pay_verify_ownership_001"
        payment = Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id=order_id,
        )
        valid_sig = _build_signature(order_id, payment_id, "verify_test_secret")
        payload = {
            "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": valid_sig,
        }

        for caller in (self.freelancer, self.other_client):
            self.api_client.force_authenticate(user=caller)
            resp = self.api_client.post("/api/payments/verify/", payload, format="json")
            self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(resp.data.get("code"), "permission_denied")
            payment.refresh_from_db()
            self.assertEqual(payment.status, Payment.Status.PENDING)
            self.assertFalse(Escrow.objects.filter(payment=payment).exists())

        # Contract client with valid signature succeeds
        self.api_client.force_authenticate(user=self.client_user)
        resp = self.api_client.post("/api/payments/verify/", payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.ESCROWED)

    @override_settings(RAZORPAY_KEY_SECRET="verify_test_secret")
    def test_verify_payment_returns_404_when_order_not_found(self):
        order_id = "order_missing_999"
        payment_id = "pay_123"
        valid_sig = _build_signature(order_id, payment_id, "verify_test_secret")
        self.api_client.force_authenticate(user=self.client_user)
        resp = self.api_client.post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": valid_sig,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_confirm_escrow_payment_enforces_client_ownership_when_provided(self):
        payment = Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id="order_service_own_001",
        )
        with self.assertRaises(PermissionDeniedError):
            confirm_escrow_payment("order_service_own_001", "pay_001", client=self.other_client)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)

        confirmed = confirm_escrow_payment("order_service_own_001", "pay_001", client=self.client_user)
        self.assertEqual(confirmed.status, Payment.Status.ESCROWED)

    @override_settings(RAZORPAY_KEY_SECRET="verify_test_secret")
    @patch("apps.payments.views.views.confirm_escrow_payment", side_effect=RuntimeError("sensitive db detail"))
    def test_verify_payment_does_not_leak_internal_exception_message(self, _mock_confirm):
        order_id = "order_err_001"
        payment_id = "pay_err_001"
        Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id=order_id,
        )
        valid_sig = _build_signature(order_id, payment_id, "verify_test_secret")
        self.api_client.force_authenticate(user=self.client_user)
        resp = self.api_client.post(
            "/api/payments/verify/",
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": valid_sig,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("sensitive db detail", str(resp.data))

    @patch("apps.payments.services.services._get_razorpay_client")
    def test_escrow_endpoint_returns_inr_currency(self, mock_client):
        mock_client.return_value.order.create.return_value = {
            "id": "order_live_inr_001",
            "amount": 500000,
            "currency": "INR",
        }
        self.api_client.force_authenticate(user=self.client_user)
        resp = self.api_client.post(
            "/api/payments/escrow/",
            {"contract_id": self.contract.id},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data.get("currency"), "INR")
        self.assertEqual(resp.data.get("razorpay_order_id"), "order_live_inr_001")

    @patch("apps.payments.services.services._get_razorpay_client")
    def test_razorpay_webhook_omits_raw_signature_from_warning_log(self, mock_client):
        mock_client.return_value.utility.verify_webhook_signature.side_effect = (
            razorpay.errors.SignatureVerificationError("bad sig")
        )
        secret_sig = "super_secret_forged_sig_value"
        payload = json.dumps({"event": "payment.captured", "payload": {}})

        with self.assertLogs("apps.payments.views", level="WARNING") as cm:
            resp = self.api_client.post(
                "/api/payments/webhook/",
                data=payload,
                content_type="application/json",
                HTTP_X_RAZORPAY_SIGNATURE=secret_sig,
                HTTP_X_RAZORPAY_EVENT_ID="evt_log_check_1",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        log_output = "\n".join(cm.output)
        self.assertIn("evt_log_check_1", log_output)
        self.assertIn("has_signature=True", log_output)
        self.assertNotIn(secret_sig, log_output)
