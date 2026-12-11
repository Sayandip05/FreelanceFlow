"""
Security tests for Client Wallet deposit, signature verification, and receipt auth.
"""
import hashlib
import hmac
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

import apps.payments.tasks  # ensure submodule is loaded for mock.patch
from apps.payments.models import ClientDeposit, ClientWallet, PaymentMilestone
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)


def _get_token(api_client, email, password):
    resp = api_client.post(
        "/api/users/token/",
        {"email": email, "password": password},
        format="json",
    )
    return resp.data.get("access", "")


def _sign_razorpay(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode(),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256,
    ).hexdigest()


class ClientWalletSecurityTest(TestCase):
    def setUp(self):
        self.api_client = APIClient()
        self.client_user = make_client(email="client1@wallet.test", password="StrongPass#123")
        self.other_client = make_client(email="client2@wallet.test", password="StrongPass#123")
        self.freelancer = make_freelancer(email="fl@wallet.test", password="StrongPass#123")

        self.token = _get_token(self.api_client, "client1@wallet.test", "StrongPass#123")
        self.api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.token}")

        self.other_project = make_project(self.other_client, title="Other Client Project", budget=2000)
        self.other_bid = make_bid(self.other_project, self.freelancer, amount=2000)
        self.other_contract = make_contract(self.other_bid)
        self.other_milestone = PaymentMilestone.objects.create(
            contract=self.other_contract,
            title="Other Milestone",
            description="Milestone owned by another client.",
            amount=Decimal("1000.00"),
            percentage=Decimal("50.00"),
            order=1,
        )

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    def test_confirm_deposit_rejects_missing_signature(self):
        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("500.00"),
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id="order_live_001",
        )
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": "order_live_001",
                "razorpay_payment_id": "pay_live_001",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data.get("code"), "invalid_signature")

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, ClientDeposit.Status.PENDING)
        wallet = ClientWallet.objects.filter(client=self.client_user).first()
        balance = wallet.balance if wallet else Decimal("0.00")
        self.assertEqual(balance, Decimal("0.00"))

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    def test_confirm_deposit_rejects_tampered_signature(self):
        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("750.00"),
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id="order_live_002",
        )
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": "order_live_002",
                "razorpay_payment_id": "pay_live_002",
                "razorpay_signature": "forged_signature_value",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data.get("code"), "invalid_signature")

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, ClientDeposit.Status.PENDING)
        self.assertFalse(ClientWallet.objects.filter(client=self.client_user, balance__gt=0).exists())

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    def test_confirm_deposit_accepts_valid_signature_and_blocks_replay(self):
        order_id = "order_live_003"
        payment_id = "pay_live_003"
        signature = _sign_razorpay(order_id, payment_id, "super_secret_razorpay_key")

        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("1200.00"),
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id=order_id,
        )

        resp1 = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature,
            },
            format="json",
        )
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(resp1.data["balance"])), Decimal("1200.00"))

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, ClientDeposit.Status.COMPLETED)
        self.assertEqual(deposit.razorpay_payment_id, payment_id)

        wallet = ClientWallet.objects.get(client=self.client_user)
        self.assertEqual(wallet.balance, Decimal("1200.00"))

        # Replay attempt must fail with 400 and not credit wallet again
        resp2 = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature,
            },
            format="json",
        )
        self.assertEqual(resp2.status_code, status.HTTP_400_BAD_REQUEST)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("1200.00"))

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    def test_confirm_deposit_rejects_mock_order_when_debug_false(self):
        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("600.00"),
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id="order_dep_mock_001",
        )
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": "order_dep_mock_001",
                "razorpay_payment_id": "pay_mock_001",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, ClientDeposit.Status.PENDING)
        wallet = ClientWallet.objects.filter(client=self.client_user).first()
        balance = wallet.balance if wallet else Decimal("0.00")
        self.assertEqual(balance, Decimal("0.00"))

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    @patch("apps.payments.views.views_client_wallet._get_razorpay_client")
    def test_deposit_rejects_mock_fallback_when_debug_false(self, mock_client):
        mock_client.return_value.order.create.side_effect = RuntimeError("Razorpay unreachable")

        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/",
            {"amount": "500.00"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertNotIn("is_mock", resp.data)
        self.assertEqual(ClientDeposit.objects.count(), 0)

    @override_settings(
        DEBUG=True,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    def test_confirm_deposit_requires_signature_for_non_mock_payment_id_even_in_debug(self):
        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("400.00"),
            status=ClientDeposit.Status.PENDING,
            razorpay_order_id="order_dep_mixed_001",
        )
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": "order_dep_mixed_001",
                "razorpay_payment_id": "pay_live_spoofed_001",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, ClientDeposit.Status.PENDING)

    @override_settings(
        DEBUG=True,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
        RAZORPAY_KEY_SECRET="placeholder_secret",
    )
    def test_deposit_rejects_other_users_milestone(self):
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/",
            {
                "amount": "1000.00",
                "auto_fund_milestone_id": self.other_milestone.id,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(ClientDeposit.objects.count(), 0)

    @override_settings(
        DEBUG=True,
        RAZORPAY_KEY_ID="rzp_test_placeholder",
        RAZORPAY_KEY_SECRET="placeholder_secret",
    )
    def test_deposit_rejects_nonexistent_milestone(self):
        resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/",
            {
                "amount": "1000.00",
                "auto_fund_milestone_id": 9999999,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(ClientDeposit.objects.count(), 0)

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_test_key",
        RAZORPAY_KEY_SECRET="super_secret_razorpay_key",
    )
    @patch("apps.payments.views.views_client_wallet._get_razorpay_client")
    def test_deposit_and_confirm_auto_funds_own_milestone(self, mock_client):
        own_project = make_project(self.client_user, title="Own Project", budget=2000)
        own_bid = make_bid(own_project, self.freelancer, amount=2000)
        own_contract = make_contract(own_bid)
        own_milestone = PaymentMilestone.objects.create(
            contract=own_contract,
            title="Own Milestone",
            description="Milestone owned by client1.",
            amount=Decimal("1000.00"),
            percentage=Decimal("50.00"),
            order=1,
        )
        mock_client.return_value.order.create.return_value = {"id": "order_live_auto_1"}

        dep_resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/",
            {
                "amount": "1000.00",
                "auto_fund_milestone_id": own_milestone.id,
            },
            format="json",
        )
        self.assertEqual(dep_resp.status_code, status.HTTP_201_CREATED)
        self.assertFalse(dep_resp.data["is_mock"])

        sig = _sign_razorpay("order_live_auto_1", "pay_live_auto_1", "super_secret_razorpay_key")
        conf_resp = self.api_client.post(
            "/api/payments/client-wallet/deposit/confirm/",
            {
                "razorpay_order_id": "order_live_auto_1",
                "razorpay_payment_id": "pay_live_auto_1",
                "razorpay_signature": sig,
            },
            format="json",
        )
        self.assertEqual(conf_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(str(conf_resp.data["balance"])), Decimal("0.00"))
        own_milestone.refresh_from_db()
        self.assertEqual(own_milestone.status, PaymentMilestone.Status.IN_PROGRESS)

    def test_deposit_rejects_non_positive_and_invalid_amounts(self):
        for bad_amount in ["0", "-100", "not-a-number"]:
            resp = self.api_client.post(
                "/api/payments/client-wallet/deposit/",
                {"amount": bad_amount},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("apps.payments.tasks.generate_receipt_pdf_task.delay")
    def test_receipt_rejects_query_param_jwt_and_allows_bearer(self, mock_delay):
        deposit = ClientDeposit.objects.create(
            client=self.client_user,
            amount=Decimal("300.00"),
            status=ClientDeposit.Status.COMPLETED,
            razorpay_order_id="order_dep_receipt_1",
        )

        # Unauthenticated client passing ?access=<jwt> must be rejected with 401
        anon_client = APIClient()
        resp_query = anon_client.get(
            f"/api/payments/transactions/{deposit.id}/receipt/?type=deposit&access={self.token}"
        )
        self.assertEqual(resp_query.status_code, status.HTTP_401_UNAUTHORIZED)
        mock_delay.assert_not_called()

        # Authenticated client using Authorization: Bearer <jwt> must succeed with 202
        resp_bearer = self.api_client.get(
            f"/api/payments/transactions/{deposit.id}/receipt/?type=deposit"
        )
        self.assertEqual(resp_bearer.status_code, status.HTTP_202_ACCEPTED)
        mock_delay.assert_called_once_with(deposit.id, "deposit", self.client_user.id)
