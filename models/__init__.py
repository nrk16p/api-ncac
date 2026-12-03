from .user_model import User, Position, Department, Division, Path, Site, PositionLevel ,Client
from .master_model import MasterDriver, MasterCause, DriverRole, Vehicle
from .location_model import Province, District, SubDistrict, Location
from .case_report_model import (
    CaseReport,
    CaseProduct,
    CaseReportInvestigate,
    CaseReportCorrectiveAction,
    CaseReportDoc,
)
from .accident_case_model import AccidentCase, AccidentCaseDoc, AccidentCaseDamageItem
from .accident_case_investigate_model import (
    AccidentCaseInvestigate,
    AccidentCaseInvestigateWhy,
    AccidentCaseInvestigateRootCause,
    AccidentCaseInvestigateMeasure,
    AccidentCaseInvestigateInvestigator,
)
from .drivingdistance_model import DrivingDistance

# complaint_master ต้องอยู่ใน metadata ตอน main.py เรียก Base.metadata.create_all()
# (บรรทัดนั้นรันก่อน import routes ตารางที่รู้จักผ่าน routes อย่างเดียวจึงไม่ถูกสร้าง)
from .complaint_master import ComplaintMaster

# Finance — เบิกเงิน Advance (ต้องอยู่ใน metadata ก่อน main.py เรียก create_all)
from .finance_model import FinAccount, FinAdvance, FinAdvanceLog

# Access Review — ทบทวนสิทธิ์ผู้ใช้ (ต้องอยู่ใน metadata ก่อน main.py เรียก create_all)
from .access_review_model import (
    ArSystem, ArRole, ArRoleItem, ArUserRole, ArCycle, ArReview, ArReviewLine, ArReviewLineItem, ArReviewApprover,
)

# จองวันลา — ช่วงเปิดรับจอง (ต้องอยู่ใน metadata ก่อน main.py เรียก create_all)
from .leave_booking.system_schedule import LeaveSystemSchedule
