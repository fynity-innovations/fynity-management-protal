"""Import every model so Base.metadata (and Alembic autogenerate) sees all tables."""
from app.models.agreements import Agreement
from app.models.auth import AuthToken, LoginHistory, User, UserSession
from app.models.billing import Bill, Invoice, InvoiceItem
from app.models.drive import DriveFile, DriveFolder
from app.models.students import Certificate, CertTemplate, RegForm, RegSubmission
from app.models.comms import (EmailLog, FeedbackForm, FeedbackQuestion, FeedbackResponse, MailAccount, MailRule,
                               FeedbackShare)
from app.models.clients import Client, ClientContact, ClientInteraction, Vendor
from app.models.engagements import (Engagement, EngagementMember, EngagementUpdate, PaymentPhase, WorkshopDetails,
                                    WorkshopSection, WorkshopSectionSkill)
from app.models.files import File, FileLink
from app.models.finance import (BankAccount, BankReconciliation, Expense, Receipt, ReceiptAllocation, Reimbursement,
                                ReimbursementItem, Transaction)
from app.models.payroll import (PayrollRun, Payslip, PayslipLine, SalaryComponent, SalaryStructure,
                                SalaryStructureLine)
from app.models.people import (Employee, EmployeeApplication, EmployeeBankAccount, EmployeeEducation,
                               EmployeeEmergencyContact, EmployeeExperience, EmployeeIdentity, EmployeeSkill,
                               EmploymentHistory, RegistrationInvite)
from app.models.settings import (CompanySettings, DocumentSequence, FinanceCategory, MasterOption, NumberSeries,
                                 Skill, TaxRate)
from app.models.system import (ActivityLog, Announcement, CalendarEvent, CalendarEventAttendee, CalendarEventGuest, Notification, NotificationPreference,
                               ReminderLog)
from app.models.training import Course, TrainingBatch, TrainingEnrollment
from app.models.work import (Attendance, AttendanceCorrection, AttendanceHistory, LeaveBalance, LeaveRequest, LeaveType, Task, TaskAssignee, TaskComment,
                              TaskUserAssignee)

__all__ = [name for name in dir() if name[0].isupper()]
