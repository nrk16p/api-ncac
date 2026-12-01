"""Pure business rules for the Finance advance-cash flow (no DB, no FastAPI).

The display status is derived from the approval state of the form submission plus the
fin_advances row. See menait-service docs/superpowers/specs/2026-09-28-finance-advance-design.md §6.1.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Mapping

CLEAR_DUE_DAYS = 7
USE_DATE_MESSAGE = "วันที่ใช้เงินต้องเป็นวันนี้หรือหลังจากนี้"

PENDING_APPROVAL = "PENDING_APPROVAL"
REJECTED = "REJECTED"
AWAITING_VOUCHER = "AWAITING_VOUCHER"
AWAITING_PAYMENT = "AWAITING_PAYMENT"
AWAITING_CLEARING = "AWAITING_CLEARING"
SENT_BACK = "SENT_BACK"
AWAITING_REVIEW = "AWAITING_REVIEW"
CLOSED = "CLOSED"
# บัญชีปิดแล้วแต่บริษัทต้องโอนเงินเพิ่ม (เบิกเพิ่ม) รอการเงินแนบหลักฐานการโอน (ผู้ใช้สั่ง 17/11/2026)
CLOSED_PENDING_PROOF = "CLOSED_PENDING_PROOF"
CLEARING_APPROVAL = "CLEARING_APPROVAL"  # ผู้เบิกส่งเคลียร์แล้ว รอหัวหน้าอนุมัติก่อนถึงบัญชี
RETURNED = "RETURNED"  # v3 §6: Finance sent it back to the requester to edit + resubmit
CANCELLED = "CANCELLED"  # ตีกลับแบบยกเลิก: บัญชียกเลิกใบก่อนจ่ายเงิน จบใบ ผู้เบิกแก้/ส่งใหม่ไม่ได้ (ผู้ใช้สั่ง 04/11/2026)

STATUS_LABELS = {
    PENDING_APPROVAL: "รออนุมัติ",
    REJECTED: "ไม่อนุมัติ",
    AWAITING_VOUCHER: "รอตั้งเบิกทำจ่าย",
    AWAITING_PAYMENT: "รอจ่าย",
    AWAITING_CLEARING: "จ่ายแล้วรอเคลียร์",
    SENT_BACK: "ส่งกลับแก้ไข",
    AWAITING_REVIEW: "รอบัญชีตรวจ",
    CLOSED_PENDING_PROOF: "ปิด (รอแนบหลักฐานจากการเงิน)",
    CLOSED: "ปิดแล้ว",
    CLEARING_APPROVAL: "รออนุมัติเคลียร์",
    RETURNED: "ตีกลับให้ผู้เบิกแก้ไข",
    CANCELLED: "ยกเลิก",
}

FIN_VOUCHERED = "VOUCHERED"
FIN_VOUCHER_REJECTED = "VOUCHER_REJECTED"  # legacy (v2 reject-voucher); still maps to AWAITING_VOUCHER
FIN_RETURNED = "RETURNED"        # v3 §6: waiting for the requester
FIN_RESUBMITTED = "RESUBMITTED"  # v3 §6: the requester sent it again (re-approval, then รอตั้งเบิก)
FIN_PAID = "PAID"
FIN_CLEAR_PENDING = "CLEAR_PENDING"   # รออนุมัติการเคลียร์ (ผู้ใช้สั่ง 19/10/2026)
FIN_CLEARING_SUBMITTED = "CLEARING_SUBMITTED"
FIN_SENT_BACK = "SENT_BACK"
FIN_CLOSED = "CLOSED"
FIN_CLOSED_PENDING_PROOF = "CLOSED_PENDING_PROOF"  # เบิกเพิ่ม: ปิดแล้ว รอการเงินแนบหลักฐานโอนเพิ่ม
FIN_CANCELLED = "CANCELLED"  # ตีกลับแบบยกเลิก (terminal, like CLOSED)
# fin codes that also show on an In Progress request: ตีกลับ/ถอนคืนก่อนอนุมัติครบ แล้วบัญชีอาจยกเลิกต่อ
IN_APPROVAL_FIN_STATUSES = (FIN_RETURNED, FIN_CANCELLED)

_FIN_TO_STATUS = {
    FIN_VOUCHERED: AWAITING_PAYMENT,
    FIN_VOUCHER_REJECTED: AWAITING_VOUCHER,
    FIN_RETURNED: RETURNED,
    FIN_RESUBMITTED: AWAITING_VOUCHER,
    FIN_PAID: AWAITING_CLEARING,
    FIN_SENT_BACK: SENT_BACK,
    FIN_CLEAR_PENDING: CLEARING_APPROVAL,
    FIN_CLEARING_SUBMITTED: AWAITING_REVIEW,
    FIN_CLOSED_PENDING_PROOF: CLOSED_PENDING_PROOF,
    FIN_CLOSED: CLOSED,
    FIN_CANCELLED: CANCELLED,
}

_CENT = Decimal("0.01")


class AdvanceRuleError(Exception):
    """Validation failure → HTTP 400."""
    http_status = 400


class InvalidTransition(AdvanceRuleError):
    """Action not allowed in the current status → HTTP 409."""
    http_status = 409


class NotAllowed(AdvanceRuleError):
    """Actor may not perform this action → HTTP 403."""
    http_status = 403


def derive_status(status_approve, fin_status, clear_due_date, today):
    """v3 §6 precedence: the approval state wins over the fin row (a RESUBMITTED request is back in approval);
    only an Approved request maps its fin_status (none → รอตั้งเบิกทำจ่าย). Exception: an In Progress request whose
    fin row is RETURNED / CANCELLED (sent back or withdrawn before the approval finished) shows that state."""
    if status_approve == "Approved":
        status = _FIN_TO_STATUS[fin_status] if fin_status else AWAITING_VOUCHER
    elif status_approve != "Rejected" and fin_status in IN_APPROVAL_FIN_STATUSES:
        # ตีกลับ/ถอนคืนระหว่างรออนุมัติ (ผู้ใช้สั่ง 01/12/2026): ใบยัง In Progress แต่ค้างอยู่ที่ผู้เบิก หรือบัญชียกเลิกไปแล้ว
        status = _FIN_TO_STATUS[fin_status]
    elif status_approve == "Rejected":
        status = REJECTED
    else:  # 'In Progress' (the prod CHECK allows only these three values)
        status = PENDING_APPROVAL
    overdue = (
        status in (AWAITING_CLEARING, SENT_BACK)
        and clear_due_date is not None
        and today > clear_due_date
    )
    return status, overdue


ALL_STATUSES = tuple(STATUS_LABELS)
OVERDUE_FIN_STATUSES = (FIN_PAID, FIN_SENT_BACK)  # derive_status: overdue only while รอเคลียร์ / ส่งกลับแก้ไข
Q_MAX_LEN = 100
PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 200


def status_condition_spec(status):
    """Server-side paging (v3 §9): the (status_approve, fin_status) combinations that derive to `status`, as a plain
    spec the SQL layer translates. {"approve": [..], "fin": [..] | None (any), "fin_null": bool}. None = unknown
    status. "fin_not" (optional) = fin codes to leave out even though "fin" is None. Mirrors derive_status: In Progress
    wins (except a RETURNED / CANCELLED fin row), then Rejected, then (Approved only) the fin_status map, where a
    missing fin row is AWAITING_VOUCHER."""
    if status == PENDING_APPROVAL:
        return {"approve": ["In Progress"], "fin": None, "fin_null": True, "fin_not": list(IN_APPROVAL_FIN_STATUSES)}
    if status == REJECTED:
        return {"approve": ["Rejected"], "fin": None, "fin_null": True}
    fin = [code for code, mapped in _FIN_TO_STATUS.items() if mapped == status]
    fin_null = status == AWAITING_VOUCHER
    if not fin and not fin_null:
        return None
    approve = ["Approved", "In Progress"] if set(fin) & set(IN_APPROVAL_FIN_STATUSES) else ["Approved"]
    return {"approve": approve, "fin": fin, "fin_null": fin_null}


def parse_status_list(raw):
    """'A,B' → (['A', 'B'], []) split into known derived statuses and unknown codes."""
    known, unknown = [], []
    for part in parse_id_list(raw):
        (known if part in STATUS_LABELS else unknown).append(part)
    return known, unknown


def parse_page_size(raw):
    """Paged mode only: int in 1..PAGE_SIZE_MAX (None/default → PAGE_SIZE_DEFAULT); otherwise None (→ 422)."""
    if raw is None:
        return PAGE_SIZE_DEFAULT
    try:
        n = int(str(raw).strip())
    except ValueError:
        return None
    return n if 1 <= n <= PAGE_SIZE_MAX else None


def clean_text(value):
    """Free-text filter value: NUL removed (psycopg raises on \\x00 → 500); empty → None."""
    return (value or "").replace("\x00", "") or None


def clean_q(q):
    """Search text: NUL removed, stripped, capped at Q_MAX_LEN characters; empty → None."""
    q = (q or "").replace("\x00", "").strip()[:Q_MAX_LEN].strip()
    return q or None


def escape_like(text):
    """Escape LIKE wildcards so '%' / '_' in the search text match literally (use with escape='\\')."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def fold_summary(rows):
    """rows: (status_approve, fin_status, count, overdue_count, amount_paid_sum, overdue_amount_paid_sum) groups →
    the list summary. counts has every derived status (0 when none); outstanding_amount = Σ amount_paid over rows
    that have a fin row and are not CLOSED; outstanding_by_status splits that sum by derived status (every status,
    0 when none); overdue_amount = Σ amount_paid of the overdue rows (already inside outstanding_amount);
    overdue_by_status = {count, amount} of the overdue rows per derived status (every status, 0 when none — only
    AWAITING_CLEARING / SENT_BACK can be overdue)."""
    counts = {code: 0 for code in STATUS_LABELS}
    by_status = {code: Decimal(0) for code in STATUS_LABELS}
    overdue_count_by = {code: 0 for code in STATUS_LABELS}
    overdue_amount_by = {code: Decimal(0) for code in STATUS_LABELS}
    overdue, overdue_amount = 0, Decimal(0)
    for approve, fin, n, n_overdue, amount, amount_overdue in rows:
        status, _ = derive_status(approve, fin, None, date.min)
        counts[status] += n
        overdue += n_overdue or 0
        overdue_amount += Decimal(amount_overdue or 0)
        overdue_count_by[status] += n_overdue or 0
        overdue_amount_by[status] += Decimal(amount_overdue or 0)
        if fin is not None and fin not in (FIN_CLOSED, FIN_CLOSED_PENDING_PROOF, FIN_CANCELLED):
            by_status[status] += Decimal(amount or 0)
    outstanding = sum(by_status.values(), Decimal(0))
    return {
        "counts": counts,
        "overdue": overdue,
        "outstanding_amount": float(outstanding.quantize(_CENT)),
        "outstanding_by_status": {code: float(v.quantize(_CENT)) for code, v in by_status.items()},
        "overdue_amount": float(overdue_amount.quantize(_CENT)),
        "overdue_by_status": {code: {"count": overdue_count_by[code],
                                     "amount": float(overdue_amount_by[code].quantize(_CENT))}
                              for code in STATUS_LABELS},
    }


