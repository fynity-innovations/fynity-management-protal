# Fynity Management Portal — Structure Plan (Flask)

Companion to the PRD v1.0 (21-11-2026). This lists the **changes to the PRD's structure** needed for a Flask build,
the target folder layout, numbering formats and the build order. Full table definitions are in
[`../db/schema.sql`](../db/schema.sql); a table index is in [`02-database-schema.md`](02-database-schema.md).

---

## 1. Changes to the PRD structure

| # | PRD says | Change | Why |
|---|----------|--------|-----|
| 1 | Node/Express + React + Prisma | **Flask 3 + SQLAlchemy 2 + Alembic (Flask-Migrate) + PostgreSQL 16**. UI rendered server-side with Jinja + HTMX + Alpine.js + Tailwind. | One codebase, one deploy, built-in CSRF/session security. A React SPA isn't needed for an internal tool used by 3 admins plus staff. |
| 2 | Separate tables per module: `projects/project_phases/project_members`, `workshops/workshop_phases/...`, `programs/program_phases/...` | **One `engagements` table** with `type = project / workshop / program / event`, plus shared `payment_phases`, `engagement_members`, `engagement_updates`. Workshop-only data goes in `workshop_details` + `workshop_sections`. | Phases, receipts, invoices, expenses, team and documents work the same way for all four types. One code path means partial payments, ledger posting and dedupe only have to be right once. The UI still keeps 4 separate menus, URLs and dashboards. |
| 3 | Phase has a single "actual amount received" field | **`receipts` + `receipt_allocations`**: one phase can get many partial receipts, and one receipt can cover a phase and an invoice together. Phase received = sum of allocations. | Partial payments are mandatory in the PRD. ₹30,000 expected with ₹20,000 then ₹10,000 received needs 2 rows, not an overwrite. |
| 4 | "Prevent duplicate transaction" | Every auto-posted ledger row has `(source_type, source_id)` **UNIQUE**, and every money action has an `idempotency_key` UNIQUE. Corrections use **reversal rows**, never UPDATE or DELETE of amounts. | Clicking "Mark as Received" twice, or two admins at once, cannot double-post. |
| 5 | `expenses` and `expense_claims` as separate tables | **One `expenses` table** with `paid_source = company_account / founder_personal / employee_personal` and a `claim_status` workflow. Payouts are batched in `reimbursements` + `reimbursement_items`. | One expense can't be counted twice. A check constraint blocks a reimbursement on company-paid expenses (PRD §9.3). |
| 6 | Vendor details typed into each bill | **`vendors` master table**, and bills link to it. | Same dedupe logic as clients. |
| 7 | `roles / permissions` tables | **`users.role` = `admin` or `employee` only**, enforced in code with `@admin_required` and `@self_or_admin`. No super-admin and no permission-matrix table. | The PRD requires 3 equal admins and one employee type. A permission engine is complexity that isn't needed. It can be added later. |
| 8 | Employee bank and identity "separate sensitive data" | `employee_identity` and `employee_bank_accounts` hold **Fernet-encrypted** columns plus a `*_last4` column for masked display. Only a dedicated service decrypts, and every decrypt is logged. | PRD §24.2 |
| 9 | Registration creates the employee directly | **`registration_invites` → `employee_applications` (staging) → on approval create `users` + `employees`**. Approval is a single conditional `UPDATE ... WHERE status='pending_approval'`. | If 2 admins approve at once, only one wins. Rejected applicants never pollute the employee table. |
| 10 | Payslip fields as flat columns | `salary_structures` + `salary_structure_lines` (with history by `effective_from`). Each payslip stores an **`employee_snapshot` JSONB plus its own `payslip_lines`**. A DB trigger blocks edits after publishing. | A salary revision can never alter an issued payslip (PRD §8.4). |
| 11 | `documents` table | `files` (one row per stored object) + `file_links` (polymorphic attach to any record with a category). | One upload can be attached anywhere (agreement, proof, certificate, ID doc). |
| 12 | `activity_logs` | Same, but **append-only**: the trigger rejects UPDATE/DELETE, and the app DB role has no UPDATE/DELETE grant on it. | PRD §19: protected from editing. |
| 13 | Invoice number assigned on create | Number assigned **on Issue**, from `document_sequences` with an atomic upsert. Drafts have no number. | No gaps or burnt numbers from deleted drafts. GST rules need unique, consecutive-per-series numbers of ≤16 chars, and `FYNPR25112801` is 13. |
| 14 | Invoice GST fields | Invoice stores a **snapshot** of bill-to details (name, address, GSTIN, state code), plus CGST/SGST/IGST split per line. | Editing the client later must not change an issued invoice. |
| 15 | Deploy frontend on Vercel | **Render / Railway**: `web` (gunicorn), `worker` (RQ), managed Postgres, Redis, Cloudflare R2/S3 for files. | Flask plus background jobs (emails, PDFs, reminders) don't fit Vercel's serverless model. |
| 16 | Ledger built in phase 3 | **Ledger core (bank accounts, transactions, numbering, audit) moves to phase 1.** | Project and workshop receipts in phase 2 already need to post to the ledger. |
| 17 | Trainer payments (unspecified) | `expenses` with category `trainer_payment` + `payee_employee_id` + `engagement_id`. | They appear in engagement profitability automatically. |
| 18 | — (missing) | Added `reminder_log` with a UNIQUE key per reminder per day. | The daily reminder job can rerun without spamming. |

