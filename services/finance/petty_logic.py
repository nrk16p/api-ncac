"""กฎล้วนของเบิกเงินสดย่อย — ไม่มี DB ไม่มี FastAPI (เทสต์ได้โดยไม่ต้องต่อฐาน)

หัวหน้าของผู้ขอเบิกอนุมัติ → เจ้าของเงินสดอนุมัติพร้อมโอน (flow v3 30/10/2026)
"""
from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Mapping, Optional

PENDING_HEAD = "PENDING_HEAD"  # หัวหน้าของผู้ขอเบิกอนุมัติก่อนโอน (ผู้ใช้สั่ง 30/10/2026)
PENDING_APPROVAL = "PENDING_APPROVAL"
# ค่าเดินทางยอดสูง (spec exec_approval · Bew 14/12/2026): ผู้จัดการฝ่าย → ผู้บริหารสายงาน แทนขั้นหัวหน้า (ดู petty_exec)
PENDING_DIV_MGR = "PENDING_DIV_MGR"
PENDING_PATH_EXEC = "PENDING_PATH_EXEC"
EXEC_STATUSES = (PENDING_DIV_MGR, PENDING_PATH_EXEC)
RETURNED = "RETURNED"
APPROVED = "APPROVED"
CLEAR_PENDING = "CLEAR_PENDING"
AWAITING_REVIEW = "AWAITING_REVIEW"
SENT_BACK = "SENT_BACK"
REVIEWED = "REVIEWED"
CLOSED = "CLOSED"
# ผู้เปิดใบยกเลิกเอง ได้เฉพาะใบที่ถูกตีกลับมาอยู่กับเขา (ผู้ใช้สั่ง 4/12/2026) — ยังไม่จ่ายเงิน จบใบ ไม่นับซ้ำ/ยอดเดือน
CANCELLED = "CANCELLED"
TRANSFERRED = "TRANSFERRED"  # flow เดิม (โอนแยกขั้น) — เลิกใช้ 29/10/2026 เก็บไว้ให้ป้ายของ log เก่าอ่านออก

def bkk_today() -> date:
    """วันนี้ตามเวลาไทย — ใช้ตัดสินว่าวันที่ในรายการเป็นอนาคตหรือไม่ (ไม่ใช้ UTC ที่ช้ากว่า 7 ชม.)"""
    return datetime.now(ZoneInfo("Asia/Bangkok")).date()


# flow v2 (ผู้ใช้สั่ง 29/10/2026): เจ้าของเงินสดอนุมัติพร้อมจ่าย → ส่งเคลียร์เป็นรอบ → หัวหน้าอนุมัติเคลียร์
# flow v3 (ผู้ใช้สั่ง 30/10/2026): เพิ่มหัวหน้าของผู้ขอเบิกอนุมัติก่อน เจ้าของเงินสดถึงโอนได้
# → บัญชีตรวจ (ผ่าน → ตั้งเบิก/ทำจ่ายทั้งรอบ → ปิด · ไม่ผ่าน → ตีกลับเจ้าหน้าที่ แก้แล้วส่งตรงกลับบัญชี)
STATUSES = (PENDING_HEAD, PENDING_DIV_MGR, PENDING_PATH_EXEC, PENDING_APPROVAL, RETURNED, APPROVED, CLEAR_PENDING, AWAITING_REVIEW, SENT_BACK, REVIEWED, CLOSED,
            CANCELLED)
# ใบที่ไม่นับเป็นค่าใช้จ่ายจริง (เช็กซ้ำ ยอดต่อเดือน ลำดับใบชั่ง)
NOT_COUNTED = (RETURNED, CANCELLED)
# ใบที่ยังไม่ผ่านหัวหน้า/ผู้บริหาร — ด่านซ้ำตอนอนุมัติไม่นับ (ใบที่อนุมัติก่อนได้ไป ใบที่ตามมาโดนบล็อก)
NOT_HEAD_PASSED = (PENDING_HEAD, *EXEC_STATUSES)

