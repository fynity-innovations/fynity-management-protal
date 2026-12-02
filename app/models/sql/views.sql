-- Executed by the initial Alembic migration. Keep in sync with app/models.

CREATE VIEW v_payment_phase_status AS
SELECT p.*,
       COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0)                     AS amount_received,
       p.expected_amount - COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0) AS balance,
       CASE
         WHEN p.is_cancelled THEN 'cancelled'
         WHEN COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0) >= p.expected_amount THEN 'received'
         WHEN COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0) > 0 THEN 'partial'
         WHEN p.expected_date < current_date THEN 'overdue'
         ELSE 'pending'
       END AS payment_status
FROM payment_phases p
LEFT JOIN receipt_allocations ra ON ra.payment_phase_id = p.id
LEFT JOIN receipts r ON r.id = ra.receipt_id
GROUP BY p.id;

-- Invoice balance + derived overdue
CREATE VIEW v_invoice_balance AS
SELECT i.id, i.invoice_no, i.engagement_id, i.client_id, i.invoice_date, i.due_date, i.status, i.total_amount,
       COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0)                  AS amount_received,
       i.total_amount - COALESCE(SUM(ra.amount) FILTER (WHERE r.status = 'active'), 0) AS balance_due,
       (i.status IN ('issued','partially_paid') AND i.due_date < current_date)          AS is_overdue
FROM invoices i
LEFT JOIN receipt_allocations ra ON ra.invoice_id = i.id
LEFT JOIN receipts r ON r.id = ra.receipt_id
GROUP BY i.id;

-- Engagement money summary: contract vs invoiced vs cash vs expenses (kept separate per PRD §25)
CREATE VIEW v_engagement_financials AS
SELECT e.id AS engagement_id, e.type, e.code, e.title, e.contract_value,
       COALESCE(inv.invoiced, 0)                         AS invoiced,
       COALESCE(rc.received, 0)                          AS cash_received,
       e.contract_value - COALESCE(rc.received, 0)       AS pending,
       COALESCE(ex.expenses, 0)                          AS expenses,
       COALESCE(rc.received, 0) - COALESCE(ex.expenses, 0) AS cash_contribution
FROM engagements e
LEFT JOIN (SELECT engagement_id, SUM(total_amount) invoiced FROM invoices
           WHERE status NOT IN ('draft','cancelled') GROUP BY engagement_id) inv ON inv.engagement_id = e.id
LEFT JOIN (SELECT engagement_id, SUM(amount) received FROM receipts
           WHERE status = 'active' GROUP BY engagement_id) rc ON rc.engagement_id = e.id
LEFT JOIN (SELECT engagement_id, SUM(amount) expenses FROM expenses
           WHERE status = 'active' GROUP BY engagement_id) ex ON ex.engagement_id = e.id
WHERE e.deleted_at IS NULL;

-- Bank balance = opening + credits − debits
CREATE VIEW v_bank_balances AS
SELECT b.id, b.name, b.opening_balance,
       COALESCE(SUM(t.amount) FILTER (WHERE t.direction = 'credit'), 0) AS credits,
       COALESCE(SUM(t.amount) FILTER (WHERE t.direction = 'debit'), 0)  AS debits,
       b.opening_balance
         + COALESCE(SUM(t.amount) FILTER (WHERE t.direction = 'credit'), 0)
         - COALESCE(SUM(t.amount) FILTER (WHERE t.direction = 'debit'), 0) AS balance,
       (SELECT max(statement_date) FROM bank_reconciliations br WHERE br.bank_account_id = b.id) AS last_reconciled
FROM bank_accounts b
LEFT JOIN transactions t ON t.bank_account_id = b.id
GROUP BY b.id;
-- (reversals are opposite-direction rows, so plain sums are correct)

-- Founder / employee out-of-pocket summary
CREATE VIEW v_personal_expense_summary AS
SELECT paid_by_user_id AS user_id,
       SUM(amount)                                                               AS total_paid_personally,
       SUM(amount) FILTER (WHERE claim_status = 'unclaimed')                     AS unclaimed,
       SUM(amount) FILTER (WHERE claim_status IN ('submitted','under_review'))   AS claimed_in_review,
       SUM(amount) FILTER (WHERE claim_status IN ('approved','reimbursement_pending')) AS pending_reimbursement,
       SUM(amount) FILTER (WHERE claim_status = 'reimbursed')                    AS reimbursed,
       SUM(amount) FILTER (WHERE claim_status = 'rejected')                      AS rejected
FROM expenses
WHERE paid_source <> 'company_account' AND status = 'active'
GROUP BY paid_by_user_id;