---

## 2. Document numbering (confirmed 21-11-2026)

Format: **`FYN` + type code + fixed company code `251128` + running serial**. The serial **never resets**, so every number is unique forever.
`251128` is a constant, not the invoice date: `FYNCL25112801` is dated 10-09-2026.

| Document | Series | Prefix | Next after import | Notes |
|---|---|---|---|---|
| Invoice – Program | `INV_PROGRAM` | `FYNCL251128` | `FYNCL25112802` | confirmed (CL = Program) |
| Invoice – Event | `INV_EVENT` | `FYNET251128` | `FYNET25112801` | confirmed |
| Invoice – Workshop | `INV_WORKSHOP` | `FYNWS251128` | `FYNWS251128003` | existing invoice uses a **3-digit** serial (`…002`) |
| Invoice – Project | `INV_PROJECT` | `FYNPR251128` | `FYNPR25112801` | confirmed |
| Invoice – Other | `INV_OTHER` | `FYNOT251128` | `FYNOT25112801` | proposed |
| Bill (internal ref) | `BILL` | `FYNBL251128` | `FYNBL251128001` | proposed; vendor's own bill no. stored separately |
| Payslip | `PAYSLIP` | `FYNPS251128` | `FYNPS251128001` | proposed |
| Receipt / Expense / Ledger | `RECEIPT` / `EXPENSE` / `TXN` | `FYNRC251128` / `FYNEX251128` / `FYNTX251128` | | proposed |
| Employee ID | `EMPLOYEE` | `FYN1128` | `FYN112828` | existing ID `FYN112827` |

`seq_width` is the minimum number of digits, so a serial grows past 99 automatically (`FYNCL251128100`).
Prefix and width are editable in Settings → Number series.

**Importing old invoices:** insert them with `invoices.source = 'imported'` and their original number. Then run the
"continue numbering" SQL at the end of `db/schema.sql`, which sets each counter to the highest imported serial.
New invoices continue from there and can never clash. Allocation is one atomic statement, so concurrent admins are safe:
```sql
INSERT INTO document_sequences (series_code, period_key, last_value) VALUES ('INV_WORKSHOP', '', 1)
ON CONFLICT (series_code, period_key) DO UPDATE SET last_value = document_sequences.last_value + 1
RETURNING last_value;   -- tested: after an imported …002 this returns 3 → FYNWS251128003
```

## 2a. PDF templates (built from your samples)

