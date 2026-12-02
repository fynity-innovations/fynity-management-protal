-- Executed by the initial Alembic migration. Keep in sync with app/models.

CREATE FUNCTION forbid_modify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

CREATE TRIGGER trg_activity_logs_immutable
    BEFORE UPDATE OR DELETE ON activity_logs
    FOR EACH ROW EXECUTE FUNCTION forbid_modify();

-- Published payslips: only status/payment fields may change afterwards
CREATE FUNCTION payslip_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'draft' AND (
        NEW.gross_earnings   IS DISTINCT FROM OLD.gross_earnings OR
        NEW.total_deductions IS DISTINCT FROM OLD.total_deductions OR
        NEW.net_pay          IS DISTINCT FROM OLD.net_pay OR
        NEW.employee_snapshot IS DISTINCT FROM OLD.employee_snapshot OR
        NEW.payslip_no       IS DISTINCT FROM OLD.payslip_no OR
        NEW.period_start     IS DISTINCT FROM OLD.period_start)
    THEN RAISE EXCEPTION 'Published payslip % is immutable; void and reissue', OLD.payslip_no;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_payslip_guard BEFORE UPDATE ON payslips FOR EACH ROW EXECUTE FUNCTION payslip_guard();
CREATE TRIGGER trg_payslip_no_delete BEFORE DELETE ON payslips FOR EACH ROW
    WHEN (OLD.status <> 'draft') EXECUTE FUNCTION forbid_modify();

-- Ledger rows are never deleted, and amounts never change (use reversal)
CREATE FUNCTION txn_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.amount IS DISTINCT FROM OLD.amount OR NEW.direction IS DISTINCT FROM OLD.direction
       OR NEW.bank_account_id IS DISTINCT FROM OLD.bank_account_id
    THEN RAISE EXCEPTION 'Transaction % amount/direction/account are immutable; post a reversal', OLD.txn_no;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_txn_guard BEFORE UPDATE ON transactions FOR EACH ROW EXECUTE FUNCTION txn_guard();
CREATE TRIGGER trg_txn_no_delete BEFORE DELETE ON transactions FOR EACH ROW EXECUTE FUNCTION forbid_modify();