# ผู้ดูแลทั้งองค์กร (ผู้ใช้สั่ง 9/12/2026): เห็นใบทุกคนทุกแผนก + ยกเลิกใบที่ยังไม่จ่ายเงินได้
# FE ต้องตรงกับ PETTY_ORG_ADMIN_IDS ใน menaIT lib/finance/petty-access.ts
ORG_ADMIN_IDS = frozenset({"680043", "680103", "670108"})
# ทำจ่ายรอบเงินสดย่อย (เลขที่ทำจ่าย วันที่โอน สลิป) ได้เหมือนการเงินสายจ่าย แม้อยู่แผนกบัญชี (ผู้ใช้สั่ง 21/12/2026)
# เฉพาะเงินสดย่อย ไม่ใช่ Advance · FE ต้องตรงกับ PETTY_PAY_IDS ใน menaIT lib/finance/petty-access.ts
PAY_EMPLOYEE_IDS = frozenset({"680103"})
# ยังไม่จ่ายเงิน = ยกเลิกได้ไม่กระทบยอดเงินสด · อนุมัติจ่ายแล้วต้องเคลียร์ตามรอบ ยกเลิกไม่ได้
ORG_CANCELLABLE = (PENDING_HEAD, PENDING_DIV_MGR, PENDING_PATH_EXEC, PENDING_APPROVAL, RETURNED, SENT_BACK)
# บัญชีตรวจไม่ผ่าน (SENT_BACK) ยกเลิกได้ ถือว่ายังไม่ได้ทำจ่าย (ผู้ใช้สั่ง 22/12/2026) — ใบหลุดจากรอบ ยอดคืนกองทุน
# ผู้เปิดใบ หรือคนแผนกเดียวกัน (22/12/2026 ตรงกับ DEPT_FIXABLE) ยกเลิกได้เฉพาะใบที่อยู่กับแผนก: ตีกลับ หรือบัญชีส่งกลับ
OWNER_CANCELLABLE = (RETURNED, SENT_BACK)
# ใบตีกลับ/บัญชีส่งกลับ คนแผนกเดียวกับผู้เปิดใบแก้และส่งแทนกันได้ (ผู้ใช้สั่ง 16/12/2026) · ยกเลิกแทนกันได้ด้วย (22/12/2026)
DEPT_FIXABLE = (RETURNED, SENT_BACK)


def paid_blocks_cancel(claim) -> bool:
    """จ่ายเงินไปแล้ว ยกเลิกไม่ได้ — ยกเว้นใบที่บัญชีส่งกลับ และใบที่ตีกลับผู้ขอเบิกโดยไม่ได้อยู่ในรอบ
    (หัวหน้าไม่อนุมัติเคลียร์ เจ้าของเงินสดตีกลับต่อ · ผู้ใช้สั่ง 22/12/2026) · เงินจริงเจ้าของเงินสดตามคืนเอง"""
    if claim.approved_at is None or claim.status == SENT_BACK:
        return False
    return not (claim.status == RETURNED and claim.batch_id is None)


def is_org_admin(employee_id) -> bool:
    return str(employee_id or "").strip() in ORG_ADMIN_IDS


# ผู้ถือร่วม: ทำได้ทุกอย่างที่เจ้าของเงินสดทำในกองนั้น (เห็นใบ/รอบ อนุมัติจ่าย แนบสลิป ส่งเคลียร์ ดูเลขบัญชี)
# วงเงิน ยอดค้าง ระดับผู้อนุมัติเคลียร์ และอีเมล ยังผูกกับ holder_employee_id คนเดียวตามเดิม
# key = (branch_code, division_code) แบบ CLEAR_APPROVER_OVERRIDES · FE ต้องตรงกับ PETTY_CO_HOLDERS ใน menaIT lib/finance/petty-access.ts
CO_HOLDERS = {
    ("02", "A04"): frozenset({"690662"}),  # บัญชี สระบุรี — จัดการแทนพี่ปู 600181 (ผู้ใช้สั่ง 14/12/2026)
}


def co_holder_keys(employee_id) -> list:
    eid = str(employee_id or "").strip()
    return [k for k, ids in CO_HOLDERS.items() if eid and eid in ids]


def is_co_holder(branch_code, division_code, employee_id) -> bool:
    return (str(branch_code), str(division_code)) in co_holder_keys(employee_id)


def is_fund_holder(fund, employee_id) -> bool:
    """เจ้าของเงินสดของกอง หรือผู้ถือร่วมของกองนั้น"""
    eid = str(employee_id or "").strip()
    if fund is None or not eid:
        return False
    return eid == str(fund.holder_employee_id) or is_co_holder(fund.branch_code, fund.division_code, eid)