def default_due_date(transfer_date: date) -> date:
    return transfer_date + timedelta(days=CLEAR_DUE_DAYS)


def compute_settle_amount(amount_paid, amount_actual) -> Decimal:
    return (Decimal(amount_paid) - Decimal(amount_actual)).quantize(_CENT)


def _require(condition, message):
    if not condition:
        raise AdvanceRuleError(message)


def _require_status(current, allowed, action):
    if current not in allowed:
        raise InvalidTransition(
            f"ทำรายการ {action} ไม่ได้ในสถานะ {STATUS_LABELS.get(current, current)}"
        )


def check_pay(status, *, acc_active, amount_paid, transfer_date, clear_due_date, is_edit: bool = False):
    _require_status(status, (AWAITING_PAYMENT, AWAITING_CLEARING), "บันทึกการจ่ายเงิน")
    if status == AWAITING_PAYMENT and is_edit:
        raise InvalidTransition("ยังไม่มีข้อมูลการจ่ายให้แก้ไข กรุณารีเฟรชหน้าจอ")
    if status == AWAITING_CLEARING and not is_edit:
        raise InvalidTransition("รายการนี้ถูกบันทึกการจ่ายไปแล้ว กรุณารีเฟรชหน้าจอ")
    _require(acc_active, "กรุณาเลือกรหัสบัญชีที่ใช้งานอยู่")
    _require(amount_paid is not None and Decimal(amount_paid) >= 0, "ยอดเงินต้องไม่ติดลบ")
    _require(transfer_date is not None, "กรุณาระบุวันที่โอนเงิน")
    due = clear_due_date or default_due_date(transfer_date)
    _require(due >= transfer_date, "กำหนดการเคลียร์ต้องไม่ก่อนวันที่โอนเงิน")
    return due


