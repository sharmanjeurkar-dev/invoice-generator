# Ledger AI — Zero-DB Legal Billing & Financial Agent

> **Privacy-first AI billing, invoicing, and financial analytics for law firms.**  
> All client directories, earnings, expenses, and generated invoice PDFs live exclusively inside each firm's own **Google Sheets & Google Drive** — never stored in a shared database.

[![Live App](https://img.shields.io/badge/Live_App-ledgerai--smoky.vercel.app-1f3864?style=flat-square&logo=vercel)](https://ledgerai-smoky.vercel.app)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI_%2B_AWS_Lambda-009688?style=flat-square&logo=fastapi)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Frontend-Next.js_16_%2B_TypeScript-000000?style=flat-square&logo=nextdotjs)](https://nextjs.org/)
[![Supabase](https://img.shields.io/badge/Auth_%26_Metadata-Supabase-3ECF8E?style=flat-square&logo=supabase)](https://supabase.com/)
[![Google Workspace](https://img.shields.io/badge/Financial_Ledger-Google_Sheets_%26_Drive-4285F4?style=flat-square&logo=google)](https://developers.google.com/sheets/api)

---

## Why Zero-DB Architecture?

Law firms cannot expose confidential client identities, legal fee structures, or revenue ledgers to third-party SaaS databases — not even to the platform developer.

**Ledger AI** solves this by splitting identity from financial data:

```mermaid
flowchart LR
    U["Lawyer (Browser)"] -->|Auth, MFA, Firm Profile| SB["Supabase (Auth & Metadata Only)"]
    U -->|Short-Lived Google OAuth Token| API["FastAPI on AWS Lambda"]
    API -->|LLM Extraction & Analytics| NIM["NVIDIA NIM (Nemotron 3.5 Lightning)"]
    API -->|Read/Write Clients & Transactions| GS["Firm's Own Google Sheet"]
    API -->|Upload Nested Invoice PDFs| GD["Firm's Own Google Drive"]
    API -->|Per-User Gmail SMTP| MAIL["Client / Team Member Inbox"]
```

| Stored in Supabase (Shared) | Stored ONLY in Firm's Google Workspace |
| :--- | :--- |
| User login, TOTP 2FA, and approval status | `Clients` directory (names, addresses, emails) |
| Firm name, invoice header, bank details, logo | `Transactions` ledger (`EARNING` / `EXPENSE` rows) |
| Google Sheet & Drive Folder IDs (links only) | Generated Invoice PDFs (`Firm / Lawyer / Client / PDF`) |
| Per-user outbound Gmail + App Password | Short-lived Google OAuth tokens (browser memory only) |

---

## Key Features

- **Conversational Invoice Drafting:** Natural-language invoice generation (e.g., *"Draft an invoice for Viktor Krum Logistics for ₹25,000 for Contract Review with 18% GST"*), automatic GST/subtotal calculations, partial-name client disambiguation, and editable client-save confirmation cards.
- **Professional PDF Generation & Nested Drive Archiving:** Renders A4 invoices via headless Chromium (Playwright) and automatically files them in Google Drive under:
  ```text
  <Firm Name> - Invoices / <Lawyer Name> / <Client Name> / <Firm>_<Client>_INV-XXX.pdf
  ```
- **Expense Logging & Visual Financial Analytics:** Log office expenses via chat and generate interactive Recharts dashboards (monthly revenue vs. expenses, breakdowns, and summaries) computed directly from the firm's Google Sheet.
- **Per-User Dynamic Gmail SMTP:** Each lawyer configures their own Gmail address and 16-character Google App Password in `/settings`, so invoices and team onboarding receipts send directly from the individual lawyer's account.
- **Admin 2FA Team Governance & Onboarding Receipts:** The first user to register a firm becomes its `admin`; subsequent lawyers joining the same firm land on `/pending` until approved by an admin via TOTP Authenticator 2FA, triggering a verifiable `ONB-XXXXXXXX` approval receipt email.
- **Google Drive Privacy Audit:** Automatically checks Google Drive permissions on linked Sheets and folders and warns the firm if any file is publicly shared instead of **Restricted**.
- **IST (`UTC+05:30`) Timestamps:** All spreadsheet rows, invoice dates, and approval receipts are stamped in Indian Standard Time.
- **Pluggable Storage Provider Interface:** Built around an abstract `CloudLedgerProvider` interface (`src/storage/providers/base.py`) so Microsoft Excel / OneDrive can be added without changing API or UI code.

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Frontend** | Next.js 16 (App Router, Turbopack), React, TypeScript, Tailwind CSS, Recharts |
| **Backend** | Python 3.11, FastAPI, Mangum (AWS Lambda adapter), AsyncPG, HTTPX |
| **AI / LLM** | NVIDIA NIM (`nvidia/nemotron-3.5-lightning-30b-a3b`) via OpenAI-compatible SDK |
| **PDF Engine** | Playwright (Headless Chromium) + Jinja2 HTML/CSS templates |
| **Cloud Ledger** | Google Sheets API v4 + Google Drive API v3 (browser-held OAuth 2.0 tokens) |
| **Auth & Metadata** | Supabase Auth (Email + TOTP MFA), PostgreSQL (`firms`, `firm_settings`, `profiles`), Storage (`Logos`) |
| **Email** | Python `smtplib` (`SMTP_SSL`) + MCP email tool (per-user Gmail App Passwords) |
| **Hosting & CI/CD** | Vercel (Frontend), AWS Lambda Function URL + ECR (Backend), GitHub Actions |

---

## Project Structure

```text
invoice-agent/
├── .github/workflows/
│   ├── main.yml                       # Docker build -> AWS ECR -> AWS Lambda deploy
│   └── supabase-keepalive.yml         # 4-day cron to prevent Supabase free-tier pause
├── config/
│   └── system_prompt.txt              # LLM system instructions for billing & analytics
├── src/
│   ├── api/
│   │   └── api.py                     # FastAPI routes (chat, settings, team, storage init, email config)
│   ├── document/
│   │   ├── Pdf_generator.py           # Playwright HTML-to-PDF renderer (IST dates)
│   │   └── invoice_storage.py         # 3-level nested Google Drive PDF uploader
│   ├── intelligence/
│   │   ├── llm/llma_service.py        # NVIDIA NIM inference & JSON extraction
│   │   └── tools/
│   │       ├── email_mcp_service.py   # Per-user invoice PDF email dispatcher
│   │       └── onboarding_receipt_email.py # 2FA team approval receipt emailer
│   ├── storage/
│   │   ├── init_db.py                 # Supabase metadata schema & triggers
│   │   └── providers/
│   │       ├── base.py                # Abstract CloudLedgerProvider interface
│   │       ├── models.py              # Pydantic models, IST timestamps, formula sanitization
│   │       ├── google_provider.py     # Google Sheets v4 & Drive v3 implementation
│   │       ├── analytics.py           # Provider-neutral financial aggregation
│   │       └── factory.py             # Storage provider factory
│   └── ui/                            # Next.js 16 frontend
│       ├── app/
│       │   ├── agent/page.tsx         # Conversational billing & analytics workspace
│       │   ├── settings/page.tsx      # Firm details, Google Workspace sync, per-user SMTP
│       │   ├── team/page.tsx          # Admin 2FA team approval dashboard
│       │   ├── login/page.tsx         # Auth & firm signup
│       │   ├── pending/page.tsx       # Pending approval holding screen
│       │   └── lib/cloudStorageAuth.ts # Same-tab Google OAuth 2.0 redirect helper
│       └── store/useFirmStore.tsx     # Global auth, firm, and ledger state
├── templates/
│   └── invoice.html                   # A4 legal invoice HTML/CSS template
├── Dockerfile                         # AWS Lambda Python + Playwright container
└── requirements.txt
```

---

## Local Development

### 1. Backend (FastAPI)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Create a `.env` file in the repository root:

```env
DATABASE_URL=postgresql://postgres:<password>@db.<project-ref>.supabase.co:5432/postgres
NVIDIA_API_KEY=nvapi-...
NVIDIA_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b
```

Run the backend:

```bash
uvicorn src.api.api:app --host 127.0.0.1 --port 8000 --reload
```

### 2. Frontend (Next.js)

```bash
cd src/ui
npm install
```

Create `src/ui/.env.local`:

```env
NEXT_PUBLIC_API_URL=http://127.0.0.1:8000
NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=<supabase-anon-key>
NEXT_PUBLIC_GOOGLE_CLIENT_ID=<google-oauth-web-client-id>
```

Run the frontend:

```bash
npm run dev -- --port 3000
```

---

## Production Deployment

- **Frontend (Vercel):** Automatically deploys from `main` (`src/ui`). Set `NEXT_PUBLIC_API_URL` (Lambda Function URL), `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, and `NEXT_PUBLIC_GOOGLE_CLIENT_ID` as **Config** variables.
- **Backend (AWS Lambda):** Pushing to `main` triggers `.github/workflows/main.yml`, which builds the Playwright Docker image, pushes to AWS ECR, and updates the `ledger-api` Lambda function (2048 MB RAM, 180s timeout, exposed via Lambda Function URL).
- **Google Cloud OAuth:** Enable **Google Sheets API** and **Google Drive API**, add your production origin under **Authorized JavaScript origins**, and add `<origin>/settings` and `<origin>/agent` under **Authorized redirect URIs**.
- **Supabase Keep-Alive:** `.github/workflows/supabase-keepalive.yml` pings Supabase every 4 days to keep the project active.