STATUS_LABELS = {
    PENDING_HEAD: "รอหัวหน้าอนุมัติ",
    PENDING_DIV_MGR: "รอผู้จัดการฝ่ายอนุมัติ",
    PENDING_PATH_EXEC: "รอผู้บริหารสายงานอนุมัติ",
    PENDING_APPROVAL: "รอเจ้าของเงินสดอนุมัติ",
    RETURNED: "ตีกลับผู้เบิก",
    APPROVED: "อนุมัติจ่ายแล้ว รอส่งเคลียร์",
    CLEAR_PENDING: "รอหัวหน้าอนุมัติเคลียร์",
    AWAITING_REVIEW: "รอบัญชีตรวจ",
    SENT_BACK: "บัญชีตีกลับ รอแก้ไข",
    REVIEWED: "บัญชีตรวจผ่าน รอตั้งเบิก",
    CLOSED: "ปิดแล้ว",
    CANCELLED: "ยกเลิกแล้ว",
    TRANSFERRED: "โอนแล้ว (ขั้นตอนเดิม)",
}

ALLOWED = {
    PENDING_HEAD: (PENDING_APPROVAL, RETURNED, CANCELLED),  # ยกเลิกได้โดยผู้ดูแลทั้งองค์กร (ORG_ADMIN_IDS)
    PENDING_DIV_MGR: (PENDING_PATH_EXEC, PENDING_APPROVAL, RETURNED, CANCELLED),  # ไม่มีผู้บริหารสายงาน → เจ้าของเงินสด
    PENDING_PATH_EXEC: (PENDING_APPROVAL, RETURNED, CANCELLED),
    PENDING_APPROVAL: (APPROVED, RETURNED, CANCELLED),
    RETURNED: (PENDING_HEAD, PENDING_DIV_MGR, PENDING_PATH_EXEC, PENDING_APPROVAL, CANCELLED),  # ส่งใหม่: TOA ให้เจ้าของเงินสดอนุมัติเองได้ → ข้ามหัวหน้า · หรือผู้เปิดยกเลิก
    # RETURNED = เจ้าของเงินสดตีกลับผู้ขอเบิกหลังจ่าย เช่น หัวหน้าไม่อนุมัติเคลียร์ (ผู้ใช้สั่ง 22/12/2026)
    APPROVED: (CLEAR_PENDING, RETURNED),  # ใบที่อนุมัติใหม่หลังแก้ยอดกลับเข้ารอบเดิมผ่าน petty_repo.rejoin_round เท่านั้น
    CLEAR_PENDING: (AWAITING_REVIEW, APPROVED),  # หัวหน้าไม่อนุมัติ → กลับไปให้เจ้าของเงินสดจัดรอบใหม่
    AWAITING_REVIEW: (REVIEWED, SENT_BACK),
    # บัญชีส่งกลับ: ยอดเท่าเดิม → ส่งตรงกลับบัญชี · ยอดเปลี่ยน → อนุมัติใหม่ตาม TOA ก่อน (ผู้ใช้สั่ง 21/12/2026)
    SENT_BACK: (AWAITING_REVIEW, PENDING_HEAD, PENDING_DIV_MGR, PENDING_PATH_EXEC, PENDING_APPROVAL, CANCELLED),
    REVIEWED: (CLOSED,),
    CLOSED: (),
    CANCELLED: (),
}

# ---- รอบส่งเคลียร์ (fin_petty_batches) — ชุดใบของกองทุนเดียว พร้อมใบปะหน้า ----
BATCH_CLEAR_PENDING = "CLEAR_PENDING"
BATCH_CLEAR_REJECTED = "CLEAR_REJECTED"
BATCH_AWAITING_REVIEW = "AWAITING_REVIEW"
BATCH_REVIEWED = "REVIEWED"
BATCH_VOUCHERED = "VOUCHERED"
BATCH_CLOSED = "CLOSED"
# ทุกใบในรอบถูกยกเลิกระหว่างบัญชีตรวจ (22/12/2026) — ไม่ใช่หัวหน้าไม่อนุมัติ · คนกด/เวลา = closed_by/at, เหตุผล = clear_reject_reason
BATCH_CANCELLED = "CANCELLED"

BATCH_STATUSES = (BATCH_CLEAR_PENDING, BATCH_CLEAR_REJECTED, BATCH_AWAITING_REVIEW, BATCH_REVIEWED,
                  BATCH_VOUCHERED, BATCH_CLOSED, BATCH_CANCELLED)

BATCH_STATUS_LABELS = {
    BATCH_CLEAR_PENDING: "รอหัวหน้าอนุมัติเคลียร์",
    BATCH_CLEAR_REJECTED: "หัวหน้าไม่อนุมัติ",
    BATCH_AWAITING_REVIEW: "รอบัญชีตรวจ",
    BATCH_REVIEWED: "ตรวจผ่าน รอตั้งเบิก",
    BATCH_VOUCHERED: "ตั้งเบิกแล้ว รอทำจ่าย",
    BATCH_CLOSED: "จ่ายแล้ว ปิดรอบ",
    BATCH_CANCELLED: "ยกเลิกทุกใบ",
}