def check_voucher(status, *, voucher_date, is_edit: bool = False):
    _require_status(status, (AWAITING_VOUCHER, AWAITING_PAYMENT, AWAITING_CLEARING), "บันทึกการตั้งเบิก")
    if status == AWAITING_VOUCHER and is_edit:
        raise InvalidTransition("ยังไม่มีข้อมูลการตั้งเบิกให้แก้ไข กรุณารีเฟรชหน้าจอ")
    if status != AWAITING_VOUCHER and not is_edit:
        raise InvalidTransition("รายการนี้ถูกตั้งเบิกไปแล้ว กรุณารีเฟรชหน้าจอ")
    _require(voucher_date is not None, "กรุณาระบุวันที่ตั้งเบิก")


RETURN_ACTION = "ตีกลับให้ผู้เบิกแก้ไข"
RETURN_REMARK_REQUIRED = "กรุณาระบุเหตุผลที่ตีกลับ"


def check_return(status, *, remark):
    """v3 §6: Finance returns the request to the requester from รอตั้งเบิกทำจ่าย or รอจ่าย; a reason is required."""
    _require_status(status, (AWAITING_VOUCHER, AWAITING_PAYMENT), RETURN_ACTION)
    _require(bool(remark and remark.strip()), RETURN_REMARK_REQUIRED)


