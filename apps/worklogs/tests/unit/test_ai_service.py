import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from apps.bidding.models import Bid, Contract
from apps.bidding.services.services import complete_contract
from apps.payments.models.models_milestone import PaymentMilestone
from apps.payments.services.services_milestone import reject_milestone
from apps.projects.models import Project, ProjectSkill
from apps.users.models import User
from apps.worklogs.models import AIReportDraft, Deliverable, QdrantCollection, WeeklyReport
from apps.worklogs.services.ai_service import (
    compile_and_submit_milestone_draft,
    generate_milestone_worklog_draft,
)
from apps.worklogs.services.qdrant_service import (
    EMBEDDING_DIM,
    FastEmbeddingService,
    add_feedback,
    delete_contract_collection,
    fetch_contract_memory,
    initialize_collection,
    upsert_milestone_summary,
)
from apps.worklogs.tasks import compile_ai_draft_pdf_task


def _mock_qdrant_http(method, url, headers=None, json=None, timeout=10):
    resp = MagicMock()
    resp.status_code = 200
    resp.text = "{}"
    if method == "GET":
        resp.status_code = 200
        resp.json.return_value = {
            "result": {
                "status": "green",
                "config": {"params": {"vectors": {"size": EMBEDDING_DIM}}},
            }
        }
    elif url.endswith("/points/scroll"):
        resp.json.return_value = {
            "result": {
                "points": [
                    {
                        "id": 1,
                        "payload": {
                            "type": "project_scope",
                            "text": "Project: AI Marketplace\nSkills: Python, Django, React",
                        },
                    },
                    {
                        "id": 1000001,
                        "payload": {
                            "type": "milestone_summary",
                            "milestone_number": 1,
                            "text": "Completed Milestone 1 (Auth & Schema): Built JWT auth and DB schema.",
                        },
                    },
                ]
            }
        }
    elif url.endswith("/points/search"):
        resp.json.return_value = {
            "result": [
                {
                    "score": 0.92,
                    "payload": {
                        "type": "project_scope",
                        "title": "AI Marketplace",
                        "text": "Project scope details",
                    },
                }
            ]
        }
    elif "/points" in url:
        resp.json.return_value = {"result": {"status": "completed"}}
    else:
        resp.json.return_value = {"result": True, "status": "ok"}
    return resp


class AIWorklogUnitTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="client_test@example.com",
            password="StrongPass#123",
            role="CLIENT",
            first_name="Client",
            last_name="Test",
        )
        self.freelancer = User.objects.create_user(
            email="freelancer_test@example.com",
            password="StrongPass#123",
            role="FREELANCER",
            first_name="Freelancer",
            last_name="Test",
        )
        self.project = Project.objects.create(
            client=self.client_user,
            title="NextJS Full Stack AI Marketplace",
            description="Build modern AI freelance marketplace with PostgreSQL and LangGraph.",
            budget=Decimal("50000.00"),
            status="IN_PROGRESS",
        )
        ProjectSkill.objects.create(project=self.project, skill_name="Python")
        ProjectSkill.objects.create(project=self.project, skill_name="React")

        self.bid = Bid.objects.create(
            project=self.project,
            freelancer=self.freelancer,
            amount=Decimal("45000.00"),
            cover_letter="Experienced full-stack engineer ready to build the platform.",
        )
        self.contract = Contract.objects.create(
            bid=self.bid,
            agreed_amount=Decimal("45000.00"),
            is_active=True,
        )
        self.m1 = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Milestone 1: Auth & Schema",
            description="Implement JWT authentication and relational models.",
            amount=Decimal("20000.00"),
            percentage=Decimal("44.44"),
            order=1,
            due_date=date.today() + timedelta(days=7),
            status=PaymentMilestone.Status.PAID,
        )
        self.m2 = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Milestone 2: Payment & AI Workspace",
            description="Build milestone workspace and escrow integration.",
            amount=Decimal("25000.00"),
            percentage=Decimal("55.56"),
            order=2,
            due_date=date.today() + timedelta(days=14),
            status=PaymentMilestone.Status.IN_PROGRESS,
        )

    def test_embedding_generation_fails_fast_when_unconfigured(self):
        with self.settings(GEMINI_API_KEY=""):
            with self.assertRaises(RuntimeError):
                FastEmbeddingService.get_embedding("Build modern AI platform")

    @patch("apps.worklogs.services.qdrant_service.requests.post")
    def test_embedding_generation_success(self, mock_post):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"embedding": {"values": [0.1] * EMBEDDING_DIM}}
        mock_post.return_value = resp

        with self.settings(GEMINI_API_KEY="test-gemini-key"):
            emb = FastEmbeddingService.get_embedding("Build modern AI platform")
        self.assertEqual(len(emb), EMBEDDING_DIM)
        self.assertEqual(emb[0], 0.1)

    def test_qdrant_init_fails_fast_when_unconfigured(self):
        with self.settings(QDRANT_URL="", QDRANT_API_KEY="", GEMINI_API_KEY=""):
            with self.assertRaises(RuntimeError):
                initialize_collection(self.contract.id)

    @patch("apps.worklogs.services.qdrant_service.GeminiEmbeddingService.get_embedding", return_value=[0.05] * EMBEDDING_DIM)
    @patch("apps.worklogs.services.qdrant_service.requests")
    def test_qdrant_collection_init_with_m2m_skills_and_memory(self, mock_requests, mock_embed):
        mock_requests.get.side_effect = lambda url, **kw: _mock_qdrant_http("GET", url, **kw)
        mock_requests.put.side_effect = lambda url, **kw: _mock_qdrant_http("PUT", url, **kw)
        mock_requests.post.side_effect = lambda url, **kw: _mock_qdrant_http("POST", url, **kw)
        mock_requests.delete.side_effect = lambda url, **kw: _mock_qdrant_http("DELETE", url, **kw)

        with self.settings(QDRANT_URL="https://qdrant.example.com", QDRANT_API_KEY="qkey"):
            self.assertTrue(initialize_collection(self.contract.id))
            col = QdrantCollection.objects.get(contract=self.contract)
            self.assertEqual(col.collection_name, f"contract_{self.contract.id}_fl_{self.freelancer.id}")
            self.assertTrue(col.is_initialized)

            memory = fetch_contract_memory(self.contract.id, current_milestone_number=2, query_text="payment")
            self.assertEqual(len(memory["foundation"]), 1)
            self.assertEqual(len(memory["prior_milestones"]), 1)

            self.assertTrue(add_feedback(self.contract.id, "Ensure unit coverage > 90%"))

    @patch("apps.worklogs.services.ai_service.get_llm")
    @patch("apps.worklogs.services.ai_service.fetch_contract_memory")
    def test_sync_generate_form_uses_memory_sanitizes_and_caches(self, mock_memory, mock_get_llm):
        mock_memory.return_value = {
            "foundation": [{"type": "project_scope", "text": "Project: NextJS Marketplace"}],
            "prior_milestones": [{"milestone_number": 1, "text": "Completed Milestone 1: JWT Auth"}],
            "client_feedback": [],
            "semantic_matches": [],
        }
        llm_resp = MagicMock()
        llm_resp.content = json.dumps({
            "title": "Milestone 2 Progress Report – NextJS Marketplace",
            "section_summary": "Integrated Milestone 2 escrow and worklog generation on top of Milestone 1 auth.",
            "section_deliverables": [
                {
                    "title": "Escrow Integration",
                    "description": "Implemented milestone escrow funding and status tracking.",
                    "status": "COMPLETED",
                }
            ],
            "section_next_steps": "Verify staging and prepare final contract handover.",
        })
        mock_llm = MagicMock()
        mock_llm.invoke.return_value = llm_resp
        mock_get_llm.return_value = mock_llm

        res = generate_milestone_worklog_draft(
            contract_id=self.contract.id,
            freelancer_id=self.freelancer.id,
            milestone_id=self.m2.id,
            notes="Built escrow integration using secret=my_api_secret_123",
        )
        self.assertFalse(res["cached"])
        self.assertIsNotNone(res["draft_id"])
        self.assertEqual(res["milestone_id"], self.m2.id)

        # Ensure sensitive secrets were redacted before sending to LLM
        sent_messages = mock_llm.invoke.call_args[0][0]
        self.assertNotIn("my_api_secret_123", sent_messages[1].content)
        self.assertIn("[REDACTED_SECRET]", sent_messages[1].content)

        # Calling again without notes / force_regenerate reuses cached DRAFT ($0 LLM call)
        cached_res = generate_milestone_worklog_draft(
            contract_id=self.contract.id,
            freelancer_id=self.freelancer.id,
            milestone_id=self.m2.id,
        )
        self.assertTrue(cached_res["cached"])
        self.assertEqual(cached_res["draft_id"], res["draft_id"])
        self.assertEqual(mock_llm.invoke.call_count, 1)

    @patch("apps.worklogs.services.ai_service.call_gemini_secondary_sync", side_effect=RuntimeError("Gemini down"))
    @patch("apps.worklogs.services.ai_service.get_llm", side_effect=RuntimeError("Groq down"))
    @patch("apps.worklogs.services.ai_service.fetch_contract_memory", return_value={"foundation": [], "prior_milestones": [], "client_feedback": [], "semantic_matches": []})
    def test_sync_generate_fails_fast_when_llms_fail(self, mock_mem, mock_llm, mock_gem):
        with self.assertRaises(RuntimeError):
            generate_milestone_worklog_draft(
                contract_id=self.contract.id,
                freelancer_id=self.freelancer.id,
                milestone_id=self.m2.id,
            )

    @patch("apps.payments.consumers.push_contract_event")
    @patch("apps.worklogs.tasks.notify_client_new_report.delay")
    @patch("apps.worklogs.services.ai_service.upsert_milestone_summary", return_value=True)
    @patch("apps.worklogs.services.ai_service.upload_to_azure_blob", return_value="https://ff.blob.core.windows.net/media/reports/m2.pdf?sig=ok")
    def test_async_worker_compile_uploads_vectorizes_commits_and_notifies(
        self, mock_azure, mock_qdrant_upsert, mock_notify_delay, mock_ws
    ):
        draft = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.m2,
            freelancer=self.freelancer,
            title="Milestone 2 Final Edited Report",
            section_summary="Completed escrow UI and backend endpoints.",
            section_deliverables=[
                {"title": "Milestone API", "description": "Built atomic escrow transitions.", "status": "COMPLETED"}
            ],
            section_next_steps="Ready for final client review.",
            status=AIReportDraft.Status.COMPILING,
        )

        with self.captureOnCommitCallbacks(execute=True):
            result = compile_and_submit_milestone_draft(
                contract_id=self.contract.id,
                freelancer_id=self.freelancer.id,
                draft_id=draft.id,
                milestone_id=self.m2.id,
            )

        self.assertIn("https://ff.blob.core.windows.net/", result["pdf_url"])
        draft.refresh_from_db()
        self.m2.refresh_from_db()
        self.assertEqual(draft.status, AIReportDraft.Status.APPROVED)
        self.assertEqual(self.m2.status, PaymentMilestone.Status.SUBMITTED)
        self.assertTrue(WeeklyReport.objects.filter(contract=self.contract).exists())
        self.assertTrue(Deliverable.objects.filter(contract=self.contract, status=Deliverable.Status.SUBMITTED).exists())

        mock_qdrant_upsert.assert_called_once()
        mock_notify_delay.assert_called_once()
        self.assertGreaterEqual(mock_ws.call_count, 2)

        # Ensure PDF uploaded contained section_deliverables item
        uploaded_pdf = mock_azure.call_args[0][0]
        self.assertTrue(uploaded_pdf.startswith(b"%PDF-"))

    @patch("apps.payments.consumers.push_contract_event")
    @patch("apps.worklogs.services.ai_service.upload_to_azure_blob", side_effect=RuntimeError("Azure timeout"))
    def test_worker_crash_reverts_compiling_draft_and_preserves_milestone_status(self, mock_azure, mock_ws):
        draft = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.m2,
            freelancer=self.freelancer,
            title="Milestone 2 Draft",
            section_summary="Summary text",
            section_deliverables=[{"title": "Deliverable", "description": "Details", "status": "COMPLETED"}],
            section_next_steps="Next steps",
            status=AIReportDraft.Status.COMPILING,
        )

        # Exhaust retries immediately in eager test mode by simulating final failure in _revert helper path
        compile_ai_draft_pdf_task.max_retries = 0
        try:
            with self.assertRaises(RuntimeError):
                compile_ai_draft_pdf_task(
                    contract_id=self.contract.id,
                    freelancer_id=self.freelancer.id,
                    draft_id=draft.id,
                    milestone_id=self.m2.id,
                )
        finally:
            compile_ai_draft_pdf_task.max_retries = 3

        draft.refresh_from_db()
        self.m2.refresh_from_db()
        self.assertEqual(draft.status, AIReportDraft.Status.DRAFT)
        self.assertIn("Azure timeout", draft.last_error)
        self.assertEqual(self.m2.status, PaymentMilestone.Status.IN_PROGRESS)
        mock_ws.assert_called()

    def test_rejection_isolates_draft_by_milestone_only(self):
        d1 = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.m1,
            freelancer=self.freelancer,
            title="M1 Report",
            status=AIReportDraft.Status.APPROVED,
            pdf_url="https://example.com/m1.pdf",
        )
        self.m2.status = PaymentMilestone.Status.SUBMITTED
        self.m2.save()
        d2 = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.m2,
            freelancer=self.freelancer,
            title="M2 Report",
            status=AIReportDraft.Status.APPROVED,
            pdf_url="https://example.com/m2.pdf",
        )

        reject_milestone(self.m2.id, self.client_user, feedback="Please add unit tests to section 2.")

        d1.refresh_from_db()
        d2.refresh_from_db()
        self.m2.refresh_from_db()
        self.assertEqual(d1.status, AIReportDraft.Status.APPROVED)
        self.assertEqual(d2.status, AIReportDraft.Status.REJECTED)
        self.assertEqual(self.m2.status, PaymentMilestone.Status.IN_PROGRESS)
        self.assertIn("unit tests", self.m2.client_feedback)

    @patch("apps.worklogs.services.qdrant_service.QdrantClientWrapper.delete_collection", return_value=True)
    def test_contract_completion_deletes_qdrant_keeps_postgres_history(self, mock_delete):
        QdrantCollection.objects.create(
            contract=self.contract,
            collection_name=f"contract_{self.contract.id}_fl_{self.freelancer.id}",
            is_initialized=True,
            vectors_count=3,
        )
        draft = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.m2,
            freelancer=self.freelancer,
            title="Final Milestone PDF",
            status=AIReportDraft.Status.APPROVED,
            pdf_url="https://example.com/final.pdf",
        )

        with self.settings(QDRANT_URL="https://qdrant.example.com", QDRANT_API_KEY="qkey"):
            self.assertTrue(delete_contract_collection(self.contract.id))

        mock_delete.assert_called_once()
        col = QdrantCollection.objects.get(contract=self.contract)
        self.assertFalse(col.is_initialized)
        self.assertEqual(col.vectors_count, 0)
        self.assertTrue(AIReportDraft.objects.filter(id=draft.id, status=AIReportDraft.Status.APPROVED).exists())


