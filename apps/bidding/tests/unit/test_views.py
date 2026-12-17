"""
Tests for apps.bidding views (BidViewSet, ContractViewSet).
Covers: list, create, accept, reject, withdraw endpoints.
"""
from unittest.mock import patch
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken
from apps.bidding.models import Bid, Contract
from apps.projects.tests.factories import (
    make_client,
    make_freelancer,
    make_project,
    make_bid,
    make_contract,
)
from apps.projects.models import Project
def auth_header(user):
    token = RefreshToken.for_user(user)
    return {"HTTP_AUTHORIZATION": f"Bearer {token.access_token}"}


class BidListCreateViewTests(APITestCase):
    def setUp(self):
        self.client_user = make_client()
        self.freelancer = make_freelancer()
        self.project = make_project(self.client_user)

    def test_freelancer_can_list_own_bids(self):
        make_bid(self.project, self.freelancer)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.get("/api/bids/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_freelancer_can_submit_bid(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.post("/api/bids/", {
            "project": self.project.id,
            "amount": 3000,
            "cover_letter": "This is a detailed cover letter with more than fifty characters here.",
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_client_cannot_submit_bid(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.post("/api/bids/", {
            "project": self.project.id,
            "amount": 3000,
            "cover_letter": "This is a detailed cover letter with more than fifty characters here.",
        })
        self.assertIn(response.status_code, [status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN])

    def test_unauthenticated_cannot_access_bids(self):
        response = self.client.get("/api/bids/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class BidAcceptRejectViewTests(APITestCase):
    def setUp(self):
        self.client_user = make_client()
        self.freelancer = make_freelancer()
        self.project = make_project(self.client_user)
        self.bid = make_bid(self.project, self.freelancer)

    @patch("apps.notifications.tasks.notify_freelancer_bid_accepted.delay")
    def test_client_can_accept_bid(self, mock_notify):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.post(f"/api/bids/{self.bid.id}/accept/")
        # Accept creates a contract, so view returns 201 CREATED
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])
        self.bid.refresh_from_db()
        self.assertEqual(self.bid.status, Bid.Status.ACCEPTED)

    def test_client_can_reject_bid(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.post(f"/api/bids/{self.bid.id}/reject/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.bid.refresh_from_db()
        self.assertEqual(self.bid.status, Bid.Status.REJECTED)

    def test_freelancer_can_withdraw_own_bid(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.delete(f"/api/bids/{self.bid.id}/")
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_204_NO_CONTENT])


class ContractViewTests(APITestCase):
    def setUp(self):
        self.client_user = make_client()
        self.freelancer = make_freelancer()
        self.project = make_project(self.client_user)
        self.bid = make_bid(self.project, self.freelancer, status=Bid.Status.ACCEPTED)
        self.contract = make_contract(self.bid)

    def test_freelancer_can_list_contracts(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.get("/api/contracts/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_client_can_list_contracts(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.get("/api/contracts/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_contract_detail_accessible_to_participant(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.get(f"/api/contracts/{self.contract.id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_complete_contract_sets_completed_status(self):
        from apps.bidding.services.services import complete_contract
        updated = complete_contract(self.contract.id)
        self.assertFalse(updated.is_active)
        self.assertEqual(updated.status, Contract.Status.COMPLETED)

    def test_contract_terminate_endpoint_creates_request(self):
        from apps.bidding.models import ContractTerminationRequest
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.post(
            f"/api/bidding/contracts/{self.contract.id}/terminate/",
            {"reason": "CLIENT_REQUEST", "explanation": "Project requirements changed significantly."},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(ContractTerminationRequest.objects.filter(contract=self.contract).exists())

    def test_contract_terminate_requires_explanation(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.client_user).access_token}")
        response = self.client.post(
            f"/api/bidding/contracts/{self.contract.id}/terminate/",
            {"reason": "CLIENT_REQUEST", "explanation": "   "},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_freelancer_can_rate_client_on_completed_contract(self):
        from apps.bidding.services.services import complete_contract
        from apps.users.models import ClientProfile
        ClientProfile.objects.get_or_create(user=self.client_user)
        complete_contract(self.contract.id)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.freelancer).access_token}")
        response = self.client.post(
            "/api/bidding/reviews/",
            {"contract_id": self.contract.id, "rating": 5, "review_text": "Great client!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.client_user.client_profile.refresh_from_db()
        self.assertEqual(float(self.client_user.client_profile.average_rating), 5.0)
        self.assertEqual(self.client_user.client_profile.total_reviews, 1)