| File | Matches | Used for |
|---|---|---|
| `app/templates/pdf/invoice.html`, `layout='workshop'` | your workshop invoice (sections table + per-student fee) | `FYNWS…` |
| `app/templates/pdf/invoice.html`, `layout='instalment'` | your program invoice (total cost → instalment % → payable) | `FYNCL…`, `FYNPR…`, `FYNET…` |
| `app/templates/pdf/invoice.html`, `layout='itemized'` | same style, generic line items | `FYNOT…` / anything else |
| `app/templates/pdf/payslip.html` | your payslip (navy bands, gold rule) | payslips |
| `app/templates/pdf/bill.html` | **new**, same orange style as the invoice | bill voucher |

Preview: `python scripts/render_pdf_samples.py build/pdf-samples` (needs WeasyPrint, best run in Docker or Linux).
Fixes compared with the Word originals: "Project Details" now says Program/Project/Event correctly, the stray `“` is removed,
all dates are DD-MM-YYYY, tax rows appear only when tax is non-zero, and DRAFT/CANCELLED watermarks are added.
The payslip shows the bank account **masked** (`XXXXXX7180`) per PRD §24.2. Switch to the full number if you prefer.

## 3. Flask project layout

```
fynity-portal/
├── wsgi.py
├── pyproject.toml            # deps pinned
├── .env.example
├── Dockerfile / docker-compose.yml   # web, worker, postgres, redis (WeasyPrint needs Linux libs)
├── migrations/               # Alembic (Flask-Migrate)
├── db/schema.sql             # reference DDL (source of truth = models + migrations)
├── scripts/seed.py           # 3 admins, master data, number series, bank accounts
├── tests/                    # pytest: unit (services) + integration (routes, permissions)
└── app/
    ├── __init__.py           # create_app()
    ├── config.py             # Dev / Test / Prod
    ├── extensions.py         # db, migrate, login_manager, csrf, limiter, mail, rq
    ├── security/
    │   ├── decorators.py     # admin_required, self_or_admin, fresh_login_required
    │   ├── crypto.py         # MultiFernet encrypt/decrypt + mask helpers
    │   └── passwords.py      # argon2
    ├── models/               # SQLAlchemy 2.0 typed models, one file per domain
    │   ├── base.py           # UUID pk, AuditMixin, SoftDeleteMixin
    │   ├── auth.py  settings.py  clients.py  engagements.py
    │   ├── finance.py        # bank_accounts, transactions, receipts, expenses, reimbursements
    │   ├── billing.py        # invoices, bills, vendors
    │   ├── people.py         # employees, applications, identity, bank, education…
    │   ├── payroll.py  work.py (tasks/attendance/leave)  training.py
    │   └── system.py         # files, notifications, activity_logs, reminders
    ├── services/             # ALL business rules + money logic; routes stay thin
    │   ├── numbering.py      # next_number(series, date)
    │   ├── audit.py          # log(entity, action, old, new, reason)
    │   ├── ledger.py         # post(), reverse()  — only writer of transactions
    │   ├── receipts.py       # record_receipt() → allocations + ledger, one DB txn
    │   ├── invoices.py       # draft/issue/cancel, totals, GST split
    │   ├── expenses.py  reimbursements.py  payroll.py  onboarding.py
    │   ├── storage.py        # S3/R2 upload + presigned URLs
    │   ├── pdf.py            # Jinja → WeasyPrint
    │   └── reports.py        # dashboard + report queries (read-only)
    ├── blueprints/
    │   ├── auth/             # login, OTP, password setup/reset, 2FA, sessions
    │   ├── dashboard/
    │   ├── engagements/      # shared views; registered 4× → /projects /workshops /programs /events
    │   ├── clients/  employees/  finance/  documents/ (invoices, bills, payslips, files)
    │   ├── tasks/  attendance/  training/  reports/  notifications/  settings/
    │   ├── me/               # employee self-service (profile, payslips, claims, tasks, leave)
    │   └── onboarding/       # public registration via invite link
    ├── jobs/                 # RQ: send_email, render_pdf, daily_reminders, backups check
    ├── templates/
    │   ├── layouts/ components/ <module>/ email/
    │   └── pdf/invoice.html  pdf/payslip.html  pdf/bill.html
    └── static/
```

