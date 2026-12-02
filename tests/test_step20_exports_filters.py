"""Full-detail Excel / CSV downloads and the payslip filters."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.extensions import db
from tests.test_step9_changes import admin  # noqa: F401  (fixture)

EXPORTS = {
    "/employees/": ["Employee ID", "PAN", "Aadhaar", "IFSC", "Monthly gross salary", "Emergency phone"],
    "/transactions/": ["Txn no.", "Money in", "Money out", "Category group", "Vendor GSTIN", "Reference (UTR / cheque)"],
    "/invoices/": ["Invoice no.", "Taxable value", "GST %", "CGST", "SGST", "IGST", "Balance due"],
    "/expenses/": ["Expense no.", "Category group", "Paid from", "Vendor GSTIN", "Claim status"],
    "/payroll/payslips": ["Payslip no.", "PAN", "Gross earnings", "Total deductions", "Net pay"],
    "/students/export": ["Reg. ID", "Student name", "Certificate no.", "Certificate emailed"],
}


@pytest.mark.parametrize("url", list(EXPORTS))
def test_every_export_has_all_columns_in_both_formats(app, admin, url):
    from openpyxl import load_workbook
    from app.models import ActivityLog
    sep = "&" if "?" in url else "?"
    csv_ = admin.get(f"{url}{sep}export=csv")
    assert csv_.status_code == 200 and csv_.mimetype == "text/csv"
    assert "attachment;" in csv_.headers["Content-Disposition"]
    header = csv_.data.decode("utf-8-sig").splitlines()[0]
    for col in EXPORTS[url]:
        assert col in header, (url, col)
    xlsx = admin.get(f"{url}{sep}export=xlsx")
    assert xlsx.status_code == 200 and xlsx.mimetype.endswith("spreadsheetml.sheet")
    ws = load_workbook(io.BytesIO(xlsx.data)).active
    assert [c.value for c in ws[1]][:len(header.split(","))][0] == header.split(",")[0]
    assert ws.freeze_panes == "A2"
    with app.app_context():
        assert db.session.scalars(select(ActivityLog).where(ActivityLog.action == "export")
                                  .order_by(ActivityLog.occurred_at.desc())).first().new_values["format"] == "xlsx"


def test_exports_are_admin_only(app):
    from tests.conftest import login, make_user
    _, email = make_user(app, email="exporter@example.com")
    c = app.test_client()
    login(c, email)
    for url in EXPORTS:
        sep = "&" if "?" in url else "?"
        assert c.get(f"{url}{sep}export=csv").status_code in (302, 403), url


def test_payslip_filters_never_crash_and_offer_download(app, admin):
    page = admin.get("/payroll/payslips").data.decode()
    assert "All payslips" in page and "Excel (all details)" in page and 'type="month"' in page
    for qs in ("month=2026-11", "year=2026", "month=bad&year=x&employee=nope&status=zzz", "q=FYN", "status=paid"):
        assert admin.get(f"/payroll/payslips?{qs}").status_code == 200, qs
    assert b"All payslips" in admin.get("/payroll/").data


def test_download_menu_keeps_the_filters(app, admin):
    import html
    import re
    page = html.unescape(admin.get("/transactions/?direction=credit&q=abc").data.decode())
    link = re.search(r'href="([^"]*export=xlsx[^"]*)"', page).group(1)
    assert "direction=credit" in link and "q=abc" in link
