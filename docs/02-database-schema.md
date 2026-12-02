# Database Schema — Table Index

PostgreSQL 16. Full DDL: [`../db/schema.sql`](../db/schema.sql) (verified to load cleanly: 67 tables + 5 views).

## Relationship overview

```mermaid
erDiagram
    clients ||--o{ client_contacts : has
    clients ||--o{ engagements : "commissions"
    engagements ||--o| workshop_details : "if workshop"
    engagements ||--o{ workshop_sections : "if workshop"
    engagements ||--o{ payment_phases : expects
    engagements ||--o{ engagement_members : staffed_by
    engagements ||--o{ invoices : billed_by
    engagements ||--o{ expenses : costs
    receipts ||--o{ receipt_allocations : split_into
    receipt_allocations }o--o| payment_phases : settles
    receipt_allocations }o--o| invoices : settles
    receipts ||--|| transactions : "posts (credit)"
    expenses ||--o| transactions : "posts (debit, if company-paid)"
    reimbursements ||--o{ reimbursement_items : pays
    reimbursement_items ||--|| expenses : settles
    reimbursements ||--|| transactions : "posts (debit)"
    payslips ||--o| transactions : "posts (debit)"
    bank_accounts ||--o{ transactions : holds
    employees ||--o| users : "logs in as"
    employees ||--o{ payslips : receives
    employees ||--o{ salary_structures : "paid per"
```

## Tables by domain

| Domain | Tables | Notes |
|---|---|---|
| **Auth** | `users`, `user_sessions`, `login_history`, `auth_tokens` | `role` is `admin` or `employee` only. Tokens and OTPs are stored hashed. |
| **Files** | `files`, `file_links` | Private bucket keys only. Attach to any record via `(entity_type, entity_id, category)`. |
| **Settings** | `company_settings`, `number_series`, `document_sequences`, `master_options`, `finance_categories`, `tax_rates`, `skills` | All numbering formats are editable in `number_series`. |
| **Bank** | `bank_accounts`, `bank_reconciliations` | Balance comes from `v_bank_balances` and is never stored. |
| **Clients** | `clients`, `client_contacts`, `client_interactions`, `vendors` | Unique GSTIN plus a fuzzy-name index for "similar client exists" warnings. |
| **Engagements** | `engagements`, `workshop_details`, `workshop_sections`, `workshop_section_skills`, `engagement_members`, `engagement_updates`, `payment_phases` | One table covers project/workshop/program/event (`type`). |
| **Ledger** | `transactions` | Only `services/ledger.py` writes here. `(source_type, source_id)` is unique. Amount changes are blocked by trigger, so corrections are reversals. |
| **Receivables** | `invoices`, `invoice_items`, `receipts`, `receipt_allocations` | Invoice number assigned on issue. Bill-to details are snapshotted. Partial payments come from multiple receipts. |
| **Payables** | `bills`, `expenses`, `reimbursements`, `reimbursement_items` | `expenses.paid_source` separates company-paid from founder/employee-paid. A CHECK blocks a claim on company-paid expenses. |
| **People** | `employees`, `employee_identity`🔒, `employee_bank_accounts`🔒, `employee_emergency_contacts`, `employee_education`, `employee_experience`, `employee_skills`, `employment_history` | 🔒 = encrypted columns plus a masked last-4. |
| **Onboarding** | `registration_invites`, `employee_applications` | Approval is a conditional update, so double approval is impossible. |
| **Payroll** | `salary_components`, `salary_structures`, `salary_structure_lines`, `payroll_runs`, `payslips`, `payslip_lines` | A payslip is a frozen snapshot. A trigger blocks edits after publishing (void and reissue instead). |
| **Work** | `tasks`, `task_assignees`, `task_comments`, `attendance`, `leave_types`, `leave_balances`, `leave_requests` | |
| **Training** | `courses`, `training_batches`, `training_enrollments` | |
| **Comms** | `notifications`, `notification_preferences`, `announcements`, `calendar_events`, `reminder_log` | |
| **Audit** | `activity_logs` | Append-only (a trigger rejects UPDATE/DELETE). |

## Views (computed, never stored)

| View | Gives |
|---|---|
| `v_payment_phase_status` | received / balance / `pending · partial · received · overdue · cancelled` per phase |
| `v_invoice_balance` | received, balance due, `is_overdue` |
| `v_engagement_financials` | contract value · invoiced · cash received · pending · expenses · contribution (kept separate per PRD §25) |
| `v_bank_balances` | opening + credits − debits, last reconciliation |
| `v_personal_expense_summary` | founder/employee unclaimed · in review · pending reimbursement · reimbursed |

## Money flows (what each action writes, all in one DB transaction)

| Action | Writes |
|---|---|
| Mark phase received (₹20,000 of ₹30,000) | `receipts` (idempotency key) → `receipt_allocations` (phase, optionally invoice) → `transactions` credit → `activity_logs`. The phase view shows *partial* with ₹10,000 balance. |
| Issue invoice | lock series → `invoice_no` → status `issued` → PDF job → audit |
| Cancel invoice | status `cancelled` + reason (receipts must be reversed first) → audit |
| Company pays an expense | `expenses` (company_account) → `transactions` debit |
| Founder pays personally | `expenses` (founder_personal, `unclaimed`). No ledger row. |
| Claim approved + paid | `claim_status` approved → `reimbursements` + items → `transactions` debit → status `reimbursed` |
| Pay a bill | `expenses` linked to `bill_id` (company → ledger debit; founder → claim) → bill status recalculated |
| Publish payslip | `payslip_no` assigned → locked. Mark paid → `transactions` debit (salary). |
| Correct any posted money | `transactions` reversal row (`reversal_of_id`) + mark source `reversed` |