BATCH_ALLOWED = {
    BATCH_CLEAR_PENDING: (BATCH_AWAITING_REVIEW, BATCH_CLEAR_REJECTED),
    BATCH_CLEAR_REJECTED: (),
    BATCH_AWAITING_REVIEW: (BATCH_REVIEWED, BATCH_CANCELLED),
    BATCH_REVIEWED: (BATCH_VOUCHERED,),
    BATCH_VOUCHERED: (BATCH_CLOSED,),
    BATCH_CLOSED: (),
    BATCH_CANCELLED: (),
}

# เลขเอกสารของรอบที่เช็กซ้ำได้ (เตือนอย่างเดียว เหมือน Advance)
ROUND_DOC_NO_FIELDS = ("voucher_no", "pay_doc_no")

# แก้เลขเอกสารที่พิมพ์ผิดได้หลังตั้งเบิก (แบบปุ่มแก้ไขเลขเอกสารของ Advance) · เลขที่ทำจ่ายแก้ได้เมื่อจ่ายแล้ว
ROUND_DOC_LABELS = {"voucher_no": "เลขที่ตั้งเบิก", "voucher_date": "วันที่ตั้งเบิก", "pay_doc_no": "เลขที่ทำจ่าย"}
EDITABLE_DOC_FIELDS = {
    BATCH_VOUCHERED: ("voucher_no", "voucher_date"),
    BATCH_CLOSED: ("voucher_no", "voucher_date", "pay_doc_no"),
}


def doc_number_changes(status: str, current: Mapping, wanted: Mapping) -> dict:
    """{ช่อง: (ค่าเดิม, ค่าใหม่)} เฉพาะช่องที่เปลี่ยนจริง · ช่องว่างที่ส่งมาซ้ำค่าเดิมไม่นับ (หน้าเว็บส่งทุกช่องได้)"""
    allowed = EDITABLE_DOC_FIELDS.get(status)
    if allowed is None:
        label = BATCH_STATUS_LABELS.get(status, status)
        raise PettyRuleError(f"แก้เลขเอกสารได้หลังตั้งเบิกแล้วเท่านั้น รอบนี้สถานะ {label}", 409)
    diffs = {k: (current.get(k), v) for k, v in wanted.items() if current.get(k) != v}
    if any(k not in allowed for k in diffs):
        raise PettyRuleError("รอบนี้ยังไม่ได้จ่ายเงิน ยังไม่มีเลขที่ทำจ่ายให้แก้", 409)
    return diffs


def _doc_text(value) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    return str(value)


ROUND_LOG_LABELS = {
    "SUBMIT_ROUND": "ส่งเคลียร์",
    "CLEAR_APPROVE": "อนุมัติเคลียร์",
    "CLEAR_REJECT": "ไม่อนุมัติรอบ",
    "CANCEL_ROUND": "ยกเลิกทุกใบในรอบ",
    "VOUCHER": "ตั้งเบิก",
    "EDIT_DOC_NUMBERS": "แก้เลขเอกสาร",
    "PAY": "จ่ายเงิน",
    "CLOSE": "ปิดรอบ",
}


def _joined(*pairs) -> Optional[str]:
    text = " · ".join(f"{label} {_doc_text(value)}" for label, value in pairs if value not in (None, ""))
    return text or None


def _as_date(value):
    """ค่าวันที่ที่เก็บใน log เป็นสตริง ISO ("2026-10-29") — แปลงกลับเป็น date ให้แสดงแบบ 29/10/2026"""
    if value in (None, "", "None"):
        return None
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return value
    return value


_DATE_KEYS = ("voucher_date", "pay_date")


def saved_doc_values(voucher_changes: Optional[Mapping], pay_changes: Optional[Mapping],
                     edit_changes: Iterable[Mapping]) -> dict:
    """เลขเอกสารของรอบตามที่บันทึกตอนตั้งเบิก/จ่ายจริง — ปุ่มแก้เลขเอกสารเปลี่ยนค่าบนรอบได้ทีหลัง

    ลำดับที่เชื่อ: log VOUCHER / PAY_CLOSE ของใบ (เก็บค่า ณ ตอนนั้น) → ค่าเดิมของการแก้ครั้งแรกของช่องนั้น
    ช่องที่ไม่อยู่ในผลลัพธ์ = ใช้ค่าบนรอบได้เลย (ไม่เคยแก้)"""
    out: dict = {}
    for changes in edit_changes or ():
        for key, pair in (changes or {}).items():
            if key in ROUND_DOC_LABELS and key not in out and isinstance(pair, (list, tuple)) and pair:
                out[key] = pair[0]
    for source, keys in ((voucher_changes, ("voucher_no", "voucher_date")),
                         (pay_changes, ("pay_doc_no", "pay_date"))):
        for key in keys:
            if source and key in source:
                out[key] = source[key]
    return {k: (_as_date(v) if k in _DATE_KEYS else (v or None)) for k, v in out.items()}