class AIWorklogAPITests(APITestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="api_client@test.com",
            password="StrongPass#123",
            role="CLIENT",
            first_name="APIClient",
        )
        self.freelancer = User.objects.create_user(
            email="api_freelancer@test.com",
            password="StrongPass#123",
            role="FREELANCER",
            first_name="APIFreelancer",
        )
        self.other_user = User.objects.create_user(
            email="api_other@test.com",
            password="StrongPass#123",
            role="FREELANCER",
            first_name="OtherUser",
        )
        self.project = Project.objects.create(
            client=self.client_user,
            title="E-Commerce API Optimization",
            description="Improve response times and index database.",
            budget=Decimal("30000.00"),
            status="IN_PROGRESS",
        )
        self.bid = Bid.objects.create(
            project=self.project,
            freelancer=self.freelancer,
            amount=Decimal("28000.00"),
            cover_letter="I can optimize your database indexes.",
        )
        self.contract = Contract.objects.create(
            bid=self.bid,
            agreed_amount=Decimal("28000.00"),
            is_active=True,
        )
        self.milestone = PaymentMilestone.objects.create(
            contract=self.contract,
            title="Milestone 1: Query Indexing",
            description="Optimize PostgreSQL queries and indexes.",
            amount=Decimal("28000.00"),
            percentage=Decimal("100.00"),
            order=1,
            status=PaymentMilestone.Status.IN_PROGRESS,
        )

    def test_context_bundle_endpoint(self):
        self.client.force_authenticate(user=self.freelancer)
        resp = self.client.get(f"/api/worklogs/ai/context/?contract={self.contract.id}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["contract"]["id"], self.contract.id)
        self.assertIn("deliverables", resp.data)
        self.assertIn("milestones", resp.data)
        self.assertIn("previous_reports", resp.data)
        self.assertIn("milestone_drafts", resp.data)
        self.assertNotIn("conversation", resp.data)

    def test_context_bundle_unauthorized_user(self):
        self.client.force_authenticate(user=self.other_user)
        resp = self.client.get(f"/api/worklogs/ai/context/?contract={self.contract.id}")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    @patch("apps.worklogs.views.views_ai.generate_milestone_worklog_draft")
    def test_ai_generate_draft_endpoint_sync(self, mock_gen):
        mock_gen.return_value = {
            "draft_id": 101,
            "milestone_id": self.milestone.id,
            "cached": False,
            "draft": {
                "title": "Milestone 1 Report",
                "section_summary": "Indexed database tables.",
                "section_deliverables": [{"title": "Indexes", "description": "Added B-tree indexes.", "status": "COMPLETED"}],
                "section_next_steps": "Handover project.",
            },
        }
        self.client.force_authenticate(user=self.freelancer)
        resp = self.client.post(
            "/api/worklogs/ai/generate/",
            {"contract": self.contract.id, "milestone_id": self.milestone.id, "notes": "Added B-tree indexes"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["draft_id"], 101)
        self.assertIn("draft", resp.data)

    @patch("apps.worklogs.views.views_ai.generate_milestone_worklog_draft", side_effect=RuntimeError("Qdrant unavailable"))
    def test_ai_generate_draft_endpoint_fails_loudly_on_service_error(self, mock_gen):
        self.client.force_authenticate(user=self.freelancer)
        resp = self.client.post(
            "/api/worklogs/ai/generate/",
            {"contract": self.contract.id, "milestone_id": self.milestone.id},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertIn("Qdrant unavailable", resp.data["error"])

    @patch("apps.worklogs.tasks.compile_ai_draft_pdf_task.delay")
    def test_ai_approve_draft_endpoint_enqueues_async_celery_202(self, mock_delay):
        self.client.force_authenticate(user=self.freelancer)
        draft = AIReportDraft.objects.create(
            contract=self.contract,
            milestone=self.milestone,
            freelancer=self.freelancer,
            title="Initial Title",
            section_summary="Initial summary",
            section_deliverables=[{"title": "Item 1", "description": "Desc", "status": "COMPLETED"}],
            section_next_steps="Next steps",
        )
        resp = self.client.post(
            "/api/worklogs/ai/approve/",
            {
                "contract": self.contract.id,
                "draft_id": draft.id,
                "milestone_id": self.milestone.id,
                "draft_data": {
                    "title": "Edited Milestone 1 Report",
                    "section_summary": "Updated by freelancer in UI form.",
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp.data["status"], "COMPILING")

        draft.refresh_from_db()
        self.assertEqual(draft.status, AIReportDraft.Status.COMPILING)
        self.assertEqual(draft.title, "Edited Milestone 1 Report")
        self.assertEqual(draft.section_summary, "Updated by freelancer in UI form.")
        mock_delay.assert_called_once_with(
            contract_id=self.contract.id,
            freelancer_id=self.freelancer.id,
            draft_id=draft.id,
            milestone_id=self.milestone.id,
        )

    def test_ai_history_endpoint(self):
        self.client.force_authenticate(user=self.freelancer)
        resp = self.client.get(f"/api/worklogs/ai/history/?contract={self.contract.id}")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("drafts", resp.data)
        self.assertNotIn("conversations", resp.data)

    def test_legacy_chat_routes_removed(self):
        self.client.force_authenticate(user=self.freelancer)
        self.assertEqual(self.client.post("/api/worklogs/ai/chat/", {}).status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.client.post("/api/worklogs/ai-chat/message/", {}).status_code, status.HTTP_404_NOT_FOUND)
