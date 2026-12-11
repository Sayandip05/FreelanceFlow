"""
Unit tests for milestone participant authorization, upcoming query validation,
withdrawal payout security/retry handling, and webhook idempotency.
"""
from decimal import Decimal
from unittest.mock import MagicMock, patch

from celery.exceptions import Retry
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.payments.models import Payment, PaymentEvent, PaymentMilestone, Wallet, WithdrawalRequest
from apps.payments.tasks import process_razorpay_webhook_task, razorpay_payout_withdrawal_task
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)
from apps.users.models import FreelancerProfile


class MilestoneParticipantAuthorizationTest(TestCase):
    """Verify participant access control on milestone read/write/progress endpoints."""

    def setUp(self):
        self.client_user = make_client(email="client_ms@test.com")
        self.freelancer = make_freelancer(email="freelancer_ms@test.com")
        self.other_user = make_client(email="outsider_ms@test.com")
        self.other_freelancer = make_freelancer(email="outsider_fl_ms@test.com")

        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)
        self.milestone = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Phase 1",
            description="Initial deliverable",
            amount=Decimal("2500.00"),
            percentage=Decimal("50.00"),
            order=1,
        )

    def _auth_client(self, user):
        api_client = APIClient()
        api_client.force_authenticate(user=user)
        return api_client

    def test_client_can_read_milestones_and_progress(self):
        api_client = self._auth_client(self.client_user)

        ms_resp = api_client.get(f"/api/payments/milestones/{self.contract.id}/milestones/")
        self.assertEqual(ms_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ms_resp.data), 1)
        self.assertEqual(ms_resp.data[0]["title"], "Phase 1")

        prog_resp = api_client.get(f"/api/payments/milestones/{self.contract.id}/milestone-progress/")
        self.assertEqual(prog_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(prog_resp.data["total_count"], 1)

    def test_freelancer_can_read_milestones_and_progress(self):
        api_client = self._auth_client(self.freelancer)

        ms_resp = api_client.get(f"/api/payments/milestones/{self.contract.id}/milestones/")
        self.assertEqual(ms_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ms_resp.data), 1)

        prog_resp = api_client.get(f"/api/payments/milestones/{self.contract.id}/milestone-progress/")
        self.assertEqual(prog_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(prog_resp.data["total_count"], 1)

    def test_unrelated_users_get_403_on_milestones_and_progress(self):
        for outsider in (self.other_user, self.other_freelancer):
            api_client = self._auth_client(outsider)

            get_ms = api_client.get(f"/api/payments/milestones/{self.contract.id}/milestones/")
            self.assertEqual(get_ms.status_code, status.HTTP_403_FORBIDDEN)

            post_ms = api_client.post(
                f"/api/payments/milestones/{self.contract.id}/milestones/",
                {"title": "Unauthorized", "amount": "500.00"},
                format="json",
            )
            self.assertEqual(post_ms.status_code, status.HTTP_403_FORBIDDEN)

            prog_resp = api_client.get(
                f"/api/payments/milestones/{self.contract.id}/milestone-progress/"
            )
            self.assertEqual(prog_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_missing_contract_returns_404(self):
        api_client = self._auth_client(self.client_user)

        get_ms = api_client.get("/api/payments/milestones/999999/milestones/")
        self.assertEqual(get_ms.status_code, status.HTTP_404_NOT_FOUND)

        post_ms = api_client.post(
            "/api/payments/milestones/999999/milestones/",
            {"title": "Missing", "amount": "500.00"},
            format="json",
        )
        self.assertEqual(post_ms.status_code, status.HTTP_404_NOT_FOUND)

        prog_resp = api_client.get("/api/payments/milestones/999999/milestone-progress/")
        self.assertEqual(prog_resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_upcoming_validates_and_clamps_query_params(self):
        api_client = self._auth_client(self.client_user)

        bad_days = api_client.get("/api/payments/milestones/upcoming/?days=abc")
        self.assertEqual(bad_days.status_code, status.HTTP_400_BAD_REQUEST)

        bad_limit = api_client.get("/api/payments/milestones/upcoming/?limit=xyz")
        self.assertEqual(bad_limit.status_code, status.HTTP_400_BAD_REQUEST)

        # Negative/huge values should be clamped instead of raising OverflowError or AssertionError
        extreme_resp = api_client.get("/api/payments/milestones/upcoming/?days=999999999&limit=-5")
        self.assertEqual(extreme_resp.status_code, status.HTTP_200_OK)


class WithdrawalTaskSecurityTest(TestCase):
    """Verify production gating, locking/idempotency, and retry/refund behavior in withdrawal payouts."""

    def setUp(self):
        self.freelancer = make_freelancer(email="fl_withdraw@test.com")
        self.profile, _ = FreelancerProfile.objects.get_or_create(user=self.freelancer)
        self.profile.razorpay_fund_account_id = "fa_test_123"
        self.profile.save(update_fields=["razorpay_fund_account_id"])

        # Wallet after deducting a ₹1000 withdrawal from an initial ₹1500 balance
        self.wallet = Wallet.objects.create(
            user=self.freelancer,
            balance=Decimal("500.00"),
            withdrawn_amount=Decimal("1000.00"),
        )
        self.withdrawal = WithdrawalRequest.objects.create(
            freelancer=self.freelancer,
            amount=Decimal("1000.00"),
            status=WithdrawalRequest.Status.PENDING,
        )

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_production_missing_account_number_fails_and_refunds_without_simulation(self, mock_rzp):
        razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()

        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertNotEqual(self.withdrawal.razorpay_payout_id, "payout_mock_simulated")
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))
        mock_rzp.assert_not_called()

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_test_placeholder_key",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_production_never_simulates_even_with_placeholder_key(self, mock_rzp):
        razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()

        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertEqual(self.withdrawal.razorpay_payout_id, "")
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))
        mock_rzp.assert_not_called()

    @override_settings(
        DEBUG=True,
        RAZORPAY_KEY_ID="rzp_test_realkey",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_debug_with_real_key_and_missing_account_number_does_not_simulate(self, mock_rzp):
        razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()

        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))
        mock_rzp.assert_not_called()

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="2323230000000000",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_skips_execution_when_status_not_pending(self, mock_rzp):
        for non_pending in (WithdrawalRequest.Status.FAILED, WithdrawalRequest.Status.COMPLETED):
            self.withdrawal.status = non_pending
            self.withdrawal.save(update_fields=["status"])

            razorpay_payout_withdrawal_task.run(self.withdrawal.id)

            self.withdrawal.refresh_from_db()
            self.wallet.refresh_from_db()
            self.assertEqual(self.withdrawal.status, non_pending)
            self.assertEqual(self.wallet.balance, Decimal("500.00"))
            self.assertEqual(self.wallet.withdrawn_amount, Decimal("1000.00"))
            mock_rzp.assert_not_called()

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="2323230000000000",
    )
    @patch("apps.payments.tasks._get_razorpay_client")
    def test_transient_retry_does_not_refund_and_final_failure_refunds_once(self, mock_rzp):
        mock_rzp.return_value.payout.create.side_effect = ConnectionError("Temporary Razorpay outage")

        # Attempt 1 (retries=0 < max_retries=3): must stay PENDING, not refund, and schedule retry
        with patch.object(
            razorpay_payout_withdrawal_task,
            "retry",
            side_effect=Retry("Retrying"),
        ) as mock_retry:
            razorpay_payout_withdrawal_task.push_request(retries=0)
            try:
                with self.assertRaises(Retry):
                    razorpay_payout_withdrawal_task.run(self.withdrawal.id)
            finally:
                razorpay_payout_withdrawal_task.pop_request()

            mock_retry.assert_called_once()

        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.PENDING)
        self.assertEqual(self.wallet.balance, Decimal("500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("1000.00"))

        # Final attempt (retries=3 == max_retries=3): must mark FAILED and refund once
        razorpay_payout_withdrawal_task.push_request(retries=3)
        try:
            razorpay_payout_withdrawal_task.run(self.withdrawal.id)
        finally:
            razorpay_payout_withdrawal_task.pop_request()

        self.withdrawal.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(self.withdrawal.status, WithdrawalRequest.Status.FAILED)
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))

        # Subsequent duplicate delivery after final failure must be a no-op (no double refund)
        razorpay_payout_withdrawal_task.run(self.withdrawal.id)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))

    @override_settings(
        DEBUG=False,
        RAZORPAY_KEY_ID="rzp_live_realkey",
        RAZORPAY_KEY_SECRET="secret",
        RAZORPAY_ACCOUNT_NUMBER="",
    )
    def test_refund_clamps_withdrawn_amount_at_zero(self):
        self.wallet.withdrawn_amount = Decimal("200.00")
        self.wallet.save(update_fields=["withdrawn_amount"])

        razorpay_payout_withdrawal_task.run(self.withdrawal.id)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("1500.00"))
        self.assertEqual(self.wallet.withdrawn_amount, Decimal("0.00"))


class WebhookRaceIdempotencyTest(TestCase):
    """Verify duplicate payment.captured webhook deliveries do not fail or double-record."""

    def setUp(self):
        self.client_user = make_client(email="cl_wh_race@test.com")
        self.freelancer = make_freelancer(email="fl_wh_race@test.com")
        self.project = make_project(self.client_user, budget=5000)
        self.bid = make_bid(self.project, self.freelancer, amount=5000)
        self.contract = make_contract(self.bid)
        self.payment = Payment.objects.create(
            contract=self.contract,
            total_amount=Decimal("5000.00"),
            status=Payment.Status.PENDING,
            razorpay_order_id="order_race_001",
        )

    def test_duplicate_payment_captured_webhook_is_idempotent(self):
        event_data = {
            "payment": {
                "entity": {
                    "id": "pay_race_001",
                    "order_id": "order_race_001",
                }
            }
        }
        process_razorpay_webhook_task.run("evt_race_001", "payment.captured", event_data)
        process_razorpay_webhook_task.run("evt_race_001", "payment.captured", event_data)

        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.ESCROWED)
        self.assertEqual(PaymentEvent.objects.filter(razorpay_event_id="evt_race_001").count(), 1)
