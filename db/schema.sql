-- =====================================================================
-- Fynity Innovations LLP — Management Portal
-- PostgreSQL 16 reference schema (Flask + SQLAlchemy 2 + Alembic)
--
-- Conventions
--   * PK: uuid (gen_random_uuid()); human-readable codes are separate UNIQUE columns
--   * Money: NUMERIC(14,2); never float
--   * Time: timestamptz (UTC stored, IST displayed); business dates: date
--   * Status fields: text + CHECK (easier to evolve with Alembic than native enums)
--   * Audit columns on business tables: created_at/by, updated_at/by
--   * Soft delete: deleted_at on business records; financial rows are reversed, never deleted
--   * Sensitive values: *_enc bytea (app-level Fernet) + *_last4 for masked display
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pg_trgm;   -- fuzzy duplicate detection / global search

-- =====================================================================
-- 1. AUTH & USERS
-- =====================================================================

CREATE TABLE users (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email                 citext NOT NULL UNIQUE,
    password_hash         text,                         -- argon2; NULL until setup link used
    role                  text NOT NULL CHECK (role IN ('admin','employee')),
    status                text NOT NULL DEFAULT 'pending_setup'
                          CHECK (status IN ('pending_setup','active','suspended','deactivated')),
    full_name             text NOT NULL,
    phone                 text,
    must_change_password  boolean NOT NULL DEFAULT false,
    totp_secret_enc       bytea,                        -- optional 2FA
    failed_login_count    int NOT NULL DEFAULT 0,
    locked_until          timestamptz,
    last_login_at         timestamptz,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    created_by            uuid REFERENCES users(id),
    updated_by            uuid REFERENCES users(id)
);

-- Server-side session registry (active sessions / logout everywhere)
CREATE TABLE user_sessions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid NOT NULL REFERENCES users(id),
    session_hash    text NOT NULL UNIQUE,
    ip              inet,
    user_agent      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    expires_at      timestamptz NOT NULL,
    revoked_at      timestamptz
);
CREATE INDEX ix_user_sessions_user ON user_sessions(user_id) WHERE revoked_at IS NULL;

CREATE TABLE login_history (
    id              bigserial PRIMARY KEY,
    user_id         uuid REFERENCES users(id),
    email_attempted citext NOT NULL,
    success         boolean NOT NULL,
    failure_reason  text,
    ip              inet,
    user_agent      text,
    occurred_at     timestamptz NOT NULL DEFAULT now()
);

-- OTPs, password-setup links, reset links (store only hashes)
CREATE TABLE auth_tokens (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid REFERENCES users(id),
    email           citext NOT NULL,
    purpose         text NOT NULL CHECK (purpose IN ('email_otp','password_setup','password_reset')),
    token_hash      text NOT NULL,
    attempts        int NOT NULL DEFAULT 0,
    expires_at      timestamptz NOT NULL,
    used_at         timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_auth_tokens_lookup ON auth_tokens(email, purpose) WHERE used_at IS NULL;

-- =====================================================================
-- 2. FILES (private object storage metadata)
-- =====================================================================

CREATE TABLE files (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    storage_key     text NOT NULL UNIQUE,              -- R2/S3 object key, never a public URL
    original_name   text NOT NULL,
    mime_type       text NOT NULL,
    size_bytes      bigint NOT NULL,
    sha256          text NOT NULL,
    sensitivity     text NOT NULL DEFAULT 'internal'
                    CHECK (sensitivity IN ('internal','confidential','restricted')), -- restricted = ID docs
    uploaded_by     uuid REFERENCES users(id),
    uploaded_at     timestamptz NOT NULL DEFAULT now(),
    deleted_at      timestamptz
);

-- Attach any file to any record
CREATE TABLE file_links (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    file_id         uuid NOT NULL REFERENCES files(id),
    entity_type     text NOT NULL,     -- 'engagement','client','employee','invoice','bill','expense','receipt',...
    entity_id       uuid NOT NULL,
    category        text NOT NULL,     -- 'agreement','payment_proof','certificate','aadhaar_front','pan','resume',...
    note            text,
    created_by      uuid REFERENCES users(id),
    created_at      timestamptz NOT NULL DEFAULT now(),
    deleted_at      timestamptz
);
CREATE INDEX ix_file_links_entity ON file_links(entity_type, entity_id) WHERE deleted_at IS NULL;

-- =====================================================================
-- 3. SETTINGS & MASTER DATA
-- =====================================================================

CREATE TABLE company_settings (
    id                      smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),   -- single row
    legal_name              text NOT NULL,
    display_name            text,
    logo_file_id            uuid REFERENCES files(id),
    address_line1           text, address_line2 text, city text, state text,
    state_code              char(2),        -- GST state code, e.g. '33' Tamil Nadu
    pincode                 text,
    email                   text, secondary_email text, accounts_email text, phone text, website text,
    pan                     text,
    gstin                   text,
    llpin                   text,
    signatory_name          text,
    signatory_designation   text,
    signature_file_id       uuid REFERENCES files(id),
    fy_start_month          smallint NOT NULL DEFAULT 4,      -- April
    invoice_terms           text,
    invoice_footer          text,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    updated_by              uuid REFERENCES users(id)
);

