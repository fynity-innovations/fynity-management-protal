"""Render sample invoice / payslip / bill PDFs from the Jinja templates.

    python scripts/render_pdf_samples.py <out_dir>

Needs: jinja2, weasyprint (Linux libs: pango; fonts: fonts-crosextra-carlito, fonts-dejavu).
The context dicts below show the exact shape the PDF service must pass to each template.
"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from app.utils.money import amount_in_words, format_date, format_inr  # noqa: E402


def make_env() -> Environment:
    env = Environment(loader=FileSystemLoader(ROOT / "app" / "templates"),
                      autoescape=select_autoescape(["html"]))
    env.filters["inr"] = lambda v, d=2: format_inr(v, d)
    env.filters["words"] = amount_in_words
    env.filters["dmy"] = format_date
    env.filters["qty"] = lambda v: f"{D(str(v)).normalize():f}"
    return env


COMPANY = {
    "legal_name": "Fynity Innovations LLP",
    "display_name": "Fynity",
    "logo_url": None,                      # set from company_settings.logo_file_id
    "address_lines": ["12-965, 6th Line, Maddinagar, Chilakaluripet -",
                      "522616, Palnadu (Dist), Andhra Pradesh, India"],
    "emails": ["support@fynityinnovations.com", "fynityinnovations@gmail.com"],
    "phone": "+91 94932 07300",
    "website": "www.fynityinnovations.com",
    "pan": "AAKFF9544Q",
    "gstin": None,
    "signature_url": None,
    "signatory_name": "Syed Ruksana",
    "signatory_designation": "Director",
    "brand_logo_url": "file://" + str(ROOT / "app" / "static" / "img" / "fynity-logo.png"),
}
BANK = {"account_name": "Fynity Innovations LLP", "bank_name": "HDFC", "account_no": "50200117555070",
        "ifsc": "HDFC0002437", "branch": "Chilakaluripeta", "upi_id": None}

NO_TAX = dict(cgst_amount=0, sgst_amount=0, igst_amount=0, round_off=0, discount_amount=0)

WORKSHOP_INVOICE = {
    "invoice_no": "FYNWS251128002", "status": "issued", "layout": "workshop",
    "invoice_date": date(2026, 4, 2), "due_date": None, "reference_no": None,
    "bill_to": {"attention": "Accounts Department", "name": "Eswar College Of Engineering",
                "address_lines": ["Kesanapalli, Narasaraopet – 522601, Palnadu (Dist),", "Andhra Pradesh, India"]},
    "details": {"title": "Generative AI: From Fundamentals to Real-World Applications",
                "start_date": date(2026, 3, 2), "end_date": date(2026, 3, 7),
                "sections": [{"name": "AI", "students": 46}, {"name": "AIML", "students": 50}],
                "total_students": 96, "fee_per_student": D("200")},
    "subtotal": D("19200"), "taxable_amount": D("19200"), "total_amount": D("19200"), **NO_TAX,
}

PROGRAM_INVOICE = {
    "invoice_no": "FYNCL25112801", "status": "issued", "layout": "instalment",
    "invoice_date": date(2026, 9, 10), "due_date": date(2026, 9, 25), "reference_no": None,
    "bill_to": {"name": "Integrated Tribal Development Agency (ITDA), Paderu",
                "contact": "Aditya Varma, Project Officer", "address_lines": [],
                "email": None, "phone": None},
    "details": {"engagement_label": "Program", "engagement_title": "Aarohan AI Fellowship Program 2026, MERN",
                "domain": "MERN Stack development with AI", "total_cost": D("1100000"),
                "instalment_label": "First Instalment Payment", "instalment_pct": D("30")},
    "subtotal": D("330000"), "taxable_amount": D("330000"), "total_amount": D("330000"), **NO_TAX,
}

OTHER_INVOICE = {
    "invoice_no": None, "status": "draft", "layout": "itemized", "show_hsn": False,
    "invoice_date": date(2026, 11, 21), "due_date": date(2026, 12, 6), "reference_no": "PO-4471",
    "bill_to": {"name": "Sample Client Pvt Ltd", "contact": "Accounts Team",
                "address_lines": ["Guntur, Andhra Pradesh"], "email": "accounts@example.com"},
    "details": {},
    "line_items": [{"description": "Website maintenance – November 2026", "quantity": 1, "rate": D("12000"), "taxable_amount": D("12000")},
              {"description": "Cloud hosting (reimbursable)", "quantity": 3, "rate": D("1500"), "taxable_amount": D("4500")}],
    "subtotal": D("16500"), "taxable_amount": D("16500"), "total_amount": D("16500"), **NO_TAX,
    "terms": "Payment due within 15 days of invoice date.",
}

PAYSLIP = {
    "payslip_no": "FYNPS2609001", "period_start": date(2026, 9, 1), "payment_date": date(2026, 9, 18),
    "paid_days": None, "lop_days": 0,
    "employee_snapshot": {"name": "Sample Employee", "employee_code": "FYN112827",
                          "designation": "Trainee Software Engineer", "joining_date": date(2026, 8, 17),
                          "work_location": "YTC Chintapalli, Alluri Sitharama Raju Dist, Andhra Pradesh",
                          "bank_name": "Central Bank of India", "bank_account_display": "XXXXXX7180",
                          "pan_masked": None},
    "lines": [{"kind": "earning", "label": "Salary", "amount": D("15000")},
              {"kind": "earning", "label": "Other Expenses", "amount": D("0")},
              {"kind": "deduction", "label": "TDS / Income Tax", "amount": D("0")}],
    "gross_earnings": D("15000"), "total_deductions": D("0"), "net_pay": D("15000"),
}

BILL = {
    "bill_ref": "FYNBL251128001", "vendor_bill_no": "SV/2026/118", "status": "partially_paid",
    "bill_date": date(2026, 11, 14), "due_date": date(2026, 11, 30),
    "vendor": {"name": "Sri Venkateswara Travels", "address": "Narasaraopet, Andhra Pradesh",
               "phone": "+91 90000 00000", "gstin": None, "pan": None},
    "category_name": "Travel", "engagement": {"type": "workshop", "code": "WS-26014",
                                              "title": "Generative AI Workshop – Eswar College"},
    "description": "Trainer travel – Chilakaluripet ↔ Narasaraopet, 6 days (2 trainers)",
    "amount_before_tax": D("8400"), "tax_amount": D("0"), "tds_amount": D("0"), "total_amount": D("8400"),
    "paid_amount": D("5000"), "balance": D("3400"),
    "payments": [{"date": date(2026, 11, 15), "paid_from": "HDFC Current", "method": "UPI",
                  "reference_no": "UTR 4123 9981 22", "amount": D("5000")}],
    "notes": "Balance to be settled after workshop completion.",
    "created_by_name": "Roshan", "approved_by_name": "Eswar",
}


def main(out_dir: str) -> None:
    from weasyprint import HTML

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    env = make_env()
    jobs = [
        ("invoice_workshop", "pdf/invoice.html", {"invoice": WORKSHOP_INVOICE}),
        ("invoice_program", "pdf/invoice.html", {"invoice": PROGRAM_INVOICE}),
        ("invoice_itemized_draft", "pdf/invoice.html", {"invoice": OTHER_INVOICE}),
        ("payslip", "pdf/payslip.html", {"payslip": PAYSLIP}),
        ("bill", "pdf/bill.html", {"bill": BILL}),
    ]
    for name, tpl, ctx in jobs:
        html = env.get_template(tpl).render(company=COMPANY, bank=BANK, **ctx)
        HTML(string=html, base_url=str(ROOT)).write_pdf(out / f"{name}.pdf")
        print("wrote", out / f"{name}.pdf")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "build/pdf-samples")
