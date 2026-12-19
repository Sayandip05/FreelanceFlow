"""
Unit & API tests for the Overdue Milestone "Report Ghosting & Refund" Rule.
Covers:
- PaymentMilestone OVERDUE / REFUNDED statuses, overdue_at, Notification types, grace setting
- sync_overdue_milestones (boundary, unfunded, submitted, null due_date, idempotency, lazy sync)
- complete_milestone accepting OVERDUE before refund is claimed
- claim_overdue_escrow_refund & POST /api/payments/milestones/<id>/claim-refund/
  (multi-milestone partial PAID preservation, double-refund block, 403 auth, late submission race,
   Qdrant cleanup + notifications on commit, lazy overdue transition on direct claim)
- PaymentMilestoneSerializer fields (overdue_at, refund_eligible_at, can_claim_refund)
- production.py SECURE_REDIRECT_EXEMPT includes r"^health/"
"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.bidding.models import Contract
from apps.notifications.models import Notification
from apps.payments.models import Escrow, Payment
from apps.payments.models.models_client_wallet import ClientWallet
from apps.payments.models.models_milestone import PaymentMilestone
from apps.payments.serializers.serializers_extended import PaymentMilestoneSerializer
from apps.payments.services.services_milestone import (
    complete_milestone,
    get_contract_milestones,
    sync_overdue_milestones,
)
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)


def _create_funded_milestone(contract, order, amount, due_date, m_status=PaymentMilestone.Status.IN_PROGRESS, p_status=Payment.Status.ESCROWED):
    milestone = PaymentMilestone.objects.create(
        contract=contract,
        title=f"Milestone {order}",
        description=f"Scope for milestone {order}",
        amount=Decimal(str(amount)),
        percentage=Decimal("25.00"),
        order=order,
        due_date=due_date,
        status=m_status,
    )
    payment = Payment.objects.create(
        contract=contract,
        milestone=milestone,
        total_amount=Decimal(str(amount)),
        status=p_status,
        razorpay_order_id=f"order_test_{contract.id}_{order}",
        razorpay_payment_id=f"pay_test_{contract.id}_{order}",
    )
    Escrow.objects.create(payment=payment, held_amount=Decimal(str(amount)))
    return milestone, payment


class OverdueMilestoneRefundTests(TestCase):
    def setUp(self):
        self.client_user = make_client(email="client@overdue.test")
        self.freelancer = make_freelancer(email="freelancer@overdue.test")
        self.other_client = make_client(email="other@overdue.test")
        self.project = make_project(self.client_user, budget=3000)
        self.bid = make_bid(self.project, self.freelancer, amount=3000)
        self.contract = make_contract(self.bid)
        self.today = timezone.now().date()

        self.client_api = APIClient()
        self.client_api.force_authenticate(user=self.client_user)
        self.freelancer_api = APIClient()
        self.freelancer_api.force_authenticate(user=self.freelancer)
        self.other_client_api = APIClient()
        self.other_client_api.force_authenticate(user=self.other_client)

    def test_models_and_grace_setting_exist(self):
        self.assertEqual(PaymentMilestone.Status.OVERDUE, "OVERDUE")
        self.assertEqual(PaymentMilestone.Status.REFUNDED, "REFUNDED")
        field = PaymentMilestone._meta.get_field("overdue_at")
        self.assertTrue(field.null and field.blank)
        self.assertEqual(Notification.Type.MILESTONE_OVERDUE, "MILESTONE_OVERDUE")
        self.assertEqual(Notification.Type.ESCROW_REFUNDED, "ESCROW_REFUNDED")
        self.assertEqual(settings.MILESTONE_OVERDUE_GRACE_DAYS, 3)

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_sync_overdue_flags_only_funded_in_progress_past_grace_days(self):
        m_overdue, _ = _create_funded_milestone(self.contract, 1, "1000.00", self.today - timedelta(days=4))
        m_boundary, _ = _create_funded_milestone(self.contract, 2, "500.00", self.today - timedelta(days=3))
        m_pending = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Unfunded",
            description="Pending escrow",
            amount=Decimal("500.00"),
            percentage=Decimal("25.00"),
            order=3,
            due_date=self.today - timedelta(days=10),
            status=PaymentMilestone.Status.PENDING,
        )
        m_submitted, _ = _create_funded_milestone(
            self.contract, 4, "500.00", self.today - timedelta(days=10),
            m_status=PaymentMilestone.Status.SUBMITTED,
        )
        m_no_due, _ = _create_funded_milestone(self.contract, 5, "500.00", None)

        updated = sync_overdue_milestones(contract_id=self.contract.id, reference_date=self.today)
        self.assertEqual(updated, 1)

        m_overdue.refresh_from_db()
        m_boundary.refresh_from_db()
        m_pending.refresh_from_db()
        m_submitted.refresh_from_db()
        m_no_due.refresh_from_db()

        self.assertEqual(m_overdue.status, PaymentMilestone.Status.OVERDUE)
        self.assertIsNotNone(m_overdue.overdue_at)
        self.assertEqual(m_boundary.status, PaymentMilestone.Status.IN_PROGRESS)
        self.assertEqual(m_pending.status, PaymentMilestone.Status.PENDING)
        self.assertEqual(m_submitted.status, PaymentMilestone.Status.SUBMITTED)
        self.assertEqual(m_no_due.status, PaymentMilestone.Status.IN_PROGRESS)

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_sync_overdue_is_idempotent_and_notifies_once(self):
        _create_funded_milestone(self.contract, 1, "1000.00", self.today - timedelta(days=5))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(sync_overdue_milestones(contract_id=self.contract.id, reference_date=self.today), 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(sync_overdue_milestones(contract_id=self.contract.id, reference_date=self.today), 0)
        self.assertEqual(
            Notification.objects.filter(type=Notification.Type.MILESTONE_OVERDUE).count(),
            2,
        )

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_get_contract_milestones_runs_lazy_sync_and_serializer_fields(self):
        _create_funded_milestone(self.contract, 1, "1000.00", self.today - timedelta(days=4))
        milestones = list(get_contract_milestones(self.contract.id))
        self.assertEqual(milestones[0].status, PaymentMilestone.Status.OVERDUE)
        data = PaymentMilestoneSerializer(milestones[0]).data
        self.assertTrue(data["can_claim_refund"])
        self.assertIsNotNone(data["overdue_at"])
        self.assertEqual(
            data["refund_eligible_at"],
            self.today.isoformat(),
        )

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_complete_milestone_allows_overdue_and_blocks_refund(self):
        m_overdue, _ = _create_funded_milestone(
            self.contract, 1, "1000.00", self.today - timedelta(days=5),
            m_status=PaymentMilestone.Status.OVERDUE,
        )
        completed = complete_milestone(m_overdue.id, self.freelancer, deliverable_description="Late delivery")
        self.assertEqual(completed.status, PaymentMilestone.Status.SUBMITTED)
        resp = self.client_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_claim_refund_credits_wallet_preserves_paid_and_terminates(self):
        m1, p1 = _create_funded_milestone(
            self.contract, 1, "1000.00", self.today - timedelta(days=20),
            m_status=PaymentMilestone.Status.PAID, p_status=Payment.Status.RELEASED,
        )
        m2, p2 = _create_funded_milestone(
            self.contract, 2, "1500.00", self.today - timedelta(days=5),
            m_status=PaymentMilestone.Status.OVERDUE, p_status=Payment.Status.ESCROWED,
        )
        m3, p3 = _create_funded_milestone(
            self.contract, 3, "500.00", self.today + timedelta(days=10),
            m_status=PaymentMilestone.Status.IN_PROGRESS, p_status=Payment.Status.ESCROWED,
        )

        with patch("apps.worklogs.tasks.delete_qdrant_collection_task.delay") as mock_del:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client_api.post(
                    f"/api/payments/milestones/{m2.id}/claim-refund/",
                    {"reason": "No response for 5 days"},
                    format="json",
                )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(resp.data["refunded_amount"]), Decimal("2000.00"))
        self.assertEqual(resp.data["contract_status"], Contract.Status.TERMINATED)
        self.assertEqual(set(resp.data["refunded_milestone_ids"]), {m2.id, m3.id})

        wallet = ClientWallet.objects.get(client=self.client_user)
        self.assertEqual(wallet.balance, Decimal("2000.00"))

        m1.refresh_from_db(); m2.refresh_from_db(); m3.refresh_from_db()
        p1.refresh_from_db(); p2.refresh_from_db(); p3.refresh_from_db()
        self.contract.refresh_from_db()

        self.assertEqual(m1.status, PaymentMilestone.Status.PAID)
        self.assertEqual(p1.status, Payment.Status.RELEASED)
        self.assertEqual(m2.status, PaymentMilestone.Status.REFUNDED)
        self.assertEqual(p2.status, Payment.Status.REFUNDED)
        self.assertEqual(p2.refund_amount, Decimal("1500.00"))
        self.assertEqual(m3.status, PaymentMilestone.Status.REFUNDED)
        self.assertEqual(p3.status, Payment.Status.REFUNDED)
        self.assertEqual(self.contract.status, Contract.Status.TERMINATED)
        self.assertFalse(self.contract.is_active)

        import inspect
        from apps.worklogs.tasks import delete_qdrant_collection_task

        mock_del.assert_called_once_with(self.contract.id)
        sig_params = list(inspect.signature(delete_qdrant_collection_task.run).parameters.keys())
        self.assertEqual(sig_params, ["contract_id"])
        self.assertEqual(
            Notification.objects.filter(type=Notification.Type.ESCROW_REFUNDED).count(),
            2,
        )

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_claim_refund_preserves_submitted_milestones_and_keeps_contract_active(self):
        m_submitted, p_submitted = _create_funded_milestone(
            self.contract, 1, "1000.00", self.today - timedelta(days=10),
            m_status=PaymentMilestone.Status.SUBMITTED, p_status=Payment.Status.ESCROWED,
        )
        m_overdue, p_overdue = _create_funded_milestone(
            self.contract, 2, "1200.00", self.today - timedelta(days=5),
            m_status=PaymentMilestone.Status.OVERDUE, p_status=Payment.Status.ESCROWED,
        )
        with patch("apps.worklogs.tasks.delete_qdrant_collection_task.delay") as mock_del:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client_api.post(
                    f"/api/payments/milestones/{m_overdue.id}/claim-refund/",
                    {"reason": ["non-string-input"]},
                    format="json",
                )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(resp.data["refunded_amount"]), Decimal("1200.00"))
        self.assertEqual(resp.data["contract_status"], Contract.Status.ACTIVE)
        self.assertEqual(resp.data["refunded_milestone_ids"], [m_overdue.id])

        m_submitted.refresh_from_db(); p_submitted.refresh_from_db()
        m_overdue.refresh_from_db(); p_overdue.refresh_from_db()
        self.contract.refresh_from_db()
        self.assertEqual(m_submitted.status, PaymentMilestone.Status.SUBMITTED)
        self.assertEqual(p_submitted.status, Payment.Status.ESCROWED)
        self.assertEqual(m_overdue.status, PaymentMilestone.Status.REFUNDED)
        self.assertEqual(p_overdue.status, Payment.Status.REFUNDED)
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)
        mock_del.assert_not_called()

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_complete_milestone_rejects_terminated_and_refunded_milestone(self):
        from django.core.exceptions import ValidationError as DjangoValidationError
        m_overdue, _ = _create_funded_milestone(
            self.contract, 1, "800.00", self.today - timedelta(days=5),
            m_status=PaymentMilestone.Status.OVERDUE,
        )
        self.client_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/")
        with self.assertRaises(DjangoValidationError):
            complete_milestone(m_overdue.id, self.freelancer, deliverable_description="Too late")

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_claim_refund_rejects_double_refund_and_unauthorized_users(self):
        m_overdue, _ = _create_funded_milestone(
            self.contract, 1, "1000.00", self.today - timedelta(days=5),
            m_status=PaymentMilestone.Status.OVERDUE,
        )
        self.assertEqual(
            self.freelancer_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.other_client_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/").status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client_api.post(f"/api/payments/milestones/{m_overdue.id}/claim-refund/").status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        wallet = ClientWallet.objects.get(client=self.client_user)
        self.assertEqual(wallet.balance, Decimal("1000.00"))

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_claim_refund_rejects_in_grace_submitted_and_pending(self):
        m_in_grace, _ = _create_funded_milestone(self.contract, 1, "500.00", self.today - timedelta(days=1))
        m_submitted, _ = _create_funded_milestone(
            self.contract, 2, "500.00", self.today - timedelta(days=10),
            m_status=PaymentMilestone.Status.SUBMITTED,
        )
        m_pending = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Pending",
            description="No escrow",
            amount=Decimal("500.00"),
            percentage=Decimal("25.00"),
            order=3,
            due_date=self.today - timedelta(days=10),
            status=PaymentMilestone.Status.PENDING,
        )
        self.assertEqual(
            self.client_api.post(f"/api/payments/milestones/{m_in_grace.id}/claim-refund/").status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client_api.post(f"/api/payments/milestones/{m_submitted.id}/claim-refund/").status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client_api.post(f"/api/payments/milestones/{m_pending.id}/claim-refund/").status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    @override_settings(MILESTONE_OVERDUE_GRACE_DAYS=3)
    def test_claim_refund_lazy_transitions_in_progress_past_grace(self):
        m_late, _ = _create_funded_milestone(self.contract, 1, "800.00", self.today - timedelta(days=6))
        resp = self.client_api.post(f"/api/payments/milestones/{m_late.id}/claim-refund/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(resp.data["refunded_amount"]), Decimal("800.00"))

    def test_production_settings_exempts_health_from_ssl_redirect(self):
        from pathlib import Path
        content = Path("config/settings/production.py").read_text()
        self.assertIn('SECURE_REDIRECT_EXEMPT = [r"^health/"]', content)
