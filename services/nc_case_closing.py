"""
ปิดเคส NC อัตโนมัติ เมื่อข้อมูลครบตามเกณฑ์

เดิม FE (ACNC NCForm) ส่ง casestatus: "Completed" มากับ payload หน้าสอบสวน แต่ schema
ของ /case-report-investigate ไม่มีฟิลด์นี้ ค่าจึงถูกทิ้งเงียบๆ → เคสที่กรอกครบจากหน้าสอบสวน
ค้าง Pending จนกว่าจะมีคนไปกด "อัปเดต" หน้าแจ้งเหตุอีกรอบ
จึงย้ายการตัดสินมาไว้ที่ backend ที่เดียว แล้วเรียกหลังบันทึกทั้งหน้าแจ้งเหตุและหน้าสอบสวน

เกณฑ์ต้องตรงกับ getInspectionRules() ใน ACNC components/NCForm.tsx และ lib/caseFollowup.ts
"""

CLOSED_STATUS = "Completed"
# สถานะที่ไม่แตะ — ปิดไปแล้ว (รวมค่าเก่า "Completed Investigate") หรือถูกยกเลิก
_SKIP_STATUSES = {CLOSED_STATUS, "Completed Investigate", "Voided"}


def _filled(value) -> bool:
    return value is not None and str(value).strip() != ""


def nc_case_is_complete(case_report) -> bool:
    if not case_report.actual_price or float(case_report.actual_price) == 0:
        return False

    inv = case_report.investigation
    if inv is None:
        return False
    if not _filled(inv.root_cause) or not _filled(inv.root_cause_analysis):
        return False
    # มาตรการว่างทั้งหมดถือว่าผ่าน (ตรงกับ FE) แต่ถ้ามีต้องระบุวันวางแผนและวันเสร็จครบทุกข้อ
    for action in inv.corrective_actions:
        if not action.plan_date or not action.action_completed_date:
            return False
    if not _filled(inv.claim_type):
        return False
    claim_values = (
        inv.insurance_claim,
        inv.product_resellable,
        inv.remaining_damage_cost,
        inv.driver_cost,
        inv.company_cost,
    )
    return any((v or 0) > 0 for v in claim_values)


def auto_close_nc_case(db, case_report) -> bool:
    """
    เรียกหลัง commit ข้อมูลรอบนั้นแล้ว — เปลี่ยนเป็น Completed ถ้าข้อมูลครบ
    (ไม่ commit ให้ ผู้เรียก commit เอง) คืน True ถ้าเปลี่ยนสถานะ
    """
    if case_report is None:
        return False
    db.refresh(case_report)
    if case_report.casestatus in _SKIP_STATUSES or not nc_case_is_complete(case_report):
        return False
    case_report.casestatus = CLOSED_STATUS
    return True