def round_events(batch, saved: Optional[Mapping] = None) -> list[dict]:
    """ประวัติรอบจากช่องของรอบเอง {action, actor, at, remark} ตามลำดับขั้น — ช่องเวลาว่าง = ขั้นนั้นยังไม่เกิด
    รอบมีแต่ละขั้นได้ครั้งเดียว (รอบที่ไม่อนุมัติจบเลย ใบไปเข้ารอบใหม่) จึงไม่ต้องมีตาราง log ของรอบ

    saved = เลขเอกสารตอนตั้งเบิก/จ่ายจริง (saved_doc_values) — ค่าบนรอบอาจถูกแก้ไปแล้ว"""
    saved = saved or {}

    def at_the_time(key):
        return saved[key] if key in saved else getattr(batch, key)

    rejected = batch.status == BATCH_CLEAR_REJECTED
    steps = [
        ("SUBMIT_ROUND", batch.submitted_by, batch.submitted_at, batch.remark),
        ("CLEAR_REJECT" if rejected else "CLEAR_APPROVE", batch.clear_approved_by, batch.clear_approved_at,
         batch.clear_reject_reason if rejected else None),
        ("VOUCHER", batch.vouchered_by, batch.vouchered_at,
         _joined(("เลขที่ตั้งเบิก", at_the_time("voucher_no")), ("วันที่ตั้งเบิก", at_the_time("voucher_date")))),
        ("PAY", batch.paid_by, batch.paid_at,
         _joined(("เลขที่ทำจ่าย", at_the_time("pay_doc_no")), ("วันที่โอนเงิน", at_the_time("pay_date")))),
        ("CANCEL_ROUND", batch.closed_by, batch.closed_at, batch.clear_reject_reason) if batch.status == BATCH_CANCELLED
        else ("CLOSE", batch.closed_by, batch.closed_at, None),
    ]
    return [{"action": action, "actor": actor, "at": at, "remark": remark}
            for action, actor, at, remark in steps if at is not None]


def doc_changes_text(diffs: Mapping) -> str:
    """"เลขที่ตั้งเบิก: A → B · วันที่ตั้งเบิก: 29/10/2026 → 30/10/2026" สำหรับประวัติรอบ"""
    order = [k for k in ROUND_DOC_LABELS if k in diffs]
    return " · ".join(f"{ROUND_DOC_LABELS[k]}: {_doc_text(diffs[k][0])} → {_doc_text(diffs[k][1])}"
                      for k in order)


DEBT_DOC_MAX = 50


def clean_debt_doc_no(value: Optional[str]) -> str:
    """เลขใบรับสภาพหนี้ที่เจ้าของเงินสดพิมพ์: ตัดช่องว่างหัวท้าย · ว่างหรือยาวเกินคอลัมน์ = 422 เป็นภาษาไทย"""
    text = (value or "").strip()
    if not text:
        raise PettyRuleError("กรอกเลขใบรับสภาพหนี้ก่อน", 422)
    if len(text) > DEBT_DOC_MAX:
        raise PettyRuleError(f"เลขใบรับสภาพหนี้ยาวได้ไม่เกิน {DEBT_DOC_MAX} ตัวอักษร", 422)
    return text


def debt_doc_change_text(before: Optional[str], after: Optional[str]) -> str:
    """"เลขใบรับสภาพหนี้: RD-1 → RD-2" สำหรับประวัติของใบ"""
    return f"เลขใบรับสภาพหนี้: {_doc_text(before)} → {_doc_text(after)}"


def missing_debt_doc_text(form_ids: list[str]) -> str:
    """ด่านส่งเคลียร์: ใบที่มี พจร. แต่ยังไม่มีเลขใบรับสภาพหนี้"""
    return f"ใบ {', '.join(form_ids)} มีคนขับ พจร. ยังไม่ได้ใส่เลขใบรับสภาพหนี้"


MANAGER_LEVEL = 5
TOP_LEVEL = 9

