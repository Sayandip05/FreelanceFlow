"""
Access-control security tests for milestone read endpoints on PaymentMilestoneViewSet.

Covered endpoints:
- GET /api/payments/milestones/<pk>/milestones/
- GET /api/payments/milestones/<pk>/milestone-progress/
"""
from decimal import Decimal
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.payments.models.models_milestone import PaymentMilestone
from apps.projects.tests.factories import (
    make_bid,
    make_client,
    make_contract,
    make_freelancer,
    make_project,
)


class MilestoneAccessControlTests(TestCase):

    def setUp(self):
        self.client_user = make_client(email="client@ms.test")
        self.freelancer = make_freelancer(email="freelancer@ms.test")
        self.other_client = make_client(email="other_client@ms.test")
        self.other_freelancer = make_freelancer(email="other_freelancer@ms.test")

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

        self.milestones_url = f"/api/payments/milestones/{self.contract.id}/milestones/"
        self.progress_url = f"/api/payments/milestones/{self.contract.id}/milestone-progress/"

    def _auth_client(self, user):
        api_client = APIClient()
        api_client.force_authenticate(user=user)
        return api_client

    def test_contract_client_can_view_milestones_and_progress(self):
        api_client = self._auth_client(self.client_user)

        milestones_resp = api_client.get(self.milestones_url)
        progress_resp = api_client.get(self.progress_url)

        self.assertEqual(milestones_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(milestones_resp.data), 1)
        self.assertEqual(milestones_resp.data[0]["id"], self.milestone.id)

        self.assertEqual(progress_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(progress_resp.data["total_count"], 1)

    def test_contract_freelancer_can_view_milestones_and_progress(self):
        api_client = self._auth_client(self.freelancer)

        milestones_resp = api_client.get(self.milestones_url)
        progress_resp = api_client.get(self.progress_url)

        self.assertEqual(milestones_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(milestones_resp.data), 1)
        self.assertEqual(milestones_resp.data[0]["id"], self.milestone.id)

        self.assertEqual(progress_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(progress_resp.data["total_count"], 1)

    def test_unrelated_client_gets_403_on_both_endpoints(self):
        api_client = self._auth_client(self.other_client)

        milestones_resp = api_client.get(self.milestones_url)
        progress_resp = api_client.get(self.progress_url)

        self.assertEqual(milestones_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(progress_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_unrelated_freelancer_gets_403_on_both_endpoints(self):
        api_client = self._auth_client(self.other_freelancer)

        milestones_resp = api_client.get(self.milestones_url)
        progress_resp = api_client.get(self.progress_url)

        self.assertEqual(milestones_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(progress_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_unauthenticated_user_gets_401_on_both_endpoints(self):
        api_client = APIClient()

        milestones_resp = api_client.get(self.milestones_url)
        progress_resp = api_client.get(self.progress_url)

        self.assertEqual(milestones_resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(progress_resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_nonexistent_contract_gets_404_on_both_endpoints(self):
        api_client = self._auth_client(self.client_user)
        missing_id = 999999

        milestones_resp = api_client.get(f"/api/payments/milestones/{missing_id}/milestones/")
        progress_resp = api_client.get(f"/api/payments/milestones/{missing_id}/milestone-progress/")

        self.assertEqual(milestones_resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(progress_resp.status_code, status.HTTP_404_NOT_FOUND)
