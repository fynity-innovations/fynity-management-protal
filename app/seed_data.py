"""Reference data loaded by `flask seed`. Edit here, re-run `flask seed` (existing rows are left untouched)."""
from datetime import date
from decimal import Decimal

# FYN + type + fixed code 251128 + running serial (never resets). seq_width = minimum digits.
NUMBER_SERIES = [
    ("INV_PROGRAM",  "FYNCL251128", "", 2, "Invoice – Program"),
    ("INV_EVENT",    "FYNET251128", "", 2, "Invoice – Event"),
    ("INV_WORKSHOP", "FYNWS251128", "", 3, "Invoice – Workshop"),
    ("INV_PROJECT",  "FYNPR251128", "", 2, "Invoice – Project"),
    ("INV_OTHER",    "FYNOT251128", "", 2, "Invoice – Other (no engagement)"),
    ("BILL",         "FYNBL251128", "", 3, "Bill internal reference"),
    ("PAYSLIP",      "FYNPS251128", "", 3, "Payslip"),
    ("RECEIPT",      "FYNRC251128", "", 3, "Client receipt"),
    ("EXPENSE",      "FYNEX251128", "", 3, "Expense / claim"),
    ("TXN",          "FYNTX251128", "", 4, "Ledger transaction"),
    ("EMPLOYEE",     "FYN1128",     "", 2, "Employee ID"),
    ("STUDENT_REG",  "FYN-",     "%y-", 4, "Student registration / certificate ID (FYN-26-2801, restarts at 2801 every year)"),          # FYN112801, FYN112802, ...
    ("CLIENT",       "CLT",         "", 4, "Client ID"),
    ("ENG_PROJECT",  "PR-",       "%y", 3, "Project code"),
    ("ENG_WORKSHOP", "WS-",       "%y", 3, "Workshop code"),
    ("ENG_PROGRAM",  "CL-",       "%y", 3, "Program code"),
    ("ENG_EVENT",    "ET-",       "%y", 3, "Event code"),
]

# Numbers already used before the portal (from the sample documents). Counters start after these.
# The legacy-invoice import will raise them further if needed.
KNOWN_USED_SERIALS = {
    "INV_WORKSHOP": 2,     # FYNWS251128002
    "INV_PROGRAM": 1,      # FYNCL25112801
}

SALARY_COMPONENTS = [
    # code, name, kind, statutory, sort, active
    ("SALARY",    "Salary",           "earning",   False, 10, True),
    ("BASIC",     "Basic",            "earning",   False, 11, False),
    ("HRA",       "HRA",              "earning",   False, 12, False),
    ("ALLOWANCE", "Allowances",       "earning",   False, 13, False),
    ("INCENTIVE", "Incentive",        "earning",   False, 14, True),
    ("BONUS",     "Bonus",            "earning",   False, 15, True),
    ("OTHER_EXP", "Other Expenses",   "earning",   False, 19, True),
    ("TDS",       "TDS / Income Tax", "deduction", True,  30, True),
    ("PT",        "Professional Tax", "deduction", True,  31, True),
    ("PF",        "Provident Fund",   "deduction", True,  32, False),
    ("LOP",       "Loss of Pay",      "deduction", False, 33, False),
    ("ADVANCE",   "Advance Recovery", "deduction", False, 34, False),
    ("OTHER_DED", "Other Deductions", "deduction", False, 39, True),
]