CREATE TABLE number_series (
    code            text PRIMARY KEY,         -- INV_PROJECT, INV_WORKSHOP, INV_PROGRAM, INV_EVENT, INV_OTHER, BILL, PAYSLIP, RECEIPT, EXPENSE, TXN, EMPLOYEE, ENG_PROJECT...
    prefix          text NOT NULL,            -- FYNPR251128, FYNWS251128, FYNCL251128, FYNET251128, ... (251128 is a fixed code, not a date)
    period_format   text NOT NULL DEFAULT '', -- '' = one running counter forever (Fynity's choice); strftime ('%y') would reset per period
    seq_width       smallint NOT NULL DEFAULT 2,   -- minimum digits; grows past 99 / 999 automatically
    description     text,
    is_active       boolean NOT NULL DEFAULT true
);

-- Counter per series per period (atomic upsert: INSERT ... ON CONFLICT DO UPDATE ... RETURNING)
CREATE TABLE document_sequences (
    series_code     text NOT NULL REFERENCES number_series(code),
    period_key      text NOT NULL,            -- '251128' for daily, '2611' monthly, '' never-reset
    last_value      int  NOT NULL,
    PRIMARY KEY (series_code, period_key)
);

-- Generic simple lookups: designations, departments, payment methods, project categories, etc.
CREATE TABLE master_options (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    list_code       text NOT NULL,            -- 'designation','department','payment_method','engagement_category','org_type'
    code            text NOT NULL,
    label           text NOT NULL,
    sort_order      int NOT NULL DEFAULT 0,
    is_active       boolean NOT NULL DEFAULT true,
    UNIQUE (list_code, code)
);

-- Ledger / expense categories (credit & debit)
CREATE TABLE finance_categories (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    direction       text NOT NULL CHECK (direction IN ('credit','debit')),
    code            text NOT NULL UNIQUE,     -- project_payment, workshop_payment, salary, trainer_payment, travel, software, founder_contribution, refund...
    name            text NOT NULL,
    parent_id       uuid REFERENCES finance_categories(id),
    is_operating    boolean NOT NULL DEFAULT true,   -- counts toward operating expense / revenue
    is_active       boolean NOT NULL DEFAULT true
);

CREATE TABLE tax_rates (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL,            -- 'GST 18%', 'Exempt', 'Nil'
    rate            numeric(5,2) NOT NULL CHECK (rate >= 0),
    is_exempt       boolean NOT NULL DEFAULT false,
    is_active       boolean NOT NULL DEFAULT true
);

CREATE TABLE skills (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL UNIQUE,     -- Python, Java, MERN, AI, ML, Data Science, SQL, Power BI, Cloud, Full Stack
    category        text
);

-- =====================================================================
-- 4. BANK ACCOUNTS
-- =====================================================================

CREATE TABLE bank_accounts (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name                text NOT NULL,            -- 'HDFC Current', 'Petty Cash'
    kind                text NOT NULL DEFAULT 'bank' CHECK (kind IN ('bank','cash','upi_wallet')),
    bank_name           text,
    branch              text,
    account_no_enc      bytea,
    account_last4       text,
    ifsc                text,
    upi_id              text,
    opening_balance     numeric(14,2) NOT NULL DEFAULT 0,
    opening_date        date NOT NULL,
    show_on_invoice     boolean NOT NULL DEFAULT false,
    is_active           boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id)
);

-- =====================================================================
-- 5. CLIENTS & VENDORS
-- =====================================================================

CREATE TABLE clients (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_code         text NOT NULL UNIQUE,                 -- CLT0001
    name                text NOT NULL,
    normalized_name     text NOT NULL,                        -- lower, no punctuation; for dedupe
    org_type            text NOT NULL CHECK (org_type IN ('college','university','company','government','ngo','individual','other')),
    website             text,
    email               text, phone text, alt_phone text,
    address_line1       text, address_line2 text, city text, state text, state_code char(2), pincode text,
    country             text NOT NULL DEFAULT 'India',
    gstin               text,
    pan                 text,
    notes               text,
    is_active           boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at          timestamptz
);
CREATE UNIQUE INDEX ux_clients_gstin ON clients(gstin) WHERE gstin IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX ix_clients_name_trgm ON clients USING gin (normalized_name gin_trgm_ops);  -- "similar client exists?" warning

CREATE TABLE client_contacts (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id       uuid NOT NULL REFERENCES clients(id),
    name            text NOT NULL,
    designation     text,
    contact_role    text NOT NULL DEFAULT 'other'
                    CHECK (contact_role IN ('principal','placement_officer','coordinator','hod','accounts','director','other')),
    email           text, phone text, alt_phone text,
    is_primary      boolean NOT NULL DEFAULT false,
    notes           text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at      timestamptz
);
CREATE INDEX ix_client_contacts_client ON client_contacts(client_id);

CREATE TABLE client_interactions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id       uuid NOT NULL REFERENCES clients(id),
    engagement_id   uuid,                                     -- FK added after engagements
    contact_id      uuid REFERENCES client_contacts(id),
    kind            text NOT NULL CHECK (kind IN ('call','meeting','email','visit','other')),
    occurred_at     timestamptz NOT NULL,
    summary         text NOT NULL,
    next_follow_up  date,
    created_by      uuid REFERENCES users(id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE vendors (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL,
    normalized_name text NOT NULL,
    email text, phone text, address text,
    gstin           text,
    pan             text,
    notes           text,
    is_active       boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at      timestamptz
);
CREATE UNIQUE INDEX ux_vendors_gstin ON vendors(gstin) WHERE gstin IS NOT NULL AND deleted_at IS NULL;

-- =====================================================================
-- 6. EMPLOYEES & ONBOARDING
-- =====================================================================

CREATE TABLE employees (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_code       text NOT NULL UNIQUE,             -- FYNEMP0001
    user_id             uuid UNIQUE REFERENCES users(id), -- login account (NULL if no portal access)
    full_name           text NOT NULL,
    name_as_pan         text,
    name_as_aadhaar     text,
    email               citext NOT NULL UNIQUE,
    phone               text, alt_phone text,
    date_of_birth       date,
    gender              text,
    blood_group         text,
    photo_file_id       uuid REFERENCES files(id),
    current_address     text,
    permanent_address   text,
    employee_type       text NOT NULL CHECK (employee_type IN ('employee','trainer','consultant','intern','founder')),
    designation         text,                              -- master_options('designation')
    department          text,
    employment_type     text CHECK (employment_type IN ('full_time','part_time','contract','freelance','internship')),
    work_location       text,                              -- printed on payslip
    joining_date        date,
    probation_months    smallint,
    reporting_manager_id uuid REFERENCES employees(id),
    status              text NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active','inactive','resigned','terminated')),
    exit_date           date,
    exit_reason         text,
    experience_years    numeric(4,1),
    previous_company    text,
    github_url text, linkedin_url text, portfolio_url text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at          timestamptz
);

-- Sensitive: separate table, encrypted, decrypted only by a dedicated service (access logged)
CREATE TABLE employee_identity (
    employee_id         uuid PRIMARY KEY REFERENCES employees(id),
    aadhaar_enc         bytea,
    aadhaar_last4       text,
    pan_enc             bytea,
    pan_masked          text,          -- 'ABCXX1234X' style
    other_id_type       text,
    other_id_enc        bytea,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    updated_by          uuid REFERENCES users(id)
);

CREATE TABLE employee_bank_accounts (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id         uuid NOT NULL REFERENCES employees(id),
    account_holder      text NOT NULL,
    bank_name           text NOT NULL,
    branch              text,
    account_no_enc      bytea NOT NULL,
    account_last4       text NOT NULL,
    ifsc                text NOT NULL,
    is_primary          boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id),
    deleted_at          timestamptz
);
CREATE UNIQUE INDEX ux_emp_bank_primary ON employee_bank_accounts(employee_id) WHERE is_primary AND deleted_at IS NULL;