WITHDRAW_ACTION = "ดึงกลับมาแก้ไข"
APPROVER_RETURN_ACTION = "ตีกลับให้ผู้เบิกแก้ไข"
# ถอยกลับมาแก้ได้จนกว่าบัญชีจะตั้งเบิก (ผู้ใช้สั่ง 01/12/2026)
BEFORE_VOUCHER_STATUSES = (PENDING_APPROVAL, AWAITING_VOUCHER)


def check_withdraw(status, *, is_owner):
    """ผู้เบิกดึงใบกลับมาแก้เอง: เฉพาะเจ้าของ ตอนรออนุมัติหรืออนุมัติแล้วแต่บัญชียังไม่ตั้งเบิก ไม่ต้องใส่เหตุผล"""
    if not is_owner:
        raise NotAllowed("เฉพาะผู้ขอเบิกเท่านั้นที่ดึงคำขอกลับมาแก้ได้")
    _require_status(status, BEFORE_VOUCHER_STATUSES, WITHDRAW_ACTION)


def check_approver_return(status, *, remark):
    """ผู้อนุมัติตีกลับให้ผู้เบิกแก้: ตอนรออนุมัติหรืออนุมัติแล้วแต่บัญชียังไม่ตั้งเบิก ต้องมีเหตุผล (ใครตีกลับได้ route ตรวจ)"""
    _require_status(status, BEFORE_VOUCHER_STATUSES, APPROVER_RETURN_ACTION)
    _require(bool(remark and remark.strip()), RETURN_REMARK_REQUIRED)


CANCEL_ACTION = "ตีกลับแบบยกเลิก"
CANCEL_REMARK_REQUIRED = "กรุณาระบุเหตุผลที่ยกเลิก"
CANCELLABLE_STATUSES = (AWAITING_VOUCHER, AWAITING_PAYMENT, RETURNED)


def check_cancel(status, *, remark):
    """ตีกลับแบบยกเลิก (ผู้ใช้สั่ง 04/11/2026): บัญชียกเลิกใบได้ก่อนจ่ายเงิน (รอตั้งเบิกทำจ่าย / รอจ่าย) และตอนใบค้างอยู่ที่
    ตีกลับให้ผู้เบิกแก้ไข เพื่อจบใบที่ผู้เบิกไม่ส่งกลับมา; ต้องมีเหตุผล."""
    _require_status(status, CANCELLABLE_STATUSES, CANCEL_ACTION)
    _require(bool(remark and remark.strip()), CANCEL_REMARK_REQUIRED)


def check_resubmit(status, *, is_owner):
    """v3 §6: only the requester, only while ตีกลับให้ผู้เบิกแก้ไข."""
    if not is_owner:
        raise NotAllowed("เฉพาะผู้ขอเบิกเท่านั้นที่ส่งคำขอใหม่ได้")
    _require_status(status, (RETURNED,), "ส่งคำขอใหม่")


EDIT_NOT_OWNER = "เฉพาะผู้ขอเบิกเท่านั้นที่แก้ไขคำขอได้"
EDIT_LOCKED_STEP1 = "แก้ไขคำขอเบิกไม่ได้ เนื่องจากหัวหน้าอนุมัติขั้นที่ 1 แล้ว"
EDIT_LOCKED = "แก้ไขคำขอเบิกไม่ได้หลังอนุมัติ/ไม่อนุมัติแล้ว"


def check_requester_edit(status, *, is_owner, step1_approved):
    """ADV edit lock (v3 §6 + ruling): the creator edits only (a) while waiting for step 1 — PENDING_APPROVAL with
    no step-1 approval in the current round — or (b) at RETURNED. 403 for anyone else, 409 for any other state."""
    if not is_owner:
        raise NotAllowed(EDIT_NOT_OWNER)
    if status == RETURNED:
        return
    if status == PENDING_APPROVAL:
        if step1_approved:
            raise InvalidTransition(EDIT_LOCKED_STEP1)
        return
    raise InvalidTransition(EDIT_LOCKED)