# เพดานต่อใบ (ผู้ใช้สั่ง 7/11/2026 "เปิดใบเบิก ไม่เกิน 2000 บาท") — เกินนี้ไปเบิก Advance
CLAIM_MAX_AMOUNT = Decimal("2000")


def assert_claim_cap(total) -> None:
    if Decimal(str(total)) > CLAIM_MAX_AMOUNT:
        raise PettyRuleError(
            f"ใบเบิกเงินสดย่อยเปิดได้ไม่เกิน {CLAIM_MAX_AMOUNT:,.0f} บาทต่อใบ (ใบนี้ {Decimal(str(total)):,.2f}) "
            "ยอดเกินนี้ให้เบิก Advance แทน", 422)


def assert_single_driver_role(expense_type: str, items: list) -> None:
    """ค่าชั่ง 1 ใบ = พจส. หรือ พจร. อย่างเดียว (ผู้ใช้สั่ง 7/11/2026) เพราะลงบัญชีคนละรหัส
    ซีเนียร์ / พจส.สแปร์ นับเป็นกลุ่ม พจส. ปนกับ พจส. ได้ (4/12/2026)"""
    if expense_type != "WEIGH":
        return
    from services.finance.petty_cost_centers import role_class
    roles = {role_class(row.get("driver_role")) or (row.get("driver_role") or "").strip() for row in items} - {""}
    if len(roles) > 1:
        raise PettyRuleError("ใบค่าชั่งหนึ่งใบใส่ได้แค่ พจส. หรือ พจร. อย่างเดียว แยกเปิดคนละใบ", 422)


HEAD_MIN_LEVEL = 3  # Supervisor = หัวหน้าแผนก (position_levels)


def head_required_level(requester_level: Optional[int]) -> int:
    """สูตรสำรองเมื่อไม่มีตาราง TOA: อย่างน้อยหัวหน้าแผนก และต้องสูงกว่าผู้ขอเบิก (flow v3 30/10/2026)
    ปกติ petty_clear.toa_required_level ใช้ fin_approval_tiers ตามยอด (7/11/2026)"""
    return min(max(HEAD_MIN_LEVEL, (requester_level or 0) + 1), TOP_LEVEL)


def clear_required_level(holder_level: Optional[int]) -> int:
    """หัวหน้าที่อนุมัติเคลียร์ = ผู้จัดการตามสายงาน: อย่างน้อยระดับผู้จัดการ และต้องสูงกว่าเจ้าของเงินสด"""
    return min(max(MANAGER_LEVEL, (holder_level or 0) + 1), TOP_LEVEL)


class PettyRuleError(Exception):
    def __init__(self, message: str, http_status: int = 422):
        super().__init__(message)
        self.http_status = http_status


def assert_transition(current: str, target: str) -> None:
    """ปล่อยผ่านเมื่อเปลี่ยนสถานะได้ · ไม่ได้ก็ 409 พร้อมบอกสถานะปัจจุบันเป็นคำไทย"""
    if current not in ALLOWED:
        raise PettyRuleError(f"สถานะปัจจุบันไม่ถูกต้อง ({current})", 409)
    if target not in ALLOWED[current]:
        label = STATUS_LABELS.get(current, current)
        raise PettyRuleError(f"ทำรายการนี้ไม่ได้ ใบนี้สถานะ {label} อยู่แล้ว", 409)
    return None


def assert_batch_transition(current: str, target: str) -> None:
    """กติกาเดียวกับใบ แต่สำหรับรอบ · ไม่ได้ก็ 409 พร้อมสถานะรอบเป็นคำไทย"""
    if current not in BATCH_ALLOWED:
        raise PettyRuleError(f"สถานะรอบไม่ถูกต้อง ({current})", 409)
    if target not in BATCH_ALLOWED[current]:
        label = BATCH_STATUS_LABELS.get(current, current)
        raise PettyRuleError(f"ทำรายการนี้ไม่ได้ รอบนี้สถานะ {label} อยู่แล้ว", 409)
    return None


_PLATE_STRIP = re.compile(r"[^0-9A-Za-z฀-๿]")


def normalize_plate(raw: str | None) -> str:
    """ทะเบียน/รหัสรถให้เทียบกันได้: ตัดช่องว่าง ขีด จุด แล้วทำตัวอังกฤษเป็นพิมพ์ใหญ่

    มีไว้เพราะด่านซ้ำเข้มใช้ทะเบียนเป็นคีย์ ถ้าไม่ล้างก่อน '71 4285' กับ '71-4285' จะกลายเป็นสองคัน
    """
    if not raw:
        return ""
    return _PLATE_STRIP.sub("", str(raw)).upper()


