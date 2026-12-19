# FreelanceFlow

**A freelance marketplace built to stop ghosting after partial payments — using milestone escrow, AI-generated worklog PDFs, and real-time contracts.**

[![Django](https://img.shields.io/badge/Django-4.2-092E20?style=for-the-badge&logo=django)](https://www.djangoproject.com/)
[![React](https://img.shields.io/badge/React-18-61DAFB?style=for-the-badge&logo=react)](https://react.dev/)
[![Vite](https://img.shields.io/badge/Vite-6.0-646CFF?style=for-the-badge&logo=vite)](https://vitejs.dev/)
[![Qdrant](https://img.shields.io/badge/Qdrant-Vector_Cloud-DC2626?style=for-the-badge&logo=qdrant)](https://qdrant.tech/)
[![Groq](https://img.shields.io/badge/Groq-openai%2Fgpt--oss--120b-F55036?style=for-the-badge)](https://groq.com/)
[![Gemini](https://img.shields.io/badge/Google_Gemini-2.0_Flash-4285F4?style=for-the-badge&logo=google)](https://ai.google.dev/)
[![Docker](https://img.shields.io/badge/Docker-Enabled-2496ED?style=for-the-badge&logo=docker)](https://www.docker.com/)

---

## Why We Built This Project

FreelanceFlow started as a **final-year project** inspired by a real **B2B Services** startup problem statement from **Razorpay**:

> **"Why do freelancers ghost projects after partial payments without accountability systems?"**
>
> *Businesses hiring ad-hoc freelancers through informal channels experience high churn rates when workers disappear mid-project after receiving partial payments, leaving companies with incomplete deliverables and no legal framework to recover damages or enforce completion.*

| Severity | TAM | Whitespace | Frequency | Itch Score |
| :---: | :---: | :---: | :---: | :---: |
| **8** | **7** | **7.5** | **7** | **76** |

![Razorpay B2B Services Problem Statement](docs/assets/razorpay-problem-statement.jpg)

### How FreelanceFlow Solves It (Simple View)

| Problem | What FreelanceFlow Does | Status |
| :--- | :--- | :---: |
| Informal chats & vague agreements | Structured `Project → Bid → Contract` workflow with contract-scoped messaging | Implemented |
| Paying money upfront blindly | **Milestone Escrow:** funds stay locked in Razorpay Escrow / `ClientWallet` until the client approves each milestone | Implemented |
| No clear proof of work | **1-Click AI Milestone Worklog:** AI reads contract context from PostgreSQL + Qdrant, fills an editable form, builds a PDF on Azure Blob, emails the client, and saves a `DeliveryProof` | Implemented |
| No reputation cost | Two-way **Reviews** (overall, communication, quality, professionalism) tied to contracts | Implemented |
| No way to raise issues | **Dispute** (`POST /api/payments/disputes/`) and **Termination** (`POST /api/bidding/contracts/{id}/terminate/`) request APIs *(admin UI pending)* | Partial |
| Missed deadlines with silence | **Overdue "Claim Escrow Refund" Rule:** funded milestones past `due_date + 3 days` with no submission become `OVERDUE`, letting the client refund held escrow to `ClientWallet` and terminate the contract ([plan](docs/superpowers/plans/2026-12-20-overdue-milestone-ghosting-refund.md)) | Implemented |

> **Honest scope:** Software cannot replace courts to force work or recover damages above escrow. FreelanceFlow focuses on **prevention, held-escrow protection, and clear proof-of-work records** so informal ghosting becomes much harder.

### How to Defend It (Viva / Review Q&A)
- **2-line pitch:** *"Inspired by Razorpay's B2B Services Problem #76 (Itch 76, Severity 8), this prototype focuses on what software can actually enforce: milestone-locked escrow, structured AI-documented worklog PDFs, two-way reviews, and overdue escrow refund protection."*
- **"What if the freelancer takes Milestone 1 and ghosts?"** → *"Paid work (M1) is already delivered and approved. All remaining escrowed funds (M2+) are protected and refundable, and every deliverable/timestamp stays archived as evidence."*
- **"Where is the legal framework?"** → *"Enforcing legal damages requires courts, KYC, and e-sign laws — intentionally out of scope for an academic software prototype. FreelanceFlow prevents the loss before legal action is needed."*

### Market Comparison (Why This Still Matters)

Major marketplaces **do** have escrow and unresponsive-freelancer refund timeouts — Razorpay's problem statement specifically highlights **informal off-platform hiring** (WhatsApp/email/direct bank transfers) where none of those safeguards exist:

| Platform | Held Escrow & Milestones | Unresponsive-Freelancer Timeout | Built-in AI Milestone Worklog PDFs |
| :--- | :---: | :--- | :---: |
| **Upwork** | Yes | Client refund request → **7 days** to respond, else refunded (14-day auto-release on submitted work) | No |
| **Fiverr** | Yes (orders) | Resolution Center cancel → **48 hours** to respond, else auto-refunded (3-day auto-complete on delivery) | No |
| **Freelancer.com** | Yes (MPS) | Dispute → **4 days** to respond, else closed in client's favor (contested → paid arbitration) | No |
| **Informal Hiring** *(Razorpay #76)* | **No** | **No** | **No** |
| **FreelanceFlow** *(Prototype)* | **Yes** (Razorpay + `ClientWallet`) | **Yes** (`due_date + grace_days` → `OVERDUE` → **Claim Escrow Refund**) | **Yes** (LangGraph + Qdrant + Azure PDF) |

### Verified References & Proof
- **Problem Origin:** Razorpay, *Fix My Itch* ([razorpay.com/m/fix-my-itch](https://razorpay.com/m/fix-my-itch/)) — *B2B Services* problem statement (`Severity 8`, `TAM 7`, `Whitespace 7.5`, `Frequency 7`, `Itch 76`), archived in [`docs/assets/razorpay-problem-statement.jpg`](docs/assets/razorpay-problem-statement.jpg).
- **India (Govt. Policy Report):** NITI Aayog, *India's Booming Gig and Platform Economy* (2022) — **7.7M** gig workers in 2020–21, projected to reach **23.5M** by 2029–30.
- **Global Scale:** World Bank, *Working Without Borders: The Promise and Peril of Online Gig Work* (2023) — **154M–435M** online gig workers globally (**4.4%–12.5%** of the global labor force).
- **Disputes & Non-Payment:** International Labour Organization (ILO), *World Employment and Social Outlook 2021* — documents weak platform dispute/grievance channels and notes **~84%** of surveyed microtask platform workers had work rejected at least once, resulting in non-payment.

### Why FreelanceFlow Stands Out (vs. Upwork / Fiverr / Freelancer)
1. **AI-Grounded Milestone Proof (Not Raw Uploads):** Uses LangGraph + Groq/Gemini + Qdrant to read contract scope & completed milestones `1..(M-1)`, generate an editable milestone form, compile a PDF, and email the client before escrow release.
2. **Per-Contract Vector Memory Cleanup:** Isolated Qdrant collection (`contract_{id}_fl_{fid}`) lowers token cost and prevents cross-client leakage — auto-deleted when the contract ends while PostgreSQL & Azure keep permanent history.
3. **Direct Overdue Refund + India-First Razorpay Stack:** Targets informal INR/B2B hiring with Razorpay/RazorpayX, dual wallets (`ClientWallet` + freelancer `Wallet`), and 1-click **Claim Escrow Refund** on `OVERDUE` milestones (no long arbitration queue).

### Where Reports & PDFs Are Generated

| Document | Trigger & Code Path | Renderer & Storage |
| :--- | :--- | :--- |
| **Milestone AI Worklog PDF** | Freelancer clicks Approve & Submit (`POST /api/worklogs/ai/approve/` → Celery `compile_ai_draft_pdf_task` → `apps/worklogs/services/ai_service.py`) | WeasyPrint / FPDF2 fallback → Azure Blob (`reports/{contract_id}/...pdf`, 7-day SAS URL) |
| **Client Progress Email** | Chained after PDF upload (`notify_client_new_report` → `templates/emails/client_weekly_report.html`) | SMTP HTML email containing PDF download button + dashboard link |
| **Payment / Deposit / Withdrawal Receipt PDF** | `GET /api/payments/transactions/{id}/receipt/?type=...` → Celery `generate_receipt_pdf_task` → `apps/payments/services/services.py` | `xhtml2pdf` → Azure Blob (`receipts/{user_id}/receipt_*.pdf`) + WS `receipt_pdf_ready` |
| **Final Delivery Proof PDF** | On payout completion (`generate_delivery_proof` → Celery `generate_proof_pdf_task` → `apps/worklogs/services/pdf_service.py`) | PDF → Azure Blob (`proofs/{contract_id}/delivery_proof.pdf`) + unique `report_id` |

### Key Screens & Demo Flow (for PPT / Screenshots)

| Slide / Flow | Role | Screen (`frontend/src/pages/...`) | What to Highlight |
| :--- | :--- | :--- | :--- |
| **1. Auth & OAuth** | Both | `auth/AuthPage.jsx`, `GoogleCallbackPage.jsx` | Email/password, OTP reset, Google SSO |
| **2. Project & Search** | Client / Freelancer | `client/ClientProjectsPage.jsx`, `freelancer/FreelancerBrowsePage.jsx` | Post project with skills; ES8 search |
| **3. Bidding & Proposals** | Freelancer / Client | `freelancer/FreelancerBidsPage.jsx`, `client/ClientProjectDetailPage.jsx` | Bid submission, compare & award contract |
| **4. Milestones & Escrow** | Client | `client/ClientContractDetailPage.jsx`, `client/ClientWalletPage.jsx` | Fund escrow, **`OVERDUE`** badge, **Claim Escrow Refund** modal |
| **5. 1-Click AI Worklog** | Freelancer | `freelancer/FreelancerWorkPage.jsx` | Generate editable draft from Qdrant memory, submit PDF |
| **6. Deliverable Review** | Client | `client/ClientDeliverableReviewPage.jsx` | Inspect PDF, approve/release or request revision |
| **7. Earnings & Chat** | Both | `freelancer/FreelancerEarningsPage.jsx`, `client/ClientMessagesPage.jsx`, `freelancer/FreelancerMessagesPage.jsx` | Wallet, RazorpayX withdrawal, live WS chat + read receipts |
| **8. Mutual Reviews** | Client / Freelancer | `client/ClientReviewPage.jsx`, `freelancer/FreelancerContractDetailPage.jsx` | Post-contract two-way ratings |

---

## System Architecture

FreelanceFlow is a **Django 4.2 modular monolith** (8 domain apps, 53 models) with **Gunicorn** (REST API), **Daphne** (WebSockets), **Celery + Redis** (background tasks), **PostgreSQL**, **Elasticsearch 8.14**, **Qdrant Cloud**, and **Azure Blob Storage**.

![Modular Monolith System Architecture](docs/assets/hld-monolith-architecture.png)

For the **worker/queue diagram**, **scaling roadmap**, and full backend breakdown, see **[docs/HLD.md](docs/HLD.md)**.

---

## Tech Stack (Matches Live Code)

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | React 18, Vite 6, Tailwind CSS, React Router v6, Axios (JWT rotation/refresh), WebSockets |
| **Backend** | Django 4.2, Django REST Framework, SimpleJWT, Google OAuth, OTP password reset |
| **Servers** | Caddy (TLS / reverse proxy), Gunicorn (`:8000` REST), Daphne (`:8001` WebSockets) |
| **Database & Search** | PostgreSQL (Supabase in prod / SQLite in tests), Elasticsearch 8.14 |
| **Async & Realtime** | Celery + Celery Beat + Flower (`:5555`) on Redis (3 queues: `freelanceflow`, `freelanceflow_high_priority`, `freelanceflow_low_priority`); Redis Channel Layer in prod (`InMemoryChannelLayer` locally) |
| **AI & Vector Memory** | 2-node LangGraph (`context_assembler` → `report_generator`), Groq (`openai/gpt-oss-120b`), Gemini fallback (`gemini-2.0-flash`), Gemini embeddings (`gemini-embedding-001`, 3072-dim), Qdrant Cloud (deleted on contract end) |
| **Payments & Files** | Razorpay / RazorpayX (INR operational currency, HMAC verification, 10% platform fee, `ClientWallet` + freelancer `Wallet`), Azure Blob Storage (7-day SAS URLs), WeasyPrint / FPDF2 / xhtml2pdf |

---

## Quick Start

### Using `Makefile`
```bash
make backend       # Start Django backend
make frontend-dev  # Start React Vite dev server
make worker        # Start Celery worker
make test          # Run backend tests
make help          # List all commands
```

### Manual Setup
```bash
# 1. Backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements/development.txt
python manage.py migrate
python manage.py runserver

# 2. Celery Worker (separate terminal)
celery -A config worker -l info -Q freelanceflow,freelanceflow_high_priority,freelanceflow_low_priority

# 3. Frontend (separate terminal)
cd frontend && npm install && npm run dev
```

*(Copy your required keys — `DATABASE_URL`, `REDIS_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `QDRANT_URL`, `QDRANT_API_KEY`, `AZURE_STORAGE_CONNECTION_STRING`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` — into `.env`. Never commit `.env`.)*

---

## Performance Benchmarks

```bash
./benchmarks/run_benchmarks.sh
# or: make benchmark-headless
# or interactive Locust UI: make benchmark-web
```

---

## Documentation Index

| File | What's Inside |
| :--- | :--- |
| **[docs/HLD.md](docs/HLD.md)** | Backend-aligned High-Level Design with visual architecture, worker, and scaling diagrams |
| **[docs/API.md](docs/API.md)** | REST & WebSocket endpoint reference |
| **[docs/DECISIONS.md](docs/DECISIONS.md)** | Architectural Decision Records (ADRs) |
| **[docs/superpowers/plans/2026-12-20-overdue-milestone-ghosting-refund.md](docs/superpowers/plans/2026-12-20-overdue-milestone-ghosting-refund.md)** | `[PLANNED]` Overdue Milestone "Report Ghosting & Refund" TDD plan |
| **[docs/interview.md](docs/interview.md)** | Backend review & interview prep notes |
