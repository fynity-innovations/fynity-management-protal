"""Sidebar menus (PRD §4). Items without an endpoint show a "Step N" badge until that module is built."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NavItem:
    label: str
    endpoint: str | None = None      # None → not built yet
    step: int | None = None          # build step that delivers it
    icon: str = "dot"
    match: tuple[str, ...] = ()       # endpoint prefixes that mark this item active

    def is_active(self, endpoint: str) -> bool:
        return any(endpoint.startswith(m) for m in self.match)


ADMIN_NAV: list[tuple[str, list[NavItem]]] = [
    ("Overview", [
        NavItem("Dashboard", "dashboard.index", icon="home", match=("dashboard.",)),
        NavItem("Calendar", "calendar.index", icon="calendar", match=("calendar.",)),
        NavItem("Notifications", "notifications.index", icon="bell", match=("notifications.",)),
        NavItem("Mail", "mail.index", icon="mail", match=("mail.",)),
        NavItem("Drive", "drive.index", icon="folder", match=("drive.",)),
    ]),
    ("Operations", [
        NavItem("Projects", "projects.index", icon="briefcase", match=("projects.",)),
        NavItem("Workshops", "workshops.index", icon="presentation", match=("workshops.",)),
        NavItem("Programs & Events", "programs.index", icon="calendar", match=("programs.", "events.")),
        NavItem("Clients", "clients.index", icon="building",
                match=("clients.index", "clients.form", "clients.detail", "clients.contact", "clients.archive",
                       "clients.add_interaction", "clients.remove_contact")),
        NavItem("Agreements", "agreements.index", icon="file", match=("agreements.",)),
        NavItem("Students & Certificates", "students.index", icon="award", match=("students.",)),
        NavItem("Feedback", "feedback.index", icon="star", match=("feedback.",)),
        NavItem("My tasks", "tasks.my", icon="check", match=("tasks.my",)),
        NavItem("All tasks", "tasks.index", icon="check", match=("tasks.index", "tasks.detail", "tasks.archive",
                                                                  "tasks.announcements")),
    ]),
    ("Finance", [
        NavItem("Transactions", "finance.index", icon="ledger", match=("finance.",)),
        NavItem("Invoices", "invoices.index", icon="file", match=("invoices.",)),
        NavItem("Vendors", "clients.vendors", icon="truck", match=("clients.vendor",)),
        NavItem("Expenses & Bills", "expenses.index", icon="receipt", match=("expenses.",)),
        NavItem("Payroll", "payroll.index", icon="wallet", match=("payroll.",)),
        NavItem("Reports", "reports.index", icon="chart", match=("reports.",)),
    ]),
    ("People", [
        NavItem("Employees", "employees.index", icon="users", match=("employees.",)),
        NavItem("Attendance & Working days", "attendance.index", icon="clock", match=("attendance.",)),
    ]),
    ("Admin", [
        NavItem("Users & Access", "settings.users", icon="shield",
                match=("settings.users", "settings.edit_user", "settings.send_link", "settings.deactivate",
                       "settings.reactivate")),
        NavItem("Activity Log", "settings.activity", icon="history", match=("settings.activity",)),
        NavItem("Settings", "settings.company", icon="cog",
                match=("settings.company", "settings.bank", "settings.lists", "settings.numbering",
                       "settings.mail_account", "settings.mail_rules")),
    ]),
]

EMPLOYEE_NAV: list[tuple[str, list[NavItem]]] = [
    ("My Work", [
        NavItem("Home", "me.index", icon="home", match=("me.index",)),
        NavItem("My work & payments", "me.work_details", icon="briefcase", match=("me.work_details",)),
        NavItem("Working days & leave", "me.attendance", icon="clock", match=("me.attendance",)),
        NavItem("My tasks", "me.tasks", icon="check", match=("me.tasks",)),
        NavItem("My calendar", "me.my_calendar", icon="calendar", match=("me.my_calendar",)),
        NavItem("My profile", "me.profile", icon="user", match=("me.profile",)),
        NavItem("My feedback", "me.my_feedback", icon="star", match=("me.my_feedback",)),
        NavItem("My drive", "drive.index", icon="folder", match=("drive.",)),
        NavItem("Notifications", "notifications.index", icon="bell", match=("notifications.",)),
    ]),
    ("Me", [
        NavItem("My payslips", "me.payslips", icon="wallet", match=("me.payslip",)),
        NavItem("Expense claims", "me.claims", icon="receipt", match=("me.claims",)),
    ]),
]


def nav_for(user) -> list[tuple[str, list[NavItem]]]:
    return ADMIN_NAV if user.is_authenticated and user.role == "admin" else EMPLOYEE_NAV