CREATE TABLE employee_emergency_contacts (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    name            text NOT NULL,
    relationship    text,
    phone           text NOT NULL, alt_phone text, address text
);

CREATE TABLE employee_education (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    degree          text NOT NULL,
    specialization  text,
    college         text,
    university      text,
    passing_year    smallint,
    score           numeric(5,2),
    score_type      text CHECK (score_type IN ('cgpa','percentage'))
);

CREATE TABLE employee_experience (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    company         text NOT NULL,
    role            text,
    from_date       date, to_date date,
    description     text
);

CREATE TABLE employee_skills (
    employee_id     uuid NOT NULL REFERENCES employees(id),
    skill_id        uuid NOT NULL REFERENCES skills(id),
    kind            text NOT NULL DEFAULT 'technical' CHECK (kind IN ('technical','soft')),
    level           smallint CHECK (level BETWEEN 1 AND 5),
    PRIMARY KEY (employee_id, skill_id)
);

-- Designation / department / status / salary changes (salary amounts live in salary_structures)
CREATE TABLE employment_history (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    change_type     text NOT NULL CHECK (change_type IN ('joined','designation','department','employment_type','salary_revision','status','exit','manager')),
    effective_date  date NOT NULL,
    old_values      jsonb,
    new_values      jsonb,
    reason          text,
    created_by      uuid REFERENCES users(id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Onboarding --------------------------------------------------------

CREATE TABLE registration_invites (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash      text NOT NULL UNIQUE,
    email           citext,                     -- optional: lock invite to one email
    employee_type   text NOT NULL CHECK (employee_type IN ('employee','trainer','consultant','intern')),
    max_uses        int NOT NULL DEFAULT 1,
    use_count       int NOT NULL DEFAULT 0 CHECK (use_count <= max_uses),
    expires_at      timestamptz NOT NULL,
    revoked_at      timestamptz,
    created_by      uuid NOT NULL REFERENCES users(id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE employee_applications (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    invite_id           uuid NOT NULL REFERENCES registration_invites(id),
    email               citext NOT NULL,
    email_verified_at   timestamptz,
    status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft','pending_approval','approved','rejected','withdrawn')),
    form_data           jsonb NOT NULL DEFAULT '{}',   -- non-sensitive fields
    sensitive_enc       bytea,                          -- encrypted JSON: aadhaar, pan, bank account
    declaration_accepted_at timestamptz,
    submitted_at        timestamptz,
    reviewed_by         uuid REFERENCES users(id),
    reviewed_at         timestamptz,
    rejection_reason    text,
    employee_id         uuid UNIQUE REFERENCES employees(id),   -- set once on approval
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);
-- Only one live application per email
CREATE UNIQUE INDEX ux_app_email_live ON employee_applications(email)
    WHERE status IN ('draft','pending_approval');

-- =====================================================================
-- 7. ENGAGEMENTS (projects, workshops, programs, events)
-- =====================================================================

CREATE TABLE engagements (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code                text NOT NULL UNIQUE,            -- PR-26001 / WS-26001 / CL-26001 / ET-26001
    type                text NOT NULL CHECK (type IN ('project','workshop','program','event')),
    title               text NOT NULL,
    description         text,
    category            text,                            -- master_options('engagement_category')
    client_id           uuid REFERENCES clients(id),
    primary_contact_id  uuid REFERENCES client_contacts(id),
    coordinator_id      uuid REFERENCES employees(id),
    start_date          date,
    end_date            date,
    actual_end_date     date,
    duration_days       int GENERATED ALWAYS AS (end_date - start_date + 1) STORED,
    status              text NOT NULL DEFAULT 'upcoming'
                        CHECK (status IN ('draft','upcoming','active','on_hold','completed','cancelled')),
    delivery_mode       text CHECK (delivery_mode IN ('online','offline','hybrid')),
    location            text,
    participant_count   int,
    contract_value      numeric(14,2) NOT NULL DEFAULT 0 CHECK (contract_value >= 0),
    expected_revenue    numeric(14,2),
    currency            char(3) NOT NULL DEFAULT 'INR',
    tax_rate_id         uuid REFERENCES tax_rates(id),
    tax_notes           text,
    progress_pct        smallint NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    current_stage       text,
    image_file_id       uuid REFERENCES files(id),
    notes               text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    archived_at         timestamptz,
    deleted_at          timestamptz,
    CHECK (end_date IS NULL OR start_date IS NULL OR end_date >= start_date)
);
CREATE INDEX ix_engagements_type_status ON engagements(type, status) WHERE deleted_at IS NULL;
CREATE INDEX ix_engagements_client ON engagements(client_id);

ALTER TABLE client_interactions
    ADD CONSTRAINT fk_ci_engagement FOREIGN KEY (engagement_id) REFERENCES engagements(id);

-- Workshop-only fields (1:1)
CREATE TABLE workshop_details (
    engagement_id           uuid PRIMARY KEY REFERENCES engagements(id),
    per_student_cost        numeric(12,2),
    certificate_status      text NOT NULL DEFAULT 'not_started'
                            CHECK (certificate_status IN ('not_started','generated','sent','acknowledged')),
    certificates_sent_on    date,
    ack_received            boolean NOT NULL DEFAULT false,
    ack_file_id             uuid REFERENCES files(id)          -- acknowledgement screenshot
);

CREATE TABLE workshop_sections (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    engagement_id       uuid NOT NULL REFERENCES engagements(id),
    title               text NOT NULL,
    description         text,
    branch              text,                 -- CSE / ECE / IT
    academic_year       text,                 -- 'II Year'
    student_count       int NOT NULL DEFAULT 0 CHECK (student_count >= 0),
    trainer_id          uuid REFERENCES employees(id),
    start_date          date, end_date date,
    duration_days       int GENERATED ALWAYS AS (end_date - start_date + 1) STORED,
    budget              numeric(14,2) NOT NULL DEFAULT 0,
    per_student_cost    numeric(12,2),
    delivery_mode       text CHECK (delivery_mode IN ('online','offline','hybrid')),
    status              text NOT NULL DEFAULT 'upcoming'
                        CHECK (status IN ('upcoming','active','on_hold','completed','cancelled')),
    sort_order          int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at          timestamptz
);
CREATE INDEX ix_ws_sections_eng ON workshop_sections(engagement_id) WHERE deleted_at IS NULL;

CREATE TABLE workshop_section_skills (
    section_id      uuid NOT NULL REFERENCES workshop_sections(id),
    skill_id        uuid NOT NULL REFERENCES skills(id),
    PRIMARY KEY (section_id, skill_id)
);

CREATE TABLE engagement_members (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    engagement_id       uuid NOT NULL REFERENCES engagements(id),
    employee_id         uuid NOT NULL REFERENCES employees(id),
    section_id          uuid REFERENCES workshop_sections(id),
    role                text NOT NULL CHECK (role IN ('manager','coordinator','trainer','member')),
    responsibilities    text,
    agreed_fee          numeric(12,2),            -- trainer fee if applicable
    assigned_from       date, assigned_to date,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id),
    removed_at          timestamptz
);
CREATE UNIQUE INDEX ux_eng_member ON engagement_members(engagement_id, employee_id, section_id)
    NULLS NOT DISTINCT WHERE removed_at IS NULL;
CREATE INDEX ix_eng_members_employee ON engagement_members(employee_id) WHERE removed_at IS NULL;

CREATE TABLE engagement_updates (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    engagement_id   uuid NOT NULL REFERENCES engagements(id),
    progress_pct    smallint CHECK (progress_pct BETWEEN 0 AND 100),
    stage           text,
    description     text NOT NULL,
    update_date     date NOT NULL DEFAULT current_date,
    created_by      uuid REFERENCES users(id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Payment phases (expected). Actual money is in receipts/receipt_allocations.
CREATE TABLE payment_phases (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    engagement_id       uuid NOT NULL REFERENCES engagements(id),
    seq                 smallint NOT NULL,
    name                text NOT NULL,
    expected_amount     numeric(14,2) NOT NULL CHECK (expected_amount >= 0),
    expected_date       date,
    notes               text,
    is_cancelled        boolean NOT NULL DEFAULT false,      -- waived / dropped by agreement
    cancel_reason       text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    UNIQUE (engagement_id, seq)
);

-- =====================================================================
-- 8. LEDGER (company bank/cash only — founder-personal payments never hit this)
-- =====================================================================

CREATE TABLE transactions (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    txn_no              text NOT NULL UNIQUE,                -- FYNTX261121001
    txn_date            date NOT NULL,
    direction           text NOT NULL CHECK (direction IN ('credit','debit')),
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    bank_account_id     uuid NOT NULL REFERENCES bank_accounts(id),
    category_id         uuid NOT NULL REFERENCES finance_categories(id),
    description         text NOT NULL,
    counterparty_name   text,
    client_id           uuid REFERENCES clients(id),
    vendor_id           uuid REFERENCES vendors(id),
    user_id             uuid REFERENCES users(id),           -- founder contribution / reimbursement payee
    employee_id         uuid REFERENCES employees(id),       -- salary / trainer
    engagement_id       uuid REFERENCES engagements(id),
    source_type         text NOT NULL CHECK (source_type IN
                        ('manual','receipt','bill_payment','expense','payslip','reimbursement','reversal')),
    source_id           uuid,                                -- id in the source table
    payment_method      text,                                -- master_options('payment_method')
    reference_no        text,                                -- UTR / cheque / UPI ref
    proof_file_id       uuid REFERENCES files(id),
    status              text NOT NULL DEFAULT 'posted' CHECK (status IN ('posted','reversed')),
    reversal_of_id      uuid UNIQUE REFERENCES transactions(id),   -- this row reverses that one
    reversal_reason     text,
    reconciliation_id   uuid,                                -- FK below
    idempotency_key     text UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    CHECK ((source_type = 'manual') = (source_id IS NULL)),
    CHECK ((source_type = 'reversal') = (reversal_of_id IS NOT NULL))
);
-- One ledger row per source record (no double posting)
CREATE UNIQUE INDEX ux_txn_source ON transactions(source_type, source_id)
    WHERE source_id IS NOT NULL AND source_type <> 'reversal';
CREATE INDEX ix_txn_bank_date ON transactions(bank_account_id, txn_date);
CREATE INDEX ix_txn_engagement ON transactions(engagement_id);
CREATE INDEX ix_txn_reference ON transactions(reference_no) WHERE reference_no IS NOT NULL;  -- duplicate-UTR warning

CREATE TABLE bank_reconciliations (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    bank_account_id     uuid NOT NULL REFERENCES bank_accounts(id),
    statement_date      date NOT NULL,
    statement_balance   numeric(14,2) NOT NULL,
    ledger_balance      numeric(14,2) NOT NULL,
    difference          numeric(14,2) GENERATED ALWAYS AS (statement_balance - ledger_balance) STORED,
    statement_file_id   uuid REFERENCES files(id),
    notes               text,
    reconciled_by       uuid NOT NULL REFERENCES users(id),
    reconciled_at       timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE transactions
    ADD CONSTRAINT fk_txn_recon FOREIGN KEY (reconciliation_id) REFERENCES bank_reconciliations(id);

-- =====================================================================
-- 9. INVOICES & RECEIPTS
-- =====================================================================

CREATE TABLE invoices (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_no          text UNIQUE,                         -- NULL while draft; FYNPR25112801 on issue
    series_code         text NOT NULL REFERENCES number_series(code),  -- INV_PROJECT/WORKSHOP/PROGRAM/EVENT/OTHER
    source              text NOT NULL DEFAULT 'portal' CHECK (source IN ('portal','imported')),  -- imported = pre-portal invoice, keeps its old number
    layout              text NOT NULL DEFAULT 'itemized'
                        CHECK (layout IN ('workshop','instalment','itemized')),   -- which PDF layout (pdf/invoice.html)
    details             jsonb NOT NULL DEFAULT '{}',         -- layout snapshot: workshop {title, dates, sections[], fee_per_student}
                                                             --                  instalment {engagement_title, domain, total_cost, instalment_label, pct}
    engagement_id       uuid REFERENCES engagements(id),
    payment_phase_id    uuid REFERENCES payment_phases(id),  -- instalment invoices bill one phase
    client_id           uuid NOT NULL REFERENCES clients(id),
    invoice_date        date NOT NULL,
    due_date            date,
    status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft','issued','partially_paid','paid','cancelled')),
                        -- 'overdue' is derived: issued/partially_paid AND due_date < today
    -- Bill-to snapshot (frozen at issue)
    bill_to_attention   text,                                -- 'Accounts Department'
    bill_to_name        text NOT NULL,
    bill_to_contact     text,
    bill_to_address     text,
    bill_to_gstin       text,
    bill_to_state_code  char(2),
    bill_to_email       text,
    bill_to_phone       text,
    place_of_supply     char(2),
    reference_no        text,                                -- PO / work order no.
    -- Totals (computed by service from lines; stored for reporting)
    subtotal            numeric(14,2) NOT NULL DEFAULT 0,
    discount_amount     numeric(14,2) NOT NULL DEFAULT 0,
    taxable_amount      numeric(14,2) NOT NULL DEFAULT 0,
    cgst_amount         numeric(14,2) NOT NULL DEFAULT 0,
    sgst_amount         numeric(14,2) NOT NULL DEFAULT 0,
    igst_amount         numeric(14,2) NOT NULL DEFAULT 0,
    round_off           numeric(6,2)  NOT NULL DEFAULT 0,
    total_amount        numeric(14,2) NOT NULL DEFAULT 0,
    amount_in_words     text,
    bank_account_id     uuid REFERENCES bank_accounts(id),   -- printed payment details
    notes               text,
    terms               text,
    pdf_file_id         uuid REFERENCES files(id),
    issued_at           timestamptz, issued_by uuid REFERENCES users(id),
    cancelled_at        timestamptz, cancelled_by uuid REFERENCES users(id),
    cancel_reason       text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    CHECK (status = 'draft' OR invoice_no IS NOT NULL),
    CHECK (status <> 'cancelled' OR cancel_reason IS NOT NULL),
    CHECK (total_amount = taxable_amount + cgst_amount + sgst_amount + igst_amount + round_off)
);
CREATE INDEX ix_invoices_engagement ON invoices(engagement_id);
CREATE INDEX ix_invoices_client ON invoices(client_id);

CREATE TABLE invoice_items (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id      uuid NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,   -- cascade only matters for drafts
    seq             smallint NOT NULL,
    description     text NOT NULL,
    hsn_sac         text,
    quantity        numeric(12,3) NOT NULL DEFAULT 1 CHECK (quantity > 0),
    unit            text,
    rate            numeric(14,2) NOT NULL CHECK (rate >= 0),
    discount        numeric(14,2) NOT NULL DEFAULT 0,
    taxable_amount  numeric(14,2) NOT NULL,
    tax_rate        numeric(5,2) NOT NULL DEFAULT 0,
    tax_amount      numeric(14,2) NOT NULL DEFAULT 0,
    line_total      numeric(14,2) NOT NULL,
    UNIQUE (invoice_id, seq)
);

-- Money actually received from a client
CREATE TABLE receipts (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_no          text NOT NULL UNIQUE,                -- FYNRC26112101
    client_id           uuid REFERENCES clients(id),
    engagement_id       uuid REFERENCES engagements(id),
    received_date       date NOT NULL,
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    tds_deducted        numeric(14,2) NOT NULL DEFAULT 0,    -- client TDS withheld (counts toward invoice settlement)
    bank_account_id     uuid NOT NULL REFERENCES bank_accounts(id),
    payment_method      text NOT NULL,
    reference_no        text,
    description         text,
    proof_file_id       uuid REFERENCES files(id),
    status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active','reversed')),
    reversed_at         timestamptz, reversed_by uuid REFERENCES users(id), reversal_reason text,
    idempotency_key     text NOT NULL UNIQUE,                -- form token; repeat submit = no-op
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id)
);
CREATE INDEX ix_receipts_engagement ON receipts(engagement_id);

-- Split one receipt across phases and/or invoices
CREATE TABLE receipt_allocations (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_id          uuid NOT NULL REFERENCES receipts(id),
    payment_phase_id    uuid REFERENCES payment_phases(id),
    invoice_id          uuid REFERENCES invoices(id),
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    CHECK (payment_phase_id IS NOT NULL OR invoice_id IS NOT NULL)
);
CREATE INDEX ix_ra_phase ON receipt_allocations(payment_phase_id);
CREATE INDEX ix_ra_invoice ON receipt_allocations(invoice_id);

-- =====================================================================
-- 10. BILLS, EXPENSES, REIMBURSEMENTS
-- =====================================================================

CREATE TABLE bills (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    bill_ref            text NOT NULL UNIQUE,                -- FYNBL26112101 (internal)
    vendor_bill_no      text,                                -- number printed on vendor's bill
    vendor_id           uuid NOT NULL REFERENCES vendors(id),
    bill_date           date NOT NULL,
    due_date            date,
    description         text,
    category_id         uuid NOT NULL REFERENCES finance_categories(id),
    engagement_id       uuid REFERENCES engagements(id),
    amount_before_tax   numeric(14,2) NOT NULL CHECK (amount_before_tax >= 0),
    tax_amount          numeric(14,2) NOT NULL DEFAULT 0,
    tds_amount          numeric(14,2) NOT NULL DEFAULT 0,    -- TDS we withhold on vendor
    total_amount        numeric(14,2) NOT NULL,
    status              text NOT NULL DEFAULT 'unpaid'
                        CHECK (status IN ('draft','unpaid','partially_paid','paid','cancelled')),
    bill_file_id        uuid REFERENCES files(id),           -- vendor's original
    pdf_file_id         uuid REFERENCES files(id),           -- our generated bill voucher
    notes               text,
    cancel_reason       text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    CHECK (total_amount = amount_before_tax + tax_amount),
    UNIQUE (vendor_id, vendor_bill_no)                       -- same vendor bill can't be entered twice
);

-- Every business cost. Bill payments, trainer fees, travel, software, founder-paid costs, employee claims.
CREATE TABLE expenses (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    expense_no          text NOT NULL UNIQUE,                -- FYNEX26112101
    expense_date        date NOT NULL,
    category_id         uuid NOT NULL REFERENCES finance_categories(id),
    engagement_id       uuid REFERENCES engagements(id),
    bill_id             uuid REFERENCES bills(id),           -- set when this is a payment against a bill
    vendor_id           uuid REFERENCES vendors(id),
    payee_employee_id   uuid REFERENCES employees(id),       -- trainer/consultant being paid
    description         text NOT NULL,
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    -- Who paid
    paid_source         text NOT NULL CHECK (paid_source IN ('company_account','founder_personal','employee_personal')),
    paid_by_user_id     uuid REFERENCES users(id),           -- the founder/employee who paid personally
    bank_account_id     uuid REFERENCES bank_accounts(id),   -- when company_account
    payment_method      text,
    reference_no        text,
    receipt_file_id     uuid REFERENCES files(id),
    notes               text,
    -- Claim workflow (only for personal payments)
    claim_status        text NOT NULL DEFAULT 'not_applicable'
                        CHECK (claim_status IN ('not_applicable','unclaimed','submitted','under_review',
                                                'approved','rejected','reimbursement_pending','reimbursed')),
    submitted_at        timestamptz,
    reviewed_by         uuid REFERENCES users(id),
    reviewed_at         timestamptz,
    review_note         text,
    status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active','cancelled')),
    cancel_reason       text,
    idempotency_key     text UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    -- Company-paid → no reimbursement possible; personal → must have a payer
    CHECK ( (paid_source = 'company_account' AND claim_status = 'not_applicable' AND bank_account_id IS NOT NULL)
         OR (paid_source <> 'company_account' AND claim_status <> 'not_applicable' AND paid_by_user_id IS NOT NULL) )
);
CREATE INDEX ix_expenses_engagement ON expenses(engagement_id);
CREATE INDEX ix_expenses_claim ON expenses(paid_by_user_id, claim_status);

-- One bank payout settling one or more approved claims
CREATE TABLE reimbursements (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    payee_user_id       uuid NOT NULL REFERENCES users(id),
    paid_date           date NOT NULL,
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    bank_account_id     uuid NOT NULL REFERENCES bank_accounts(id),
    payment_method      text NOT NULL,
    reference_no        text,
    proof_file_id       uuid REFERENCES files(id),
    idempotency_key     text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

CREATE TABLE reimbursement_items (
    reimbursement_id    uuid NOT NULL REFERENCES reimbursements(id),
    expense_id          uuid NOT NULL UNIQUE REFERENCES expenses(id),   -- an expense is reimbursed once
    amount              numeric(14,2) NOT NULL CHECK (amount > 0),
    PRIMARY KEY (reimbursement_id, expense_id)
);

-- =====================================================================
-- 11. PAYROLL
-- =====================================================================

CREATE TABLE salary_components (
    code            text PRIMARY KEY,         -- BASIC, HRA, SPECIAL, CONVEYANCE, INCENTIVE, BONUS, PF, ESI, PT, TDS, LOP, ADVANCE, OTHER_DED
    name            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('earning','deduction')),
    is_statutory    boolean NOT NULL DEFAULT false,
    sort_order      int NOT NULL DEFAULT 0,
    is_active       boolean NOT NULL DEFAULT true
);

-- Salary history: a new row per revision; never edit a past row
CREATE TABLE salary_structures (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    effective_from  date NOT NULL,
    effective_to    date,
    ctc_annual      numeric(14,2),
    reason          text,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id),
    UNIQUE (employee_id, effective_from)
);

CREATE TABLE salary_structure_lines (
    structure_id    uuid NOT NULL REFERENCES salary_structures(id),
    component_code  text NOT NULL REFERENCES salary_components(code),
    monthly_amount  numeric(12,2) NOT NULL CHECK (monthly_amount >= 0),
    PRIMARY KEY (structure_id, component_code)
);

CREATE TABLE payroll_runs (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    period_month    date NOT NULL UNIQUE CHECK (extract(day FROM period_month) = 1),
    status          text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','paid')),
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

CREATE TABLE payslips (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    payslip_no          text UNIQUE,                         -- FYNPS2611001, assigned on publish
    employee_id         uuid NOT NULL REFERENCES employees(id),
    payroll_run_id      uuid REFERENCES payroll_runs(id),
    salary_structure_id uuid REFERENCES salary_structures(id),
    period_start        date NOT NULL,
    period_end          date NOT NULL,
    working_days        numeric(4,1),
    paid_days           numeric(4,1),
    lop_days            numeric(4,1) NOT NULL DEFAULT 0,
    employee_snapshot   jsonb NOT NULL,      -- name, code, designation, dept, DOJ, PAN masked, bank last4, UAN...
    gross_earnings      numeric(12,2) NOT NULL,
    total_deductions    numeric(12,2) NOT NULL,
    net_pay             numeric(12,2) NOT NULL,
    net_pay_in_words    text,
    status              text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','paid','void')),
    published_at        timestamptz, published_by uuid REFERENCES users(id),
    payment_date        date,
    bank_account_id     uuid REFERENCES bank_accounts(id),
    payment_method      text,
    reference_no        text,
    pdf_file_id         uuid REFERENCES files(id),
    void_reason         text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    CHECK (net_pay = gross_earnings - total_deductions),
    CHECK (status = 'draft' OR payslip_no IS NOT NULL)
);
CREATE UNIQUE INDEX ux_payslip_emp_period ON payslips(employee_id, period_start) WHERE status <> 'void';

CREATE TABLE payslip_lines (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    payslip_id      uuid NOT NULL REFERENCES payslips(id),
    component_code  text NOT NULL REFERENCES salary_components(code),
    label           text NOT NULL,           -- snapshot of component name
    kind            text NOT NULL CHECK (kind IN ('earning','deduction')),
    amount          numeric(12,2) NOT NULL CHECK (amount >= 0),
    seq             smallint NOT NULL
);

-- =====================================================================
-- 12. TASKS, ATTENDANCE, LEAVE
-- =====================================================================

CREATE TABLE tasks (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title           text NOT NULL,
    description     text,
    engagement_id   uuid REFERENCES engagements(id),
    priority        text NOT NULL DEFAULT 'medium' CHECK (priority IN ('low','medium','high','urgent')),
    start_date      date,
    due_date        date,
    status          text NOT NULL DEFAULT 'todo'
                    CHECK (status IN ('todo','in_progress','under_review','completed','on_hold')),
    progress_pct    smallint NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    completed_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES users(id), updated_by uuid REFERENCES users(id),
    deleted_at      timestamptz
);

CREATE TABLE task_assignees (
    task_id         uuid NOT NULL REFERENCES tasks(id),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    PRIMARY KEY (task_id, employee_id)
);

CREATE TABLE task_comments (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         uuid NOT NULL REFERENCES tasks(id),
    user_id         uuid NOT NULL REFERENCES users(id),
    body            text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE attendance (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    work_date       date NOT NULL,
    check_in        timestamptz,
    check_out       timestamptz,
    work_minutes    int,
    status          text NOT NULL CHECK (status IN ('present','absent','half_day','wfh','on_duty','leave')),
    source          text NOT NULL DEFAULT 'web' CHECK (source IN ('web','admin','import')),
    note            text,
    updated_at timestamptz NOT NULL DEFAULT now(), updated_by uuid REFERENCES users(id),
    UNIQUE (employee_id, work_date)
);   -- corrections are captured in activity_logs

CREATE TABLE leave_types (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code            text NOT NULL UNIQUE,     -- CL, SL, EL, LOP
    name            text NOT NULL,
    annual_quota    numeric(4,1),
    is_paid         boolean NOT NULL DEFAULT true,
    is_active       boolean NOT NULL DEFAULT true
);

CREATE TABLE leave_balances (
    employee_id     uuid NOT NULL REFERENCES employees(id),
    leave_type_id   uuid NOT NULL REFERENCES leave_types(id),
    fy_start_year   smallint NOT NULL,        -- 2026 = FY 2026-27
    allocated       numeric(4,1) NOT NULL DEFAULT 0,
    used            numeric(4,1) NOT NULL DEFAULT 0,
    PRIMARY KEY (employee_id, leave_type_id, fy_start_year)
);

CREATE TABLE leave_requests (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id     uuid NOT NULL REFERENCES employees(id),
    leave_type_id   uuid NOT NULL REFERENCES leave_types(id),
    start_date      date NOT NULL,
    end_date        date NOT NULL,
    half_day        boolean NOT NULL DEFAULT false,
    days            numeric(4,1) NOT NULL,
    reason          text,
    document_file_id uuid REFERENCES files(id),
    status          text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','cancelled')),
    reviewed_by     uuid REFERENCES users(id),
    reviewed_at     timestamptz,
    review_note     text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date >= start_date)
);

-- =====================================================================
-- 13. TRAINING
-- =====================================================================

CREATE TABLE courses (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title           text NOT NULL,
    skill_id        uuid REFERENCES skills(id),
    description     text,
    duration_hours  numeric(6,1),
    audience        text NOT NULL DEFAULT 'internal' CHECK (audience IN ('internal','client')),
    is_active       boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

CREATE TABLE training_batches (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    course_id       uuid NOT NULL REFERENCES courses(id),
    engagement_id   uuid REFERENCES engagements(id),
    trainer_id      uuid REFERENCES employees(id),
    start_date      date, end_date date,
    status          text NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming','active','completed','cancelled')),
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

CREATE TABLE training_enrollments (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id            uuid NOT NULL REFERENCES training_batches(id),
    employee_id         uuid NOT NULL REFERENCES employees(id),
    status              text NOT NULL DEFAULT 'enrolled' CHECK (status IN ('enrolled','in_progress','completed','dropped')),
    attendance_pct      numeric(5,2),
    assessment_score    numeric(6,2),
    completed_on        date,
    certificate_file_id uuid REFERENCES files(id),
    UNIQUE (batch_id, employee_id)
);

-- =====================================================================
-- 14. NOTIFICATIONS, ANNOUNCEMENTS, CALENDAR, REMINDERS
-- =====================================================================

CREATE TABLE notifications (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid NOT NULL REFERENCES users(id),
    type            text NOT NULL,            -- 'application_submitted','claim_submitted','invoice_overdue','payslip_published',...
    title           text NOT NULL,
    body            text,                     -- never contains salary / ID / bank data
    link_url        text,
    entity_type     text,
    entity_id       uuid,
    is_read         boolean NOT NULL DEFAULT false,
    read_at         timestamptz,
    emailed_at      timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_notifications_user_unread ON notifications(user_id, created_at DESC) WHERE NOT is_read;

CREATE TABLE notification_preferences (
    user_id         uuid NOT NULL REFERENCES users(id),
    type            text NOT NULL,
    in_app          boolean NOT NULL DEFAULT true,
    email           boolean NOT NULL DEFAULT true,
    PRIMARY KEY (user_id, type)
);

CREATE TABLE announcements (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title           text NOT NULL,
    body            text NOT NULL,
    audience        text NOT NULL DEFAULT 'all' CHECK (audience IN ('all','admins','employees')),
    published_at    timestamptz,
    expires_at      timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

-- Only manual entries (meetings etc.); other calendar items are derived from dates in their tables
CREATE TABLE calendar_events (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title           text NOT NULL,
    starts_at       timestamptz NOT NULL,
    ends_at         timestamptz,
    engagement_id   uuid REFERENCES engagements(id),
    client_id       uuid REFERENCES clients(id),
    location        text,
    notes           text,
    created_at timestamptz NOT NULL DEFAULT now(), created_by uuid REFERENCES users(id)
);

-- Makes the daily reminder job idempotent
CREATE TABLE reminder_log (
    reminder_key    text PRIMARY KEY,         -- 'invoice_overdue:<invoice_id>:2026-11-21'
    sent_at         timestamptz NOT NULL DEFAULT now()
);

-- =====================================================================
-- 15. AUDIT LOG (append-only)
-- =====================================================================

CREATE TABLE activity_logs (
    id              bigserial PRIMARY KEY,
    occurred_at     timestamptz NOT NULL DEFAULT now(),
    actor_user_id   uuid REFERENCES users(id),
    actor_name      text,                     -- snapshot
    ip              inet,
    request_id      text,
    module          text NOT NULL,            -- 'projects','finance','employees',...
    entity_type     text NOT NULL,
    entity_id       uuid,
    action          text NOT NULL,            -- create, update, delete, archive, approve, reject, issue, cancel, reverse, publish, view_sensitive, download, login
    old_values      jsonb,
    new_values      jsonb,
    reason          text,
    related_refs    jsonb                     -- {"transaction_id": "...", "invoice_no": "..."}
);
CREATE INDEX ix_activity_entity ON activity_logs(entity_type, entity_id, occurred_at DESC);
CREATE INDEX ix_activity_actor ON activity_logs(actor_user_id, occurred_at DESC);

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

-- =====================================================================
-- 16. REPORTING VIEWS (computed — never stored, so they can't drift)
-- =====================================================================

-- Phase status: pending / partial / received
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

-- =====================================================================
-- 17. SEED: number series
-- =====================================================================

-- Fynity format: FYN + type + fixed code 251128 + running serial that never resets.
--   FYNCL25112801 → Program #1,  FYNWS251128002 → Workshop #2 (existing workshop invoices use 3 digits)
INSERT INTO number_series (code, prefix, period_format, seq_width, description) VALUES
 ('INV_PROGRAM',  'FYNCL251128', '', 2, 'Invoice – Program'),
 ('INV_EVENT',    'FYNET251128', '', 2, 'Invoice – Event'),
 ('INV_WORKSHOP', 'FYNWS251128', '', 3, 'Invoice – Workshop'),
 ('INV_PROJECT',  'FYNPR251128', '', 2, 'Invoice – Project'),
 ('INV_OTHER',    'FYNOT251128', '', 2, 'Invoice – Other (no engagement)'),
 ('BILL',         'FYNBL251128', '', 3, 'Bill internal reference'),
 ('PAYSLIP',      'FYNPS251128', '', 3, 'Payslip'),
 ('RECEIPT',      'FYNRC251128', '', 3, 'Client receipt'),
 ('EXPENSE',      'FYNEX251128', '', 3, 'Expense / claim'),
 ('TXN',          'FYNTX251128', '', 4, 'Ledger transaction'),
 ('EMPLOYEE',     'FYN1128',     '', 2, 'Employee ID (existing: FYN112827)'),
 ('CLIENT',       'CLT',         '', 4, 'Client ID'),
 ('ENG_PROJECT',  'PR-',      '%y', 3, 'Project code'),
 ('ENG_WORKSHOP', 'WS-',      '%y', 3, 'Workshop code'),
 ('ENG_PROGRAM',  'CL-',      '%y', 3, 'Program code'),
 ('ENG_EVENT',    'ET-',      '%y', 3, 'Event code');

-- Continue numbering after imported legacy documents.
-- Run once after importing old invoices / employees (sets the counter to the highest serial in use):
--   INSERT INTO document_sequences (series_code, period_key, last_value)
--   SELECT i.series_code, '', max(substring(i.invoice_no FROM length(s.prefix) + 1)::int)
--   FROM invoices i JOIN number_series s ON s.code = i.series_code
--   WHERE i.source = 'imported' GROUP BY i.series_code
--   ON CONFLICT (series_code, period_key)
--   DO UPDATE SET last_value = GREATEST(document_sequences.last_value, EXCLUDED.last_value);

-- Payslip components used by the current Fynity payslip; more can be activated later.
INSERT INTO salary_components (code, name, kind, is_statutory, sort_order) VALUES
 ('SALARY',    'Salary',            'earning',   false, 10),
 ('BASIC',     'Basic',             'earning',   false, 11),
 ('HRA',       'HRA',               'earning',   false, 12),
 ('ALLOWANCE', 'Allowances',        'earning',   false, 13),
 ('INCENTIVE', 'Incentive',         'earning',   false, 14),
 ('BONUS',     'Bonus',             'earning',   false, 15),
 ('OTHER_EXP', 'Other Expenses',    'earning',   false, 19),   -- reimbursement paid via payroll: link the expense rows, don't pay twice
 ('TDS',       'TDS / Income Tax',  'deduction', true,  30),
 ('PT',        'Professional Tax',  'deduction', true,  31),
 ('PF',        'Provident Fund',    'deduction', true,  32),
 ('LOP',       'Loss of Pay',       'deduction', false, 33),
 ('ADVANCE',   'Advance Recovery',  'deduction', false, 34),
 ('OTHER_DED', 'Other Deductions',  'deduction', false, 39);
UPDATE salary_components SET is_active = false WHERE code IN ('BASIC','HRA','ALLOWANCE','PF','LOP','ADVANCE');