def check_reject_voucher(status, *, remark):
    _require_status(status, (AWAITING_PAYMENT,), "ตีกลับไปตั้งเบิกใหม่")
    _require(bool(remark and remark.strip()), "กรุณาระบุเหตุผลที่ตีกลับ")


MAX_CLEAR_ITEMS = 30
MAX_AMOUNT = Decimal("9999999999.99")  # numeric(12,2)


def check_clear_items(items):
    """Validate the clearing expense table (spec v2 §5i.1). `items`: dicts/objects with expense_date, vehicle,
    has_receipt, description, amount_before_vat (A), vat_amount (B), wht_amount (D).
    Returns (rows, total_net): rows carry line_no 1..n plus computed total_amount (C = A+B) and
    net_amount (E = C-D), all quantized to 0.01; total_net = sum of E. The client never supplies C or E."""
    items = list(items or [])
    _require(len(items) >= 1, "กรุณาระบุรายการค่าใช้จ่ายอย่างน้อย 1 รายการ")
    _require(len(items) <= MAX_CLEAR_ITEMS, f"ระบุรายการค่าใช้จ่ายได้ไม่เกิน {MAX_CLEAR_ITEMS} รายการ")

    def get(item, key, default=None):
        return item.get(key, default) if isinstance(item, Mapping) else getattr(item, key, default)

    rows, total_net = [], Decimal("0.00")
    for n, item in enumerate(items, start=1):
        label = f"รายการที่ {n}: "
        expense_date = get(item, "expense_date")
        _require(expense_date is not None, label + "กรุณาระบุวันที่")
        description = (get(item, "description") or "").strip()
        _require(bool(description), label + "กรุณาระบุรายละเอียด")
        a, b, d = (get(item, key) for key in ("amount_before_vat", "vat_amount", "wht_amount"))
        a = Decimal(a) if a is not None else None
        b = Decimal(b if b is not None else 0)
        d = Decimal(d if d is not None else 0)
        _require(a is not None, label + "กรุณาระบุยอดเงินก่อน VAT")
        _require(a >= 0, label + "ยอดเงินก่อน VAT ต้องไม่ติดลบ")
        _require(b >= 0, label + "ภาษีมูลค่าเพิ่มต้องไม่ติดลบ")
        _require(d >= 0, label + "หัก ณ ที่จ่ายต้องไม่ติดลบ")
        a, b, d = (x.quantize(_CENT, rounding=ROUND_HALF_UP) for x in (a, b, d))
        c = a + b
        e = c - d
        _require(e >= 0, label + "หัก ณ ที่จ่ายต้องไม่เกินยอดรวม ทำให้ยอดสุทธิติดลบ")
        _require(c <= MAX_AMOUNT, label + "ยอดเงินเกินกำหนด")
        vehicle = (get(item, "vehicle") or "").strip() or None
        has_receipt = get(item, "has_receipt")
        rows.append({
            "line_no": n, "expense_date": expense_date, "vehicle": vehicle,
            "has_receipt": True if has_receipt is None else bool(has_receipt),
            "description": description, "amount_before_vat": a, "vat_amount": b,
            "total_amount": c, "wht_amount": d, "net_amount": e,
        })
        total_net += e
    _require(total_net <= MAX_AMOUNT, "ยอดรวมรายการค่าใช้จ่ายเกินกำหนด")
    return rows, total_net.quantize(_CENT)


def check_clear(status, *, is_owner, amount_paid, clear_date, amount_actual, settle_date):
    if not is_owner:
        raise NotAllowed("เฉพาะผู้เบิกเงินเท่านั้นที่บันทึกการเคลียร์ได้")
    # submitted clearings are locked; the requester edits again only after Accounting sends it back
    _require_status(status, (AWAITING_CLEARING, SENT_BACK), "เคลียร์เงิน")
    _require(clear_date is not None, "กรุณาระบุวันที่ส่งเอกสารเคลียร์")
    _require(amount_actual is not None and Decimal(amount_actual) >= 0, "ยอดใช้จริงต้องไม่ติดลบ")
    settle = compute_settle_amount(amount_paid, amount_actual)
    if settle > 0:
        _require(settle_date is not None, "มียอดต้องคืนบริษัท กรุณาระบุวันที่โอนเงินคืนบริษัท")
        return settle, settle_date
    return settle, None


def check_send_back(status, *, review_remark):
    _require_status(status, (AWAITING_REVIEW,), "ส่งกลับแก้ไข")
    _require(bool(review_remark and review_remark.strip()), "กรุณาระบุเหตุผลที่ส่งกลับ")


def check_fresh(expected, actual):
    """Optimistic check: the clearing Finance reviewed must be the one stored now."""
    if expected is not None and actual is not None and expected != actual:
        raise InvalidTransition("ข้อมูลเคลียร์ถูกแก้ไขหลังจากเปิดหน้านี้ กรุณารีเฟรชหน้าจอ")


