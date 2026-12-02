# Fynity Management Portal

Internal ERP for Fynity Innovations LLP: Flask 3 · SQLAlchemy 2 · PostgreSQL 16 · Docker. Styled to match
fynityinnovations.com (dark navy, cyan → purple → magenta gradient, Inter).

- Plan and decisions: [docs/01-structure-plan.md](docs/01-structure-plan.md)
- Tables: [docs/02-database-schema.md](docs/02-database-schema.md)

## What's inside

| Area | Founders (admins — all three equal) | Employees / trainers |
|---|---|---|
| Overview | Dashboard (cash chart, approvals, dues), calendar, notifications | Home, announcements, notifications |
| Operations | Projects, workshops (sections), programs (one or many centres, each with its own budget, received / pending, expenses by type, salaries and trainer cost tracker) & events; agreements register (client agreement on every project / workshop / program / event, agreement with every employee & trainer, signed copies versioned); clients; tasks; announcements | My tasks, my assignments, my agreement |
| Finance | Ledger, invoices (3 PDF layouts, section-wise + overall workshop invoices, import old ones), vendors, expenses (project-related / other business groups) & bills, claims payouts, payroll & payslips, reports (Excel / CSV / print) | My payslips, expense claims |
| People | Employees (add with full details, edit, archive, photo), open sign-up + private registration links → approval (role, start / end dates, auto ID FYN1128xx), working-days approvals & history, leave | My profile & photo, my work & payments, working days (single or many days at once), corrections, leave |
| Communication | Branded HTML emails with the Fynity logo — invoices (offered right after issuing), payslips, welcome & agreement mails, any message — with attachments, optional “Acknowledge receipt” button and a full email history on the client, project, employee, invoice and payslip pages. Feedback forms on trainers / workshops / programs / projects / events / Fynity: editable questions, public link (no login), Google-Forms-style statistics, CSV export, admin-approved summary shared with the trainer | My feedback (approved summaries only) |
| Students & certificates | Registration forms per college / workshop / bootcamp (editable fields, college logo, one public link each); every student gets FYN-<yy>-2801… (restarts at 2801 every year); admin approves → certificate; public **/verify** page (Fynity + AICTE + college logo); revoke / edit certificates; CSV export | — |
| Drive | Folders for any file type (video, images, PDF, Office, ZIP — up to DRIVE_MAX_MB each), shared with a project / workshop team or one person; admins see everything | My drive: upload / rename / delete inside shared folders |
| Tasks & meetings | Tasks for admins and trainers with tracking timeline, due dates, required completion comment + notifications; meetings with link & agenda invite a whole team or picked people (calendar + email .ics invite) | My tasks, My calendar |
| Admin | Users & access, activity log, settings (company, banks, lists, numbering) | — |

## Run locally

Needs Docker Desktop.

```bash
cp .env.example .env          # then fill SECRET_KEY and FERNET_KEYS (commands are in the file)
docker compose up -d --build  # db (localhost:5433), redis, web (http://localhost:5000)
docker compose exec web flask db upgrade
docker compose exec web flask seed
docker compose exec web flask send-setup-link roshan@fynityinnovations.com   # open the printed link
```

## Everyday commands

| Task | Command |
|---|---|
| First sign-in for a founder | `docker compose exec web flask send-setup-link <email>`, then open the printed link |
| See emails in development | `docker compose logs web` (`MAIL_BACKEND=console`) |
| Daily reminders | `docker compose exec web flask send-reminders` |
| Run tests | `docker compose run --rm web pytest -q` |
| New migration after editing models | `docker compose exec web flask db migrate -m "what changed"`, then review the file |
| Apply migrations | `docker compose exec web flask db upgrade` |
| Preview next document number | `docker compose exec web flask next-number INV_WORKSHOP --dry-run` |
| Postgres shell | `docker compose exec db psql -U fynity` |

## Deploying (Render / Railway)

1. **Managed PostgreSQL 16**, with daily backups turned on. Run a test restore before launch.
2. **Redis**, used for rate limiting.
3. **Web service:** build from the `Dockerfile` and run `gunicorn`, which is the image's default command. Set these environment variables:
   - `FLASK_ENV=production`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `FERNET_KEYS` (keep a safe copy), `APP_BASE_URL=https://portal.fynityinnovations.com`
   - `MAIL_BACKEND=smtp` and the `MAIL_*` settings
   - `STORAGE_BACKEND=s3` and the `S3_*` settings (Cloudflare R2 or AWS S3, with a private bucket)
4. **Release command:** `flask db upgrade`. Run `flask seed` once, on the first deploy only.
5. **Cron job** every day at 08:00 IST: `flask send-reminders`.

## Rules that the database enforces

- The audit log is append-only.
- Posted ledger amounts can't change. Corrections are reversal entries.
- Each payment, expense, payslip or payout posts to the ledger once.
- Published payslips are frozen.
- Company-paid expenses can't be claimed for reimbursement.
- Issued invoices must have a number.
- Only one admin's decision counts on an application.
- Working-day history is append-only (every submit, edit, approval and correction is kept).
- Employee IDs are unique and only created on approval (or when an admin adds someone).