# direction, code, name, is_operating (counts toward operating revenue / expense), parent code
# Expense categories sit under two main groups: exp_project (project-related) and exp_business (other business).
FINANCE_CATEGORIES = [
    ("credit", "project_payment",      "Project Payment",          True, None),
    ("credit", "workshop_payment",     "Workshop Payment",         True, None),
    ("credit", "program_payment",      "Program Payment",          True, None),
    ("credit", "event_payment",        "Event Payment",            True, None),
    ("credit", "other_income",         "Other Business Income",    True, None),
    ("credit", "founder_contribution", "Founder Contribution",     False, None),
    ("credit", "refund",               "Refund Received",          False, None),
    ("debit",  "exp_project",          "Project-related expenses", True, None),
    ("debit",  "exp_business",         "Other business expenses",  True, None),
    ("debit",  "project_expense",      "Project expenses",         True, "exp_project"),
    ("debit",  "workshop_expense",     "Workshop expenses",        True, "exp_project"),
    ("debit",  "program_expense",      "Program expenses",         True, "exp_project"),
    ("debit",  "event_expense",        "Event expenses",           True, "exp_project"),
    ("debit",  "employee_gifts",       "Employee gifts",           True, "exp_business"),
    ("debit",  "equipment",            "Laptop & equipment purchases", True, "exp_business"),
    ("debit",  "office",               "Office expenses",          True, "exp_business"),
    ("debit",  "other_expense",        "General Fynity expenses",  True, "exp_business"),
    ("debit",  "travel",               "Travel",                   True, "exp_business"),
    ("debit",  "food_accommodation",   "Food & Accommodation",     True, "exp_business"),
    ("debit",  "software",             "Software & Subscriptions", True, "exp_business"),
    ("debit",  "marketing",            "Marketing",                True, "exp_business"),
    ("debit",  "bank_charges",         "Bank Charges",             True, "exp_business"),
    ("debit",  "trainer_payment",      "Trainer Payments",         True, "exp_business"),
    ("debit",  "salary",               "Salaries",                 True, None),
    ("debit",  "taxes",                "Taxes Paid (TDS / GST)",   False, None),
    ("debit",  "reimbursement",        "Reimbursement Payout",     False, None),  # cost already counted on the expense
    ("debit",  "founder_drawing",      "Founder Drawings",         False, None),
]

MASTER_OPTIONS = {
    "payment_method": ["Bank Transfer (NEFT/RTGS/IMPS)", "UPI", "Cheque", "Cash", "Card"],
    "designation": ["Founder", "Trainee Software Engineer", "Software Engineer", "Senior Software Engineer",
                    "Trainer", "Senior Trainer", "Project Manager", "Business Development", "Intern"],
    "department": ["Management", "Engineering", "Training", "Operations", "Sales & Marketing"],
    "engagement_category": ["Software Development", "Training", "Fellowship", "Hackathon", "Seminar",
                            "Government Project", "Consulting"],
}

TAX_RATES = [("Exempt / Not registered", Decimal("0"), True), ("GST 18%", Decimal("18"), False)]

SKILLS = [("Python", "Programming"), ("Java", "Programming"), ("MERN Stack", "Web"), ("Full Stack Development", "Web"),
          ("AI", "AI & Data"), ("Generative AI", "AI & Data"), ("ML", "AI & Data"), ("Data Science", "AI & Data"),
          ("SQL", "Data"), ("Power BI", "Data"), ("Cloud Computing", "Cloud")]

LEAVE_TYPES = [("CL", "Casual Leave", Decimal("12"), True), ("SL", "Sick Leave", Decimal("6"), True),
               ("LOP", "Loss of Pay", None, False)]

# From the current invoice template. Editable later in Settings.
COMPANY = dict(
    legal_name="Fynity Innovations LLP",
    display_name="Fynity",
    address_line1="12-965, 6th Line, Maddinagar",
    address_line2="Chilakaluripet",
    city="Palnadu (Dist)",
    state="Andhra Pradesh",
    state_code="37",
    pincode="522616",
    email="support@fynityinnovations.com",
    secondary_email="fynityinnovations@gmail.com",
    phone="+91 94932 07300",
    website="www.fynityinnovations.com",
    pan="AAKFF9544Q",
    fy_start_month=4,
    invoice_footer="This is a system-generated invoice and does not require a physical signature.",
)

BANK_ACCOUNT = dict(
    name="HDFC Current",
    kind="bank",
    bank_name="HDFC",
    branch="Chilakaluripeta",
    account_no="50200117555070",
    ifsc="HDFC0002437",
    opening_balance=Decimal("0"),          # set the real opening balance in Settings → Bank accounts
    opening_date=date(2025, 4, 1),
    show_on_invoice=True,
)