CLEAR_DOC_NO_RE = re.compile(r"^[A-Za-z0-9]+$")
CLEAR_DOC_NO_LEN = 14  # ผู้ใช้สั่ง 26/10/2026 (เดิม 10 หลัก แล้วปลดล็อก) — คอลัมน์ยังเป็น String(100)
# เลขเอกสารที่บัญชี/การเงินกรอก — หน้าเว็บเช็กซ้ำก่อนบันทึก (ผู้ใช้สั่ง 21/10/2026 แจ้งเมื่อเลขซ้ำ)
DOC_NO_FIELDS = ("voucher_no", "payment_doc_no", "clear_doc_no")


def check_clear_doc_no(value) -> str:
    """เลขที่เอกสารเคลียร์เงิน: บังคับกรอก ตัวเลขหรืออักษรอังกฤษ (ผู้ใช้สั่ง 21/10/2026)
    ต้อง 14 หลักพอดี (ผู้ใช้สั่ง 26/10/2026 เปลี่ยนจาก 10 หลัก)"""
    text = (value or "").strip()
    _require(bool(text), "กรุณากรอกเลขที่เอกสารเคลียร์เงิน")
    _require(bool(CLEAR_DOC_NO_RE.match(text)),
             "เลขที่เอกสารเคลียร์เงินใช้ได้แค่ตัวเลขกับอักษรอังกฤษ ไม่มีขีดหรือเว้นวรรค")
    _require(len(text) == CLEAR_DOC_NO_LEN, f"เลขที่เอกสารเคลียร์เงินต้องมี {CLEAR_DOC_NO_LEN} หลัก (ตอนนี้ {len(text)} หลัก)")
    return text


DOC_NO_LABELS = {"voucher_no": "เลขที่ตั้งเบิก", "payment_doc_no": "เลขที่ทำจ่าย", "clear_doc_no": "เลขที่เอกสารเคลียร์เงิน"}
DOC_NO_EDIT_STATUSES = (AWAITING_PAYMENT, AWAITING_CLEARING, SENT_BACK, CLEARING_APPROVAL, AWAITING_REVIEW,
                        CLOSED_PENDING_PROOF, CLOSED)


def check_doc_numbers(status, current: Mapping, new: Mapping, *, remark) -> dict:
    """การเงินแก้เลขเอกสารที่กรอกผิด (ผู้ใช้สั่ง 26/10/2026): เลขที่ตั้งเบิก / เลขที่ทำจ่าย / เลขที่เคลียร์ ทุกสถานะหลังตั้งเบิก
    รวมปิดรายการแล้ว · แก้ได้เฉพาะเลขที่มีอยู่แล้ว · เหตุผลไม่บังคับ เก็บประวัติเลขเดิม → เลขใหม่ไว้พอ
    เลขที่เคลียร์ใช้กฎเดียวกับตอนปิดรายการ · `new` = {field: value} ที่ส่งมา (None = ไม่แก้ช่องนั้น)
    คืน {field: ค่าใหม่} เฉพาะช่องที่เปลี่ยนจริง · `remark` รับไว้เพื่อให้ผู้เรียกส่งต่อ ไม่ได้ตรวจ"""
    _require_status(status, DOC_NO_EDIT_STATUSES, "แก้ไขเลขที่เอกสาร")
    changes = {}
    for field in DOC_NO_FIELDS:
        value = new.get(field)
        if value is None:
            continue
        if current.get(field) is None:
            raise InvalidTransition(f"ยังไม่มี{DOC_NO_LABELS[field]}ให้แก้ไข กรุณารีเฟรชหน้าจอ")
        text = check_clear_doc_no(value) if field == "clear_doc_no" else str(value).strip()
        _require(bool(text), f"กรุณากรอก{DOC_NO_LABELS[field]}")
        if text != current.get(field):
            changes[field] = text
    _require(bool(changes), "ไม่มีเลขที่เปลี่ยน")
    return changes


def check_use_date_edit(status, current, new, today) -> date:
    """บัญชี (สิทธิ์ตั้งเบิก) แก้วันที่ใช้เงินได้เฉพาะตอนรอตั้งเบิกทำจ่าย (ผู้ใช้สั่ง 12/11/2026)
    วันใหม่ใช้กฎเดียวกับตอนผู้เบิกยื่น = วันนี้หรือหลังจากนี้ · `current`/`new`: date | datetime | None · คืนวันใหม่ (date)"""
    _require_status(status, (AWAITING_VOUCHER,), "แก้ไขวันที่ใช้เงิน")
    _require(new is not None, "กรุณาระบุวันที่ใช้เงิน")
    day = new.date() if isinstance(new, datetime) else new
    check_use_date(day, today)
    old = current.date() if isinstance(current, datetime) else current
    _require(old != day, "วันที่ใช้เงินไม่ได้เปลี่ยน")
    return day