normalize_code = normalize_plate  # รหัสรถภายในใช้กฎเดียวกัน (F014 / f014 / F-014)

_CENT = Decimal("0.01")


def line_amount(qty, rate) -> Decimal:
    return (Decimal(str(qty)) * Decimal(str(rate))).quantize(_CENT, rounding=ROUND_HALF_UP)


def claim_total(items: Iterable[Mapping]) -> Decimal:
    """ยอดรวมของใบ = ผลรวมของยอดรายบรรทัด *ที่ปัดแล้ว* เพื่อให้ตรงกับที่พิมพ์ออกกระดาษ"""
    total = sum((line_amount(i.get("qty", 1), i["rate"]) for i in items), Decimal("0"))
    return total.quantize(_CENT)


def period_of(items: Iterable[Mapping]) -> tuple[date | None, date | None]:
    dates = [i["event_date"] for i in items if i.get("event_date")]
    return (min(dates), max(dates)) if dates else (None, None)


def petty_form_code(branch: str, division: str) -> str:
    return f"PC-{branch}-{division}"


# 01 สกท = BK ตามคลังกรุงเทพใน ATMS (BKDD…) · 04 ศรย / 05 สขก ยังไม่ยืนยัน
BRANCH_LETTERS = {"01": "BK", "02": "SB", "03": "LB"}


def branch_letters(branch: str) -> str:
    """ตัวอักษรสาขาแบบที่ ATMS ใช้ (BKDD / SBDD / LBDD) · สาขาที่ยังไม่ยืนยัน ใช้เลขเดิมไปก่อน"""
    code = (branch or "").strip()
    return BRANCH_LETTERS.get(code, code)


def format_form_id(branch: str, division: str, yymm: int, number: int) -> str:
    """เลขที่ใบ: สาขาเป็นตัวอักษรแบบ ATMS (LB/SB) ตามที่ผู้ใช้สั่ง 2026-10-13 — ไม่มี Project Code แยกอีก"""
    return f"{branch_letters(branch)}-{division}-{yymm:04d}-{number:03d}"


def batch_no(branch: str, division: str, yymm: int, number: int) -> str:
    return f"{branch_letters(branch)}-{division}-{yymm:04d}-B{number}"


# ประเภทการเบิก → แผนกของวงเงินที่เปิดได้ (ตารางบัญชี 2026-10-14) · ไม่อยู่ในนี้ = ทุกแผนก
# ต้องตรงกับ EXPENSE_TYPE_DIVISIONS ใน FE lib/finance/petty-account-code.ts (FE ใช้กรอง dropdown)
EXPENSE_TYPE_DIVISIONS: dict[str, tuple[str, ...]] = {
    "WEIGH": ("B01", "B02", "B04", "B05"),
    "TIRE": ("B02",),
    "REPAIR": ("B02",),
}


def division_allowed(expense_type: str | None, division_code: str | None) -> bool:
    allowed = EXPENSE_TYPE_DIVISIONS.get(expense_type or "")
    return True if allowed is None else (division_code or "") in allowed


ACCOUNTING_DIVISION = "A04"  # ฝ่ายบัญชีและการเงิน — วงเงินสำรองของสาขา


def _claimer_department(fund):
    return getattr(fund, "claimer_department_id", None)


def _own_fund(funds, division: str, department_id):
    """วงของฝ่ายนี้: วงที่ผูกแผนกของผู้เบิกก่อน แล้วค่อยวงที่ไม่ผูกแผนก (ทุกแผนกของฝ่าย)
    วงที่ผูกแผนกอื่นไว้ ไม่ใช่ของผู้เบิกคนนี้ (ผู้ใช้สั่ง 30/12/2026 ศลบ ยานยนต์ แยกวงตาม org)"""
    same = [f for f in funds if f.division_code == division]
    if department_id is not None:
        hit = next((f for f in same if _claimer_department(f) == department_id), None)
        if hit is not None:
            return hit
    return next((f for f in same if _claimer_department(f) is None), None)