### Rules the code follows
- **Routes never write money tables directly.** They call a service. Each service function runs in one DB transaction (`with db.session.begin():`), takes `SELECT … FOR UPDATE` on the parent row (phase, invoice, application), and writes its audit row in the same transaction.
- **Money:** `NUMERIC(14,2)` in the DB and `Decimal` in Python. Floats are never used.
- **Time:** `timestamptz` stored in UTC, displayed in IST. Dates shown as DD-MM-YYYY, amounts as ₹ with Indian grouping (`format_inr` Jinja filter).
- **Employee data scoping:** every `/me/*` query filters by `current_user.employee_id`. Engagement access for employees goes through `engagement_members`. Permission tests cover every admin route with an employee session (expect 403).
- **Soft delete** (`deleted_at`) on business records. Financial records are never deleted, only reversed or cancelled.

---

## 4. Libraries

| Need | Choice |
|---|---|
| Web | Flask 3, gunicorn |
| ORM / migrations | SQLAlchemy 2.0, Flask-Migrate (Alembic), psycopg 3 |
| Auth / sessions | Flask-Login + server-side sessions in Redis (gives "active sessions" and "log out everywhere") |
| Passwords / 2FA | argon2-cffi, pyotp |
| Forms / CSRF | Flask-WTF / WTForms |
| Rate limiting | Flask-Limiter |
| UI | Jinja, HTMX, Alpine.js, Tailwind, Chart.js |
| PDF | WeasyPrint (HTML/CSS → PDF; templates are plain Jinja) |
| Background jobs | RQ + rq-scheduler (Redis) |
| Email | Transactional provider (SES / Brevo / Postmark) via SMTP |
| Files | boto3 → Cloudflare R2 or AWS S3 (private bucket, presigned URLs that expire in 5 min) |
| Encryption | cryptography (MultiFernet, for key rotation) |
| Exports | openpyxl (Excel), csv, WeasyPrint (PDF) |
| Tests | pytest, factory-boy, pytest-postgresql |

---

## 5. Build order (revised)

| Phase | Scope |
|---|---|
| **1 – Foundation** | App skeleton, auth (3 admins, sessions, OTP, reset), audit log, files/storage, number series, company settings, master data, **bank accounts + ledger service** |
| **2 – Clients & engagements** | Clients/contacts/vendors, engagements (all 4 types), workshop sections, payment phases, **receipts → ledger**, team members, progress updates |
| **3 – People** | Invites → applications → approval, employee profile and sensitive data, employment history |
| **4 – Billing & expenses** | Invoices (+PDF), bills (+PDF), expenses/claims, reimbursements |
| **5 – Payroll** | Salary structures, payroll runs, payslips (+PDF, publish) |
| **6 – Dashboards & reports** | Company dashboard, per-module dashboards, founder expenses, bank summary, exports |
| **7 – Employee ops** | Tasks, attendance, leave, training, notifications, announcements, calendar, reminders |
| **8 – Launch** | Security review, backup/restore test, UAT, deploy |

---

## 6. Still open (blocking specific features)

Resolved: templates received, running serial, CL = Program, old invoices will be imported, admins are **Roshan, Eswar and Abdul**.

1. **Logo file:** send the Fynity logo as PNG or SVG (PDFs use a text wordmark until then).
2. **Legacy invoices:** send the list (number, date, client, amount, paid so far), plus the latest employee ID if it's past `FYN112827`.
3. **Workshop serial width:** keep 3 digits for workshops and 2 for others (as in your samples), or make them all the same?
4. **Phone number:** the program invoice shows `+91 9432 07300` and the workshop invoice `+91 94932 07300`. I used the second.
5. **GST:** registered or not, SAC codes, and the default tax treatment for colleges/government, all to confirm with your accountant.