def check_original_received(received_date, today) -> date:
    """ปิดรายการได้เมื่อรับเอกสารตัวจริงแล้ว พร้อมวันที่รับ (ผู้ใช้สั่ง 21/10/2026)"""
    _require(received_date is not None, "กรุณาติ๊กรับเอกสารตัวจริงแล้ว และใส่วันที่รับเอกสารตัวจริง")
    _require(received_date <= today, "วันที่รับเอกสารตัวจริงต้องไม่เกินวันนี้")
    return received_date


EXTRA_DATE_REQUIRED = "มียอดเบิกเพิ่ม กรุณาระบุวันที่การเงินโอนเงินเพิ่ม"


def check_confirm(status, *, settle_amount, settle_date):
    """→ (วันที่โอนเพิ่ม | None, fin_status ปลายทาง) · เบิกเพิ่มที่ยังไม่ใส่วันโอน = ปิดแบบรอการเงินแนบหลักฐาน (17/11/2026)"""
    _require_status(status, (AWAITING_REVIEW,), "ยืนยันปิดรายการ")
    if settle_amount is not None and Decimal(settle_amount) < 0:
        if settle_date is None:
            return None, FIN_CLOSED_PENDING_PROOF
        return settle_date, FIN_CLOSED
    return None, FIN_CLOSED


def check_extra_proof(status, *, settle_date, file_names, today):
    """การเงินแนบหลักฐานโอนเงินเพิ่ม → ปิดแล้ว · ต้องมีไฟล์อย่างน้อยหนึ่งไฟล์ และวันที่โอนไม่เกินวันนี้"""
    _require_status(status, (CLOSED_PENDING_PROOF,), "แนบหลักฐานโอนเงินเพิ่ม")
    _require(settle_date is not None, "กรุณาระบุวันที่โอนเงินเพิ่ม")
    _require(settle_date <= today, "วันที่โอนเงินเพิ่มต้องไม่เกินวันนี้")
    names = [str(n).strip() for n in (file_names or []) if str(n or "").strip()]
    _require(len(names) > 0, "แนบหลักฐานการโอนเงินเพิ่มอย่างน้อย 1 ไฟล์")
    return names


def parse_id_list(raw):
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def is_finance_user(department_id, employee_id, dept_ids: Iterable[int], employee_ids: Iterable[str]) -> bool:
    if department_id is not None and department_id in set(dept_ids):
        return True
    return employee_id is not None and employee_id in set(employee_ids)


# key → (question_name, accepted question types when the name is missing; () = by name only)
_REQUEST_FIELDS = {
    "purpose": ("adv_purpose", ("longtext", "text")),
    "amount": ("adv_amount", ("number",)),
    "use_date": ("adv_use_date", ("datetime", "date")),
    "cost_center": ("adv_cost_center", ()),
    "bank": ("adv_bank", ()),
    "account_no": ("adv_account_no", ()),
    "account_name": ("adv_account_name", ()),
    "payee_type": ("adv_payee_type", ()),
}
_ROW_VALUE_KEY = {"purpose": "text", "amount": "number", "use_date": "date", "cost_center": "text",
                  "bank": "text", "account_no": "text", "account_name": "text", "payee_type": "text"}


def pick_request_values(rows):
    """rows: dicts with keys name, type, sort_order, text, number, date (one per answered question)."""
    ordered = sorted(rows, key=lambda r: r.get("sort_order") or 0)
    picked = {}
    for key, (name, types) in _REQUEST_FIELDS.items():
        row = next((r for r in ordered if r.get("name") == name), None)
        if row is None:
            row = next((r for r in ordered if r.get("type") in types), None)
        picked[key] = row.get(_ROW_VALUE_KEY[key]) if row else None
    return picked


def jsonable(value):
    if isinstance(value, date):  # datetime is a subclass of date
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def diff_fields(before: Mapping, after: Mapping):
    changes = {}
    for field, new in after.items():
        old = before.get(field)
        if old != new:
            changes[field] = [jsonable(old), jsonable(new)]
    return changes


def check_use_date(use_date, today):
    """use_date: date | datetime | None. None → no check (required-ness is enforced elsewhere)."""
    if use_date is None:
        return
    day = use_date.date() if isinstance(use_date, datetime) else use_date
    if day < today:
        raise AdvanceRuleError(USE_DATE_MESSAGE)