def locked_fund(funds, cost_center: str | None, expense_type: str | None, department_id: int | None = None):
    """วงเงินที่ล็อกให้ผู้เบิก (ผู้ใช้สั่ง 7/11/2026 "Lock master ตามแผนกกับผู้ถือวงเงิน ไม่มีใช้วงเงินของบัญชี ยึดแผนกและสาขา")
    cost_center เช่น 3B02 = สาขา 03 แผนก B02 · department_id = แผนก HR ของผู้เบิก (users.department_id)
    1) วงเงินสาขา+ฝ่ายเดียวกันที่ผูกแผนกของผู้เบิก 2) วงสาขา+ฝ่ายเดียวกันที่ไม่ผูกแผนก
    3) ไม่มี → วงเงิน A04 สาขาเดียวกัน 4) None
    กติกาเดียวกับ FE lib/finance/petty-cost-centers.ts lockedFundFor — แก้ต้องแก้ทั้งสองที่"""
    code = (cost_center or "").strip()
    if len(code) < 4 or not code[0].isdigit():
        return None
    branch, division = f"0{code[0]}", code[1:]
    in_branch = [f for f in funds if f.branch_code == branch and f.is_active and division_allowed(expense_type, f.division_code)]
    own = _own_fund(in_branch, division, department_id)
    if own is not None:
        return own
    return _own_fund(in_branch, ACCOUNTING_DIVISION, department_id)


def hard_keys_by_payee(keys) -> bool:
    """spec ตั้ง duplicate_check.hard.keys มี payee_name = เทียบ เลขที่บิล + จ่ายให้ (ค่าใช้จ่ายทั่วไป ไม่มีรถ)"""
    return "payee_name" in (keys or [])


_PLACEHOLDER_REFS = {"na", "n/a", "none", "ใบแทน"}


def is_placeholder_ref(ref: str) -> bool:
    """เลขที่บิลที่ไม่ใช่เลขจริง ("-", "ไม่มี", "ไม่มีเลขที่บิล", "ใบแทน") — ไม่ใช้เป็นคีย์ซ้ำเข้ม (ผู้ใช้สั่ง 16/12/2026)"""
    text = " ".join(str(ref or "").split()).lower()
    if not any(ch.isalnum() for ch in text):
        return True
    return text.startswith("ไม่มี") or text in _PLACEHOLDER_REFS


def hard_dup_key(item: Mapping, keys=None) -> tuple[str, ...] | None:
    """คีย์ด่านซ้ำเข้ม: เลขที่บัตรชั่ง + เบอร์รถ + ทะเบียนรถ · ไม่มีเลขบัตร = ไม่มีคีย์ (ใช้ด่านอ่อนแทน)
    ประเภทที่ spec ใช้ payee_name: เลขที่บิล + ชื่อผู้รับเงิน (ช่องว่าง/ตัวพิมพ์ไม่นับ)"""
    ref = (item.get("ref_no") or "").strip()
    if not ref or is_placeholder_ref(ref):
        return None
    if hard_keys_by_payee(keys):
        return (ref, " ".join(str(item.get("payee_name") or "").split()).lower())
    return (ref, normalize_code(item.get("truck_code")), normalize_plate(item.get("truck_plate")))


def _th_datetime(value) -> str:
    """22/12/2569 10:15 เวลาไทย (ข้อความแจ้งบัญชีอ่านแบบ พ.ศ.)"""
    if value is None:
        return "-"
    local = value.astimezone(ZoneInfo("Asia/Bangkok")) if value.tzinfo else value
    return f"{local.day:02d}/{local.month:02d}/{local.year + 543} {local.hour:02d}:{local.minute:02d}"


def cancel_alert_text(rows: Iterable[Mapping]) -> str:
    """ข้อความแจ้งบัญชีว่ามีใบถูกยกเลิก แบบ RC Alert ของ hr-service — คัดลอก/ส่งทาง LINE (ผู้ใช้สั่ง 22/12/2026)
    rows: form_id, amount, batch_no, reason, cancelled_by_name, cancelled_at, link"""
    rows = list(rows)
    if not rows:
        return ""
    head = "แจ้งยกเลิกใบเงินสดย่อย" + (f" {len(rows)} ใบ" if len(rows) > 1 else "")
    blocks = []
    for i, r in enumerate(rows, 1):
        lines = [f"{f'{i}. ' if len(rows) > 1 else ''}{r['form_id']} ยอด {float(r.get('amount') or 0):,.2f} บาท"]
        if r.get("batch_no"):
            lines.append(f"รอบ {r['batch_no']}")
        lines.append(f"เหตุผล: {r.get('reason') or '-'}")
        lines.append(f"ยกเลิกโดย: {r.get('cancelled_by_name') or '-'} {_th_datetime(r.get('cancelled_at'))}")
        if r.get("link"):
            lines.append(r["link"])
        blocks.append("\n".join(lines))
    return head + "\n\n" + "\n\n".join(blocks)