def find_use_date(questions, values):
    """questions: dicts {id, name, type, sort_order}; values: dicts {question_id, value_date}.
    Picks the adv_use_date question by name, falling back to the first datetime/date question
    by sort_order, and returns its value as a date (accepts date, datetime or 'YYYY-MM-DD…' str), else None."""
    ordered = sorted(questions, key=lambda q: q.get("sort_order") or 0)
    question = next((q for q in ordered if q.get("name") == "adv_use_date"), None)
    if question is None:
        question = next((q for q in ordered if q.get("type") in ("datetime", "date")), None)
    if question is None:
        return None
    row = next((v for v in values if v.get("question_id") == question.get("id")), None)
    if row is None:
        return None
    raw = row.get("value_date")
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw).date()
        except ValueError:
            return None
    return None


# ---------------------------- payee bank account (spec v2 §4.2) ----------------------------
# value → (Thai label, allowed digit counts). Keep identical to menait-service lib/finance/bank.ts.
DEFAULT_ACCOUNT_DIGITS = (10, 11, 12)
BANKS = {
    "BBL": ("ธนาคารกรุงเทพ", (10,)),
    "KBANK": ("ธนาคารกสิกรไทย", (10,)),
    "KTB": ("ธนาคารกรุงไทย", (10,)),
    "SCB": ("ธนาคารไทยพาณิชย์", (10,)),
    "BAY": ("ธนาคารกรุงศรีอยุธยา", (10,)),
    "TTB": ("ธนาคารทหารไทยธนชาต", (10,)),
    "GSB": ("ธนาคารออมสิน", (12,)),
    "BAAC": ("ธ.ก.ส.", (12,)),
    "GHB": ("ธนาคารอาคารสงเคราะห์", (12,)),
    "UOB": ("ธนาคารยูโอบี", DEFAULT_ACCOUNT_DIGITS),
    "CIMBT": ("ธนาคารซีไอเอ็มบี ไทย", DEFAULT_ACCOUNT_DIGITS),
    "LHB": ("ธนาคารแลนด์ แอนด์ เฮ้าส์", DEFAULT_ACCOUNT_DIGITS),
    "KKP": ("ธนาคารเกียรตินาคินภัทร", DEFAULT_ACCOUNT_DIGITS),
    "TISCO": ("ธนาคารทิสโก้", DEFAULT_ACCOUNT_DIGITS),
    "ICBCT": ("ธนาคารไอซีบีซี (ไทย)", DEFAULT_ACCOUNT_DIGITS),
    "IBANK": ("ธนาคารอิสลามแห่งประเทศไทย", DEFAULT_ACCOUNT_DIGITS),
}
_ASCII_DIGITS = re.compile(r"[0-9]+")


def normalize_account_no(raw) -> str:
    return re.sub(r"[\s-]", "", str(raw)) if raw is not None else ""


def bank_label(value):
    if not value:
        return None
    return BANKS.get(value, (value,))[0]


def check_bank(value) -> str:
    """The submitted bank must be one of BANKS' keys (rejects blank/unknown values)."""
    if not isinstance(value, str) or value not in BANKS:
        raise AdvanceRuleError("กรุณาเลือกธนาคารจากรายการ")
    return value


def account_error(bank) -> AdvanceRuleError:
    label, counts = BANKS.get(bank or "", (bank or "ธนาคาร", DEFAULT_ACCOUNT_DIGITS))
    count_text = f"{counts[0]}" if len(counts) == 1 else f"{counts[0]}–{counts[-1]}"
    return AdvanceRuleError(f"เลขที่บัญชีไม่ถูกต้อง: {label} ต้องเป็นตัวเลข {count_text} หลัก")


def check_account_no(bank, raw) -> str:
    _, counts = BANKS.get(bank or "", (bank or "ธนาคาร", DEFAULT_ACCOUNT_DIGITS))
    digits = normalize_account_no(raw)
    if not _ASCII_DIGITS.fullmatch(digits) or len(digits) not in counts:
        raise account_error(bank)
    return digits


def submitted_value(questions, values, name, types, key):
    """questions: dicts {id, name, type, sort_order}; values: dicts {question_id, value_text, value_number,
    value_date}. Picks the question by name, else the first by sort_order whose type is in `types`, and
    returns that value's `key` (or None)."""
    ordered = sorted(questions, key=lambda q: q.get("sort_order") or 0)
    question = next((q for q in ordered if q.get("name") == name), None)
    if question is None:
        question = next((q for q in ordered if q.get("type") in types), None)
    if question is None:
        return None
    row = next((v for v in values if v.get("question_id") == question.get("id")), None)
    return row.get(key) if row else None
