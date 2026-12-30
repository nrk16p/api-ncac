"""ทุก query/commit ของเบิกเงินสดย่อย — กฎอยู่ที่ petty_logic/petty_validate ไม่ใช่ที่นี่"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from models.finance_petty_model import FinPettyExpenseType, FinPettyFund


def list_expense_types(db: Session, active_only: bool = True) -> list[FinPettyExpenseType]:
    q = db.query(FinPettyExpenseType)
    if active_only:
        q = q.filter(FinPettyExpenseType.is_active.is_(True))
    return q.order_by(FinPettyExpenseType.sort_order, FinPettyExpenseType.code).all()


def get_expense_type(db: Session, code: str) -> Optional[FinPettyExpenseType]:
    return db.query(FinPettyExpenseType).filter(FinPettyExpenseType.code == code).first()


def upsert_expense_type(db: Session, code: str, payload: dict, actor: str) -> FinPettyExpenseType:
    row = get_expense_type(db, code)
    if row is None:
        row = FinPettyExpenseType(code=code)
        db.add(row)
    for key, value in payload.items():
        setattr(row, key, value)
    row.updated_by = actor
    db.commit()
    db.refresh(row)
    return row


def list_funds(db: Session, holder: Optional[str] = None, active_only: bool = True) -> list[FinPettyFund]:
    q = db.query(FinPettyFund)
    if active_only:
        q = q.filter(FinPettyFund.is_active.is_(True))
    if holder:
        from sqlalchemy import tuple_
        keys = L.co_holder_keys(holder)  # ผู้ถือร่วมเห็นกองที่ร่วมถือด้วย
        cond = FinPettyFund.holder_employee_id == holder
        if keys:
            cond = or_(cond, tuple_(FinPettyFund.branch_code, FinPettyFund.division_code).in_(keys))
        q = q.filter(cond)
    return q.order_by(FinPettyFund.branch_code, FinPettyFund.division_code, FinPettyFund.id).all()


def get_fund(db: Session, fund_id: int) -> Optional[FinPettyFund]:
    return db.query(FinPettyFund).filter(FinPettyFund.id == fund_id).first()


def create_fund(db: Session, payload: dict, actor: str) -> FinPettyFund:
    row = FinPettyFund(**payload, updated_by=actor)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_fund(db: Session, fund_id: int, payload: dict, actor: str) -> FinPettyFund:
    row = get_fund(db, fund_id)
    if row is None:
        raise LookupError("ไม่พบกองทุน")
    for key, value in payload.items():
        setattr(row, key, value)
    row.updated_by = actor
    db.commit()
    db.refresh(row)
    return row


# ---------------------------- claims ----------------------------

from datetime import date, date as _date  # noqa: E402
from decimal import Decimal  # noqa: E402

from sqlalchemy import and_, func, or_, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from models.finance_petty_model import FinPettyClaim, FinPettyClaimItem, FinPettyLog  # noqa: E402
from services.finance import petty_logic as L  # noqa: E402


def log(db: Session, claim_id: int, action: str, actor: str,
        changes: Optional[dict] = None, remark: Optional[str] = None) -> None:
    db.add(FinPettyLog(claim_id=claim_id, action=action, action_by=actor,
                       changes=changes, remark=remark))


def _item_rows(claim_id: int, items: list[dict]) -> list[FinPettyClaimItem]:
    rows = []
    for index, raw in enumerate(items, start=1):
        qty = Decimal(str(raw.get("qty", 1)))
        rate = Decimal(str(raw["rate"]))
        rows.append(FinPettyClaimItem(
            claim_id=claim_id, line_no=index, event_date=raw["event_date"],
            truck_code=raw.get("truck_code"), truck_plate=raw.get("truck_plate"),
            truck_type=raw.get("truck_type"), ref_no=raw.get("ref_no"),
            qty=qty, rate=rate, amount=L.line_amount(qty, rate), remark=raw.get("remark"),
            driver_name=raw.get("driver_name"), driver_role=raw.get("driver_role"),
            tire_position=raw.get("tire_position"),
            fleet=raw.get("fleet"), driver_code=raw.get("driver_code"),
            extra=raw.get("extra") or None,
        ))
    return rows


def create_claim(db: Session, payload: dict, items: list[dict], actor: str,
                 status: str = L.PENDING_HEAD) -> FinPettyClaim:
    """เปิดใบ: ออกเลขจาก form_sequences → เขียนหัวใบ → เขียนรายการ → สรุปยอดและช่วงวัน
    status = PENDING_APPROVAL เมื่อ TOA ให้เจ้าของเงินสดอนุมัติเองได้ (ไม่มีขั้นหัวหน้า)"""
    from routes.forms.form_submission_routes import generate_form_id  # นำเข้าในฟังก์ชัน กัน import วน

    fund = get_fund(db, payload["fund_id"])
    if fund is None or not fund.is_active:
        raise LookupError("ไม่พบกองทุน หรือกองทุนถูกปิดอยู่")

    form_id = generate_form_id(db, L.petty_form_code(fund.branch_code, fund.division_code))
    period_from, period_to = L.period_of(items)
    claim = FinPettyClaim(
        form_id=form_id, status=status,
        amount=L.claim_total(items), period_from=period_from, period_to=period_to,
        **payload,
    )
    db.add(claim)
    db.flush()
    for row in _item_rows(claim.id, items):
        db.add(row)
    changes = {"amount": str(claim.amount), "items": len(items)}
    if status == L.PENDING_APPROVAL:
        changes["head_skipped"] = "TOA"  # เจ้าของเงินสดมีอำนาจตาม TOA ไม่ต้องผ่านหัวหน้า
    log(db, claim.id, "CREATE", actor, changes=changes)
    db.commit()
    db.refresh(claim)
    return claim


def _counted(excluded=L.NOT_COUNTED):
    """ใบที่นับเป็นค่าใช้จ่ายจริง · เงินจ่ายไปแล้วนับเสมอแม้ถูกตีกลับมาแก้ (22/12/2026)
    ไม่งั้นระหว่างรอแก้ ใบอื่นเบิกรายการเดียวกันซ้ำได้"""
    return or_(FinPettyClaim.status.notin_(excluded),
               and_(FinPettyClaim.approved_at.isnot(None), FinPettyClaim.status != L.CANCELLED))


def payee_month_total(db: Session, payee_name: str, month: str, exclude_claim_id: Optional[int] = None) -> dict:
    """ยอดที่จ่ายให้เจ้านี้ในเดือน (ตามวันที่ขอเบิก ทุกใบที่ไม่ใช่ตีกลับ) — เตือน WHT เมื่อเกิน 1,000/เดือน (ข้อ 13 ผู้ใช้สั่ง 7/11/2026)
    จับคู่ชื่อแบบตัดช่องว่างหัวท้าย ไม่สนตัวพิมพ์ · payee_name ว่าง = 0"""
    name = " ".join((payee_name or "").split()).lower()
    if not name or not month:
        return {"total": Decimal("0"), "count": 0}
    year, mon = (int(x) for x in month.split("-"))
    start = _date(year, mon, 1)
    end = _date(year + (mon == 12), 1 if mon == 12 else mon + 1, 1)
    q = (db.query(func.coalesce(func.sum(FinPettyClaim.amount), 0), func.count(FinPettyClaim.id))
         .filter(func.lower(func.trim(FinPettyClaim.payee_name)) == name,
                 FinPettyClaim.expense_date >= start, FinPettyClaim.expense_date < end,
                 _counted()))
    if exclude_claim_id:
        q = q.filter(FinPettyClaim.id != exclude_claim_id)
    total, count = q.one()
    return {"total": Decimal(str(total or 0)), "count": int(count or 0)}


def user_row(db: Session, employee_id: str):
    """users ORM ของคนนี้ (พร้อม position) — ใช้ตัดสินสิทธิ์สายการเงิน"""
    from models.user_model import User
    return db.query(User).filter(User.employee_id == employee_id).first()


def get_claim(db: Session, form_id: str) -> Optional[FinPettyClaim]:
    return db.query(FinPettyClaim).filter(FinPettyClaim.form_id == form_id).first()


def claim_items(db: Session, claim_id: int) -> list[FinPettyClaimItem]:
    return (db.query(FinPettyClaimItem)
            .filter(FinPettyClaimItem.claim_id == claim_id)
            .order_by(FinPettyClaimItem.line_no).all())


def replace_items(db: Session, claim_id: int, items: list[dict]) -> Decimal:
    db.query(FinPettyClaimItem).filter(FinPettyClaimItem.claim_id == claim_id).delete()
    for row in _item_rows(claim_id, items):
        db.add(row)
    total = L.claim_total(items)
    period_from, period_to = L.period_of(items)
    claim = db.query(FinPettyClaim).filter(FinPettyClaim.id == claim_id).first()
    claim.amount, claim.period_from, claim.period_to = total, period_from, period_to
    db.commit()
    return total


def list_claims(db: Session, *, fund_ids: Optional[list[int]], created_by: Optional[str],
                status: Optional[str], month: Optional[str], limit: int, offset: int,
                head_approved_by: Optional[str] = None, exclude_created_by: Optional[str] = None,
                created_by_in: Optional[list[str]] = None):
    """status คั่นด้วย , ได้ · head_approved_by = ใบที่หัวหน้าคนนั้นอนุมัติไปแล้ว (แถบอนุมัติแล้วของหัวหน้า)"""
    q = db.query(FinPettyClaim)
    if head_approved_by:
        q = q.filter(or_(FinPettyClaim.head_approved_by == head_approved_by,
                         FinPettyClaim.div_mgr_approved_by == head_approved_by,
                         FinPettyClaim.path_exec_approved_by == head_approved_by))
    if exclude_created_by:
        q = q.filter(FinPettyClaim.created_by != exclude_created_by)
    if fund_ids is not None:
        q = q.filter(FinPettyClaim.fund_id.in_(fund_ids or [-1]))
    if created_by:
        q = q.filter(FinPettyClaim.created_by == created_by)
    if created_by_in is not None:
        q = q.filter(FinPettyClaim.created_by.in_(created_by_in or ["-"]))
    if status:
        q = q.filter(FinPettyClaim.status.in_([x for x in status.split(",") if x]))
    if month:
        year, mon = (int(x) for x in month.split("-"))
        start = _date(year, mon, 1)
        end = _date(year + (mon == 12), 1 if mon == 12 else mon + 1, 1)
        q = q.filter(FinPettyClaim.expense_date >= start, FinPettyClaim.expense_date < end)
    total = q.with_entities(func.count(FinPettyClaim.id)).scalar() or 0
    rows = q.order_by(FinPettyClaim.id.desc()).limit(limit).offset(offset).all()
    return rows, total


# ---------------------------- transitions ----------------------------

from contextlib import contextmanager  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

# flow v2: อนุมัติ = จ่ายพร้อมกัน จึงประทับทั้งเวลาอนุมัติและเวลาแนบสลิปในจังหวะเดียว
_NOW_FIELDS = {
    "PENDING_APPROVAL": ("head_approved_at",),
    "APPROVED": ("approved_at", "transfer_slip_at"),
    "AWAITING_REVIEW": ("submitted_to_acc_at",),
}


def set_status(db: Session, claim: FinPettyClaim, target: str, actor: str, action: str,
               fields: Optional[dict] = None, remark: Optional[str] = None,
               log_extra: Optional[dict] = None, commit: bool = True) -> FinPettyClaim:
    """จังหวะเดียวที่สถานะเปลี่ยนได้ — ทุก endpoint ต้องผ่านทางนี้ จึงมี log และกฎครบเสมอ

    log_extra = ค่าที่ไม่ใช่ช่องของใบแต่ควรอยู่ใน log ด้วย เช่น เลขที่ทำจ่ายของรอบ
    commit=False = งานทั้งรอบที่วนหลายใบ ผู้เรียก commit ครั้งเดียวตอนจบ (ดู _all_or_nothing)"""
    L.assert_transition(claim.status, target)
    before = claim.status
    for key, value in (fields or {}).items():
        setattr(claim, key, value)
    for stamp in _NOW_FIELDS.get(target, ()):
        if getattr(claim, stamp) is None:
            setattr(claim, stamp, datetime.now(timezone.utc))
    if target in ("REVIEWED", "SENT_BACK"):
        claim.reviewed_at, claim.reviewed_by = datetime.now(timezone.utc), actor
    claim.status = target
    changes = {"from": before, "to": target}
    changes.update({k: str(v) for k, v in (fields or {}).items()})
    changes.update(log_extra or {})
    log(db, claim.id, action, actor, changes=changes, remark=remark)
    if commit:
        db.commit()
        db.refresh(claim)
    return claim


@contextmanager
def _all_or_nothing(db: Session):
    """งานทั้งรอบสำเร็จพร้อมกันใน commit เดียว หรือไม่เปลี่ยนอะไรเลย
    ใบที่ 2 ล้มต้องไม่เหลือรอบที่เปลี่ยนสถานะไปแล้วกับใบแรกที่เปลี่ยนไปครึ่งทาง"""
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise


_EDITABLE = ("PENDING_HEAD", "PENDING_DIV_MGR", "PENDING_PATH_EXEC", "PENDING_APPROVAL", "RETURNED", "SENT_BACK")


def returned_after_pay(db: Session, claim: FinPettyClaim) -> bool:
    """เจ้าของเงินสดตีกลับใบที่อนุมัติจ่ายแล้ว (CLEAR_RETURN) และยังไม่ได้แก้ส่งมา — ยอดบนใบ = ยอดที่จ่ายจริง
    ดูการตีกลับครั้งล่าสุด: แก้ยอดแล้วถูกตีกลับระหว่างอนุมัติใหม่ ต้องอนุมัติใหม่ตามปกติ ลัดกลับไม่ได้"""
    if claim.status != L.RETURNED or claim.approved_at is None or claim.batch_id is not None:
        return False
    last = (db.query(FinPettyLog.action)
            .filter(FinPettyLog.claim_id == claim.id, FinPettyLog.action.like("%RETURN"))
            .order_by(FinPettyLog.id.desc()).first())
    return last is not None and last[0] == "CLEAR_RETURN"


def paid_amount(db: Session, claim: FinPettyClaim) -> Optional[float]:
    """ยอดตามบิลที่จ่ายออกไปจริง · None = ยังไม่จ่าย — แก้ยอดแล้วรออนุมัติใหม่ ยอดบนใบไม่ใช่ยอดที่จ่าย"""
    if claim.approved_at is None:
        return None
    last = (db.query(FinPettyLog).filter(FinPettyLog.claim_id == claim.id,
                                         FinPettyLog.action.in_(("APPROVE", "RESUBMIT_REAPPROVE")))
            .order_by(FinPettyLog.id.desc()).first())
    paid = (last.changes or {}).get("paid_amount") if last is not None else None
    return float(paid if paid is not None else claim.amount)


def update_draft(db: Session, claim: FinPettyClaim, payload: dict, items: list[dict],
                 actor: str, next_status: Optional[str] = None) -> FinPettyClaim:
    """แก้ได้ตอนรออนุมัติ ถูกตีกลับ หรือถูกบัญชีตีกลับ

    ใบที่บัญชีตีกลับ แก้แล้วส่งตรงกลับบัญชี ไม่ต้องอนุมัติใหม่ (ผู้ใช้สั่ง 29/10/2026)
    · ยกเว้นยอดเปลี่ยน → route ส่ง next_status มา ใบอนุมัติใหม่ตาม TOA แต่ยังอยู่ในรอบเดิม (ผู้ใช้สั่ง 21/12/2026)
    ใบที่เจ้าของเงินสดตีกลับหลังจ่าย ยอดเท่าเดิม → route ส่ง next_status=APPROVED กลับไปรอส่งเคลียร์เลย (22/12/2026)
    ที่เหลือกลับไปเริ่มอนุมัติใหม่ แม้หัวหน้าอนุมัติไปแล้ว เพราะยอด/รายการอาจเปลี่ยน (flow v3)
    next_status = จุดเริ่มใหม่ที่ route ตัดสินจาก TOA (รอหัวหน้า หรือรอเจ้าของเงินสดเลย) — ไม่ส่ง = รอหัวหน้า
    """
    if claim.status not in _EDITABLE:
        raise L.PettyRuleError(
            f"แก้ไขไม่ได้ ใบนี้สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)} แล้ว", 409)
    direct = (L.AWAITING_REVIEW, "RESUBMIT_ACC") if claim.status == L.SENT_BACK and next_status is None \
        else (L.APPROVED, "RESUBMIT_HOLDER") if next_status == L.APPROVED else None
    if direct is not None:
        for key, value in payload.items():
            setattr(claim, key, value)
        if items:
            replace_items(db, claim.id, items)
            db.refresh(claim)
        claim.status = direct[0]
        log(db, claim.id, direct[1], actor, changes={"amount": str(claim.amount)})
        db.commit()
        db.refresh(claim)
        return claim
    was_returned = claim.status == "RETURNED"
    was_paid = claim.status == L.SENT_BACK or returned_after_pay(db, claim)
    paid_amount = claim.amount
    for key, value in payload.items():
        setattr(claim, key, value)
    if items:
        replace_items(db, claim.id, items)
        db.refresh(claim)
    before = claim.status
    target = next_status or L.PENDING_HEAD
    claim.status = target
    claim.head_approved_by = claim.head_approved_at = None
    claim.div_mgr_approved_by = claim.div_mgr_approved_at = None
    claim.path_exec_approved_by = claim.path_exec_approved_at = None
    changes = {"amount": str(claim.amount)}
    if before != target:
        changes.update({"from": before, "to": target})
    if target == L.PENDING_APPROVAL:
        changes["head_skipped"] = "TOA"
    remark = None
    if was_paid:
        changes["paid_amount"] = str(paid_amount)
        remark = f"จ่ายไปแล้ว {Decimal(str(paid_amount)):,.2f} → ยอดใหม่ {Decimal(str(claim.amount)):,.2f} บาท"
    action = "RESUBMIT_REAPPROVE" if was_paid else "RESUBMIT" if was_returned else "UPDATE"
    log(db, claim.id, action, actor, changes=changes, remark=remark)
    db.commit()
    db.refresh(claim)
    return claim


# ---------------------------- ยอด Advance และรอบคืนยอด ----------------------------

from models.finance_model import FinAdvance  # noqa: E402
from models.finance_petty_model import FinPettyBatch  # noqa: E402

# ยอดที่ Advance จ่ายออกไปแล้วและยังไม่ปิด — petty หักจากยอดนี้ (spec §6)
OUTSTANDING_FIN_STATUSES = ("PAID", "CLEARING_SUBMITTED", "SENT_BACK")
# สถานะที่ถือเงินไว้ของ petty: ตั้งแต่เจ้าของเงินสดจ่ายออกไป จนการเงินทำจ่ายคืนทั้งรอบ
COMMITTED_STATUSES = ("APPROVED", "CLEAR_PENDING", "AWAITING_REVIEW", "SENT_BACK", "REVIEWED")
# ใบที่บัญชีส่งกลับแล้วแก้ยอด กลับไปอนุมัติใหม่ (21/12/2026) — เงินจ่ายไปแล้ว ยังกินยอดอยู่ระหว่างรออนุมัติ
REAPPROVAL_STATUSES = ("PENDING_HEAD", "PENDING_DIV_MGR", "PENDING_PATH_EXEC", "PENDING_APPROVAL", "RETURNED")

_ZERO = Decimal("0.00")


def advance_outstanding(db: Session, employee_id: str) -> Decimal:
    """อ่าน fin_advances เท่านั้น ไม่เขียน — ค่าที่บัญชี/การเงินกรอกคือค่าจริง

    ผูกคนด้วย form_submissions.created_by ของใบ ADV นั้น (fin_advances ไม่มีคอลัมน์ employee_id)
    """
    from models.master_model import FormSubmission
    total = (db.query(func.coalesce(func.sum(FinAdvance.amount_paid), 0))
             .join(FormSubmission, FormSubmission.form_id == FinAdvance.form_id)
             .filter(FinAdvance.fin_status.in_(OUTSTANDING_FIN_STATUSES),
                     FormSubmission.created_by == employee_id)
             .scalar())
    return Decimal(str(total or 0)).quantize(Decimal("0.01"))


def petty_committed(db: Session, employee_id: str) -> Decimal:
    """ยอดที่ใบ petty ของกองทุนที่คนนี้ถือกินไว้อยู่
    · ใบที่จ่ายไปแล้วแต่กลับไปอนุมัติใหม่เพราะแก้ยอด (approved_at มีค่า) ยังกินยอดอยู่"""
    total = (db.query(func.coalesce(func.sum(FinPettyClaim.amount), 0))
             .join(FinPettyFund, FinPettyFund.id == FinPettyClaim.fund_id)
             .filter(FinPettyFund.holder_employee_id == employee_id,
                     or_(FinPettyClaim.status.in_(COMMITTED_STATUSES),
                         and_(FinPettyClaim.approved_at.isnot(None),
                              FinPettyClaim.status.in_(REAPPROVAL_STATUSES))))
             .scalar())
    return Decimal(str(total or 0)).quantize(Decimal("0.01"))


def fund_balance(db: Session, fund_id: int) -> dict:
    fund = get_fund(db, fund_id)
    if fund is None:
        raise LookupError("ไม่พบกองทุน")
    outstanding = advance_outstanding(db, fund.holder_employee_id)
    committed = petty_committed(db, fund.holder_employee_id)
    money = fund_money(outstanding, fund.fund_limit)
    return {
        "fund_id": fund.id,
        "holder_employee_id": fund.holder_employee_id,
        "advance_outstanding": outstanding,
        "fund_money": money,
        "petty_committed": committed,
        "available": (money - committed).quantize(Decimal("0.01")),
        "fund_limit": fund.fund_limit,
    }


def fund_money(outstanding: Decimal, fund_limit) -> Decimal:
    """เงินในกองเงินสดย่อย = ยอด Advance ที่ค้างของเจ้าของเงินสด แต่ไม่เกินวงเงินของกอง (UAT 29/11/2026 "ยอดคงเหลือเพี้ยน")
    Advance ที่เบิกไปทำอย่างอื่นไม่ถูกนับเกินวงเงิน · ไม่แตะข้อมูล Advance (advance_outstanding ยังส่งค่าจริง) · ไม่มีวงเงิน = ไม่ตัด"""
    if fund_limit is None:
        return outstanding
    return min(outstanding, Decimal(str(fund_limit))).quantize(Decimal("0.01"))


def line_context(db: Session, fresh: bool = True):
    """(people, mappings) ของสายงาน — ชุดเดียวกับที่ Advance ใช้ตัดสินผู้อนุมัติ

    ตัดสินสิทธิ์กดต้อง fresh=True (ถอดสิทธิ์/ย้ายแผนกมีผลทันที) · หน้ารายการใช้แคช 60 วิได้
    """
    from services.finance import approval_repo
    ctx = approval_repo.load_context(db, fresh=fresh)
    return ctx.people, ctx.mappings


def toa_tiers(db: Session) -> list:
    """ชั้น TOA (fin_approval_tiers) ชุดเดียวกับ Advance (7 แถว อ่านตรง ไม่ผ่านแคช context)
    ว่าง = เครื่องที่ยังไม่ได้ใส่ตาราง → petty_clear ถอยไปสูตร v3"""
    from services.finance import approval_repo
    return approval_repo.load_tiers(db)


def _yymm_bkk() -> int:
    """ปีเดือนตามเวลาไทย — นาฬิกาเดียวกับเลขที่ใบ (เซิร์ฟเวอร์เป็น UTC ข้ามเดือนตอนตี 0–7 จะผิด)"""
    from routes.forms.form_submission_routes import _now_bkk
    return int(_now_bkk().strftime("%y%m"))


def get_round(db: Session, batch_id: int) -> Optional[FinPettyBatch]:
    return db.query(FinPettyBatch).filter(FinPettyBatch.id == batch_id).first()


def lock_round(db: Session, batch_id: int) -> Optional[FinPettyBatch]:
    """ล็อกแถวรอบไว้จนจบ transaction — ตรวจผ่าน/ยกเลิกใบในรอบเดียวกันพร้อมกัน ต้องเห็นสถานะของกันและกัน
    ไม่งั้นต่างคนต่างไม่เลื่อนรอบ รอบค้างที่รอบัญชีตรวจตลอดไป"""
    return db.query(FinPettyBatch).filter(FinPettyBatch.id == batch_id).with_for_update().first()


def round_claims(db: Session, batch_id: int) -> list[FinPettyClaim]:
    return (db.query(FinPettyClaim).filter(FinPettyClaim.batch_id == batch_id)
            .order_by(FinPettyClaim.id).all())


def list_rounds(db: Session, *, fund_ids: Optional[list[int]] = None, status: Optional[str] = None,
                cleared_by: Optional[str] = None, limit: int = 50, offset: int = 0) -> list[FinPettyBatch]:
    """รอบใหม่สุดก่อน · cleared_by = รอบที่คนนั้นอนุมัติ/ไม่อนุมัติเคลียร์ไปแล้ว (เก็บใน clear_approved_by ทั้งคู่)
    เรียงตามเวลาที่ตัดสิน ล่าสุดก่อน"""
    q = db.query(FinPettyBatch)
    if fund_ids is not None:
        q = q.filter(FinPettyBatch.fund_id.in_(fund_ids or [-1]))
    if status:
        q = q.filter(FinPettyBatch.status.in_([x for x in status.split(",") if x]))
    if cleared_by:
        q = q.filter(FinPettyBatch.clear_approved_by == cleared_by,
                     FinPettyBatch.status != L.BATCH_CLEAR_PENDING)
        q = q.order_by(FinPettyBatch.clear_approved_at.desc(), FinPettyBatch.id.desc())
    else:
        q = q.order_by(FinPettyBatch.id.desc())
    return q.offset(offset).limit(limit).all()


def funds_by_id(db: Session, fund_ids) -> dict[int, FinPettyFund]:
    """กองทุนของหลายรอบในคำสั่งเดียว (รายการรอบไม่ต้องดึงทีละแถว)"""
    wanted = {i for i in fund_ids if i is not None}
    if not wanted:
        return {}
    return {f.id: f for f in db.query(FinPettyFund).filter(FinPettyFund.id.in_(wanted)).all()}


def round_claim_counts(db: Session, batch_ids) -> dict[int, int]:
    """จำนวนใบของหลายรอบด้วย count เดียว ไม่ต้องโหลดใบทั้งรอบมานับ · รอบที่ไม่มีใบ = ไม่มีคีย์"""
    wanted = {i for i in batch_ids if i is not None}
    if not wanted:
        return {}
    rows = (db.query(FinPettyClaim.batch_id, func.count(FinPettyClaim.id))
            .filter(FinPettyClaim.batch_id.in_(wanted)).group_by(FinPettyClaim.batch_id).all())
    return {batch_id: count for batch_id, count in rows}


def rounds_with_doc_no(db: Session, field: str, value: str, exclude_id: Optional[int] = None) -> list[str]:
    """เลขรอบอื่นที่ใช้เลขเอกสารนี้ (ไม่สนตัวพิมพ์ใหญ่เล็ก ตัดช่องว่างหัวท้าย) · field ต้องผ่านการกรองมาแล้ว"""
    column = getattr(FinPettyBatch, field)
    q = db.query(FinPettyBatch.batch_no).filter(func.upper(func.trim(column)) == value.strip().upper())
    if exclude_id:
        q = q.filter(FinPettyBatch.id != exclude_id)
    return [no for (no,) in q.order_by(FinPettyBatch.batch_no).limit(10).all()]


def _set_round_status(db: Session, batch: FinPettyBatch, target: str) -> None:
    L.assert_batch_transition(batch.status, target)
    batch.status = target


def _round_prefix(branch: str, division: str, yymm: int) -> str:
    return L.batch_no(branch, division, yymm, 0)[:-1]  # "LB-B02-2610-B"


def _like_literal(text_value: str) -> str:
    """ตัด % กับ _ ออกจากการเป็นตัวแทนของ LIKE — ใช้คู่กับ escape="\\" """
    return text_value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _last_round_number(db: Session, branch: str, division: str, yymm: int) -> int:
    """เลขรอบสูงสุดของ สาขา-แผนก-เดือน นี้ ทุกกองทุนรวมกัน
    เลขรอบ unique ทั้งตาราง แต่กองทุนซ้ำสาขา+แผนกได้เมื่อกองเก่าปิดแล้ว จึงนับต่อกองทุนไม่ได้"""
    prefix = _round_prefix(branch, division, yymm)
    rows = (db.query(FinPettyBatch.batch_no)
            .filter(FinPettyBatch.batch_no.like(_like_literal(prefix) + "%", escape="\\")).all())
    numbers = [int(no[len(prefix):]) for (no,) in rows
               if no.startswith(prefix) and no[len(prefix):].isdigit()]
    return max(numbers, default=0)


def _lock_round_numbers(db: Session, prefix: str) -> None:
    """ล็อกเลขรอบของ สาขา-แผนก-เดือน นี้ไว้จนจบ transaction — สองคนส่งเคลียร์พร้อมกันจะไม่อ่านเลขสูงสุดตัวเดียวกัน
    sqlite (เทสต์) ไม่มี advisory lock จึงข้าม · ถ้ายังชนได้ unique ของ batch_no กับการลองใหม่ใน create_round รับต่อ"""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"fin_petty_batches:{prefix}"})


ROUND_NO_TAKEN = "เลขรอบชนกับรอบที่ส่งเข้ามาพร้อมกัน ลองกดส่งเคลียร์อีกครั้ง"


def create_round(db: Session, fund_id: int, claim_ids: list[int], actor: str, remark: Optional[str],
                 required_level: int) -> FinPettyBatch:
    """เจ้าของเงินสดรวมใบที่อนุมัติจ่ายแล้วของกองทุนตัวเองเป็นรอบ ส่งให้หัวหน้าอนุมัติเคลียร์

    เลขรอบชน (มีคนได้เลขเดียวกันไปก่อน) → ลองใหม่อีกครั้งด้วยเลขถัดไป · ชนซ้ำอีก = 409 ให้กดใหม่"""
    for attempt in (1, 2):
        try:
            return _create_round_once(db, fund_id, claim_ids, actor, remark, required_level)
        except IntegrityError as exc:  # _all_or_nothing rollback ไปแล้ว ลองใหม่ได้เลย
            if "batch_no" not in str(exc.orig):
                raise
            if attempt == 2:
                raise L.PettyRuleError(ROUND_NO_TAKEN, 409) from exc


def _create_round_once(db: Session, fund_id: int, claim_ids: list[int], actor: str, remark: Optional[str],
                       required_level: int) -> FinPettyBatch:
    with _all_or_nothing(db):
        fund = get_fund(db, fund_id)
        if fund is None:
            raise LookupError("ไม่พบกองทุน")
        # ล็อกใบไว้จนจบ transaction — ชนกับการตีกลับใบเดียวกัน (ดู return_claim)
        claims = (db.query(FinPettyClaim).filter(FinPettyClaim.id.in_(claim_ids)).order_by(FinPettyClaim.id)
                  .populate_existing().with_for_update().all())
        if len(claims) != len(set(claim_ids)):
            raise L.PettyRuleError("มีใบที่หาไม่พบในรายการที่เลือก", 404)
        for claim in claims:
            if claim.fund_id != fund_id:
                raise L.PettyRuleError(f"ใบ {claim.form_id} ไม่ได้อยู่ในกองทุนนี้", 409)
            if claim.status != L.APPROVED:
                raise L.PettyRuleError(
                    f"ใบ {claim.form_id} สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)} "
                    f"ยังส่งเคลียร์ไม่ได้", 409)

        yymm = _yymm_bkk()
        _lock_round_numbers(db, _round_prefix(fund.branch_code, fund.division_code, yymm))
        batch = FinPettyBatch(
            fund_id=fund_id, remark=remark, status=L.BATCH_CLEAR_PENDING,
            batch_no=L.batch_no(fund.branch_code, fund.division_code, yymm,
                                _last_round_number(db, fund.branch_code, fund.division_code, yymm) + 1),
            total_amount=sum((c.amount for c in claims), _ZERO),
            submitted_by=actor, submitted_at=datetime.now(timezone.utc), clear_required_level=required_level,
        )
        db.add(batch)
        db.flush()
        for claim in claims:
            set_status(db, claim, L.CLEAR_PENDING, actor, "SUBMIT_ROUND",
                       fields={"batch_id": batch.id}, remark=batch.batch_no, commit=False)
    db.refresh(batch)
    return batch


def clear_approve_round(db: Session, batch: FinPettyBatch, actor: str) -> FinPettyBatch:
    """หัวหน้าอนุมัติเคลียร์ทั้งรอบ → ทุกใบเข้าคิวบัญชีตรวจ (สิทธิ์ตรวจที่ route ก่อนเรียก)"""
    with _all_or_nothing(db):
        _set_round_status(db, batch, L.BATCH_AWAITING_REVIEW)
        batch.clear_approved_by, batch.clear_approved_at = actor, datetime.now(timezone.utc)
        for claim in round_claims(db, batch.id):
            set_status(db, claim, L.AWAITING_REVIEW, actor, "CLEAR_APPROVE", remark=batch.batch_no, commit=False)
    db.refresh(batch)
    return batch


def clear_reject_round(db: Session, batch: FinPettyBatch, actor: str, reason: str) -> FinPettyBatch:
    """หัวหน้าไม่อนุมัติ → รอบจบ ใบกลับไปให้เจ้าของเงินสดแก้แล้วจัดรอบใหม่ (ยอดยังถูกกันไว้ เพราะจ่ายไปแล้ว)"""
    with _all_or_nothing(db):
        _set_round_status(db, batch, L.BATCH_CLEAR_REJECTED)
        batch.clear_approved_by, batch.clear_approved_at = actor, datetime.now(timezone.utc)
        batch.clear_reject_reason = reason
        for claim in round_claims(db, batch.id):
            set_status(db, claim, L.APPROVED, actor, "CLEAR_REJECT", fields={"batch_id": None}, remark=reason,
                       log_extra={"batch_no": batch.batch_no}, commit=False)
    db.refresh(batch)
    return batch


def review_pass(db: Session, claim: FinPettyClaim, actor: str, remark: Optional[str]) -> FinPettyClaim:
    """บัญชีตรวจผ่านทีละใบ · ใบสุดท้ายของรอบผ่านเมื่อไร รอบพร้อมตั้งเบิกทันที (ใบกับรอบลงพร้อมกัน)"""
    with _all_or_nothing(db):
        batch = lock_round(db, claim.batch_id) if claim.batch_id is not None else None
        out = set_status(db, claim, L.REVIEWED, actor, "ACC_PASS", fields={"review_remark": remark},
                         remark=remark, commit=False)
        if out.batch_id is not None:
            siblings = round_claims(db, out.batch_id)
            if batch is not None and batch.status == L.BATCH_AWAITING_REVIEW \
                    and all(c.status == L.REVIEWED for c in siblings):
                _set_round_status(db, batch, L.BATCH_REVIEWED)
    db.refresh(out)
    return out


def voucher_round(db: Session, batch: FinPettyBatch, actor: str, voucher_no: Optional[str],
                  voucher_date) -> FinPettyBatch:
    """บัญชีตั้งเบิกทั้งรอบ · นับยอดใหม่ เพราะเจ้าหน้าที่อาจแก้ยอดตอนบัญชีตีกลับ
    สถานะใบไม่เปลี่ยน แต่ลง log ทุกใบ ให้ประวัติของแต่ละใบเห็นว่าตั้งเบิกแล้ว"""
    with _all_or_nothing(db):
        _set_round_status(db, batch, L.BATCH_VOUCHERED)
        batch.voucher_no, batch.voucher_date = voucher_no, voucher_date
        batch.vouchered_by, batch.vouchered_at = actor, datetime.now(timezone.utc)
        claims = round_claims(db, batch.id)
        batch.total_amount = sum((c.amount for c in claims), _ZERO)
        for claim in claims:
            log(db, claim.id, "VOUCHER", actor, remark=batch.batch_no,
                changes={"voucher_no": voucher_no, "voucher_date": str(voucher_date)})
    db.refresh(batch)
    return batch


def pay_round(db: Session, batch: FinPettyBatch, actor: str, pay_date,
              pay_doc_no: Optional[str] = None) -> FinPettyBatch:
    """การเงินทำจ่ายคืนเจ้าของเงินสดทั้งรอบ → ปิดรอบและทุกใบ ยอดคืนเข้า available เอง"""
    with _all_or_nothing(db):
        _set_round_status(db, batch, L.BATCH_CLOSED)
        now = datetime.now(timezone.utc)
        batch.pay_date, batch.pay_doc_no, batch.paid_by, batch.paid_at = pay_date, pay_doc_no, actor, now
        batch.closed_by, batch.closed_at = actor, now
        for claim in round_claims(db, batch.id):
            set_status(db, claim, L.CLOSED, actor, "PAY_CLOSE", remark=batch.batch_no,
                       log_extra={"pay_date": str(pay_date), "pay_doc_no": pay_doc_no}, commit=False)
    db.refresh(batch)
    return batch


def edit_doc_numbers(db: Session, batch: FinPettyBatch, actor: str, wanted: dict) -> FinPettyBatch:
    """แก้เลขเอกสารที่พิมพ์ผิดหลังตั้งเบิก/ทำจ่าย (สถานะไม่เปลี่ยน) · wanted = เฉพาะช่องที่หน้าเว็บส่งมา

    ลง log EDIT_DOC_NUMBERS ทุกใบในรอบด้วยเวลาเดียวกัน ประวัติของใบเห็นการแก้ และประวัติรอบอ่านจากใบแรก
    (ใบในรอบที่ตั้งเบิกแล้วไม่หลุดออกจากรอบอีก)"""
    current = {k: getattr(batch, k) for k in L.ROUND_DOC_LABELS}
    diffs = L.doc_number_changes(batch.status, current, wanted)
    if not diffs:
        return batch
    remark = L.doc_changes_text(diffs)
    changes = {k: [None if v is None else str(v) for v in pair] for k, pair in diffs.items()}
    now = datetime.now(timezone.utc)
    with _all_or_nothing(db):
        for key, (_, new) in diffs.items():
            setattr(batch, key, new)
        for claim in round_claims(db, batch.id):
            db.add(FinPettyLog(claim_id=claim.id, action="EDIT_DOC_NUMBERS", action_by=actor,
                               changes=changes, remark=remark, created_at=now))
    db.refresh(batch)
    return batch


def cancel_claim(db: Session, claim: FinPettyClaim, actor: str, reason: str) -> FinPettyClaim:
    """ยกเลิกใบ · ใบที่บัญชีตรวจไม่ผ่าน (SENT_BACK) หลุดจากรอบ (ผู้ใช้สั่ง 22/12/2026)
    รอบนับยอดใหม่ · ใบที่เหลือผ่านหมดแล้ว → รอบพร้อมตั้งเบิก · ไม่เหลือใบ → รอบ CANCELLED (คนกด/เวลา/เหตุผล)
    ใบที่เคยถึงบัญชี ตั้ง cancel_alert_at ให้ขึ้นที่กระดิ่งหน้าบัญชี 30 วัน (22/12/2026)"""
    with _all_or_nothing(db):
        batch = lock_round(db, claim.batch_id) if claim.batch_id is not None else None
        fields = {"batch_id": None} if batch is not None else {}
        if claim.submitted_to_acc_at is not None or batch is not None:  # ใบเคยถึงบัญชี → เข้าคิวแจ้งบัญชี
            fields["cancel_alert_at"] = datetime.now(timezone.utc)
        out = set_status(db, claim, L.CANCELLED, actor, "CANCEL", fields=fields, remark=reason,
                         log_extra={"batch_no": batch.batch_no} if batch is not None else None, commit=False)
        if batch is not None:
            db.flush()
            rest = round_claims(db, batch.id)
            batch.total_amount = sum((c.amount for c in rest), _ZERO)
            if not rest:
                # รอบไม่เหลือใบ — ไม่ใช่หัวหน้าไม่อนุมัติ (หัวหน้าอนุมัติไปแล้ว ประวัติของหัวหน้าต้องคงเดิม)
                _set_round_status(db, batch, L.BATCH_CANCELLED)
                batch.closed_by, batch.closed_at = actor, datetime.now(timezone.utc)
                batch.clear_reject_reason = f"ยกเลิกทุกใบในรอบ: {reason}"
            elif batch.status == L.BATCH_AWAITING_REVIEW and all(c.status == L.REVIEWED for c in rest):
                _set_round_status(db, batch, L.BATCH_REVIEWED)
    db.refresh(out)
    return out


ACTIVITY_DAYS = 30
ACTIVITY_LOG_CAP = 2000  # แถว log ก่อนรวมกลุ่ม — รอบละหลายสิบใบ 30 วันยังไม่ถึง


def petty_activity(db: Session, days: int = ACTIVITY_DAYS) -> list[tuple[FinPettyLog, FinPettyClaim]]:
    """ความเคลื่อนไหวของใบที่เข้ารอบเคลียร์แล้ว (ผู้ใช้สั่ง 22/12/2026) — ทุก log ตั้งแต่ใบถูกส่งเคลียร์ครั้งแรก
    ทุกคนรวมฝ่ายบัญชี · ใหม่สุดก่อน · route รวมแถวที่ทำพร้อมกันทั้งรอบ (action+คน+เวลาเดียวกัน) เป็นแถวเดียว"""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    first_submit = (db.query(FinPettyLog.claim_id.label("claim_id"), func.min(FinPettyLog.id).label("first_id"))
                    .filter(FinPettyLog.action == "SUBMIT_ROUND").group_by(FinPettyLog.claim_id).subquery())
    return (db.query(FinPettyLog, FinPettyClaim)
            .join(FinPettyClaim, FinPettyClaim.id == FinPettyLog.claim_id)
            .join(first_submit, first_submit.c.claim_id == FinPettyLog.claim_id)
            .filter(FinPettyLog.id >= first_submit.c.first_id, FinPettyLog.created_at >= since)  # id เรียงตามที่ลงจริง
            .order_by(FinPettyLog.created_at.desc(), FinPettyLog.id.desc())
            .limit(ACTIVITY_LOG_CAP).all())


def batch_nos(db: Session, batch_ids) -> dict[int, str]:
    ids = {i for i in batch_ids if i is not None}
    if not ids:
        return {}
    return dict(db.query(FinPettyBatch.id, FinPettyBatch.batch_no).filter(FinPettyBatch.id.in_(ids)).all())


def rejoin_round(db: Session, claim: FinPettyClaim, actor: str) -> FinPettyClaim:
    """ใบที่บัญชีส่งกลับแล้วแก้ยอด (ผู้ใช้สั่ง 21/12/2026): เจ้าของเงินสดอนุมัติยอดใหม่แล้ว → กลับไปรอบัญชีตรวจในรอบเดิม
    ทางเดียวที่ APPROVED ไป AWAITING_REVIEW ได้ — ใบต้องยังอยู่ในรอบที่บัญชีตรวจอยู่ ไม่งั้นต้องจัดรอบตามปกติ
    (ALLOWED ไม่เปิดทางนี้ทั่วไป กันใบข้ามหัวหน้าอนุมัติเคลียร์) · ไม่ commit ให้ผู้เรียก commit พร้อมการอนุมัติ"""
    batch = get_round(db, claim.batch_id) if claim.batch_id is not None else None
    if claim.status != L.APPROVED or batch is None or batch.status != L.BATCH_AWAITING_REVIEW:
        raise L.PettyRuleError(f"ใบ {claim.form_id} กลับเข้ารอบเดิมไม่ได้ (รอบไม่ได้อยู่ที่บัญชีตรวจแล้ว)", 409)
    claim.status = L.AWAITING_REVIEW
    log(db, claim.id, "BACK_TO_ROUND", actor, changes={"from": L.APPROVED, "to": L.AWAITING_REVIEW},
        remark=batch.batch_no)
    return claim


def claim_logs(db: Session, claim_id: int) -> list[FinPettyLog]:
    """ประวัติของใบ เก่าสุดก่อน — หน้ารายละเอียดใบใช้บอกว่าใครทำอะไรเมื่อไร"""
    return (db.query(FinPettyLog).filter(FinPettyLog.claim_id == claim_id)
            .order_by(FinPettyLog.created_at, FinPettyLog.id).all())


ROUND_LOG_ACTIONS = ("VOUCHER", "PAY_CLOSE", "EDIT_DOC_NUMBERS")


def round_claim_logs(db: Session, batch_id: int, actions=ROUND_LOG_ACTIONS) -> list[FinPettyLog]:
    """log ระดับรอบที่ลงซ้ำทุกใบ (ตั้งเบิก จ่าย แก้เลขเอกสาร) — อ่านจากใบแรกพอ ไม่ต้องตัดตัวซ้ำ
    (ใบในรอบที่ตั้งเบิกแล้วไม่หลุดออกจากรอบอีก ใบแรกจึงมีครบทุกครั้ง)"""
    first = (db.query(func.min(FinPettyClaim.id)).filter(FinPettyClaim.batch_id == batch_id).scalar())
    if first is None:
        return []
    return (db.query(FinPettyLog)
            .filter(FinPettyLog.claim_id == first, FinPettyLog.action.in_(actions))
            .order_by(FinPettyLog.id).all())


def round_doc_edits(db: Session, batch_id: int) -> list[FinPettyLog]:
    """การแก้เลขเอกสารของรอบ เก่าสุดก่อน"""
    return round_claim_logs(db, batch_id, ("EDIT_DOC_NUMBERS",))


def set_dd(db: Session, claim: FinPettyClaim, dd_no: str, actor: str) -> FinPettyClaim:
    """เจ้าของเงินสดใส่เลข DD ก่อนรวมเป็นรอบ (ด่านส่งบัญชีบังคับ DD เมื่อยอดถึงเกณฑ์)
    · ใบที่บัญชีส่งกลับ ผู้เปิดใบแก้ได้ (route เช็กว่าใครแก้)"""
    if claim.status not in (L.APPROVED, L.SENT_BACK):
        raise L.PettyRuleError(
            f"ใส่เลข DD ได้เฉพาะใบที่อนุมัติจ่ายแล้วและยังไม่ส่งเคลียร์ หรือใบที่บัญชีส่งกลับ ใบนี้สถานะ "
            f"{L.STATUS_LABELS.get(claim.status, claim.status)}", 409)
    before = claim.dd_no
    claim.dd_no = dd_no
    log(db, claim.id, "SET_DD", actor, changes={"dd_no": [before, dd_no]})
    db.commit()
    db.refresh(claim)
    return claim


def set_wht(db: Session, claim: FinPettyClaim, wht_amount: Decimal, wht_base, wht_rate, actor: str) -> FinPettyClaim:
    """บัญชีใส่/แก้หัก ณ ที่จ่ายระหว่างตรวจใบ (ผู้ใช้สั่ง 14/12/2026) — ไม่กระทบวงเงิน (ยอดใบเท่าเดิม) มีผลกับยอดจ่ายสุทธิบนใบพิมพ์/Excel"""
    if claim.status != L.AWAITING_REVIEW:
        raise L.PettyRuleError(
            f"แก้หัก ณ ที่จ่ายได้เฉพาะใบที่รอบัญชีตรวจ ใบนี้สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)}", 409)
    amount = Decimal(str(claim.amount or 0))
    wht = Decimal(str(wht_amount)).quantize(Decimal("0.01"))
    if wht > amount:
        raise L.PettyRuleError("ยอดหัก ณ ที่จ่ายเกินยอดใบ", 422)
    if wht_base is not None and Decimal(str(wht_base)) > amount:
        raise L.PettyRuleError("ยอดก่อนหักเกินยอดใบ", 422)
    before = Decimal(str(claim.wht_amount or 0))
    detail = dict(claim.detail or {})
    if wht > 0 and wht_base and wht_rate:
        detail.update({"wht_base": float(wht_base), "wht_rate": float(wht_rate)})
    else:
        detail.pop("wht_base", None)
        detail.pop("wht_rate", None)
    claim.wht_amount = wht
    claim.wht_applicable = wht > 0
    claim.detail = detail
    log(db, claim.id, "SET_WHT", actor, changes={"wht_amount": [float(before), float(wht)]},
        remark=f"บัญชีแก้หัก ณ ที่จ่าย {before:,.2f} → {wht:,.2f} บาท")
    db.commit()
    db.refresh(claim)
    return claim


def set_debt_doc(db: Session, claim: FinPettyClaim, debt_doc_no: str, actor: str) -> FinPettyClaim:
    """เจ้าของเงินสดใส่เลขใบรับสภาพหนี้หลังโอนเงิน ก่อนรวมเป็นรอบ (ด่านส่งเคลียร์บังคับเมื่อมี พจร.)
    ช่วงเวลาเดียวกับ set_dd · ใบนั้นต้องมี พจร. หรือไม่ ผู้เรียกเช็กเอง"""
    if claim.status != L.APPROVED:
        raise L.PettyRuleError(
            f"ใส่เลขใบรับสภาพหนี้ได้เฉพาะใบที่อนุมัติจ่ายแล้วและยังไม่ส่งเคลียร์ ใบนี้สถานะ "
            f"{L.STATUS_LABELS.get(claim.status, claim.status)}", 409)
    before = claim.debt_doc_no
    claim.debt_doc_no = debt_doc_no
    log(db, claim.id, "SET_DEBT_DOC", actor, changes={"debt_doc_no": [before, debt_doc_no]},
        remark=L.debt_doc_change_text(before, debt_doc_no))
    db.commit()
    db.refresh(claim)
    return claim


# ---------------------------- ด่านซ้ำ: ดึงรายการที่อาจซ้ำ ----------------------------

from datetime import timedelta  # noqa: E402


def find_prior_items(db: Session, *, expense_type: str, keys: list[dict], days: int,
                     exclude_claim_id: Optional[int], head_passed_only: bool = False) -> list[dict]:
    """ดึงรายการของประเภทเดียวกันที่อาจซ้ำ — จำกัดด้วยช่วงวันและรถที่อยู่ในใบนี้เท่านั้น

    ไม่ดึงทั้งตาราง: ช่วงวันมาจากรายการในใบ (ปกติไม่กี่วัน) แล้วปล่อยให้ index
    (event_date, truck_code) กับ (ref_no, truck_code, truck_plate) ทำงาน
    ด่านเข้มมองย้อนได้ไกลกว่าด่านอ่อน จึงขยายช่วงด้วย `days` ที่ผู้เรียกส่งมา
    head_passed_only = นับเฉพาะใบที่ผ่านหัวหน้า/ผู้บริหารแล้ว — ด่านอนุมัติใช้ ใบที่เปิดซ้ำแล้วยังรอหัวหน้า
    ต้องไม่ไปขวางใบแรก (ผู้ใช้สั่ง 14/12/2026: ใบซ้ำรอกันเองจนบัญชีแนบสลิปไม่ได้)
    """
    if not keys:
        return []
    dates = [k["event_date"] for k in keys if k.get("event_date")]
    if not dates:
        return []
    low, high = min(dates) - timedelta(days=days), max(dates) + timedelta(days=days)
    codes = {L.normalize_code(k.get("truck_code")) for k in keys}
    plates = {L.normalize_plate(k.get("truck_plate")) for k in keys}
    refs = {str(k.get("ref_no") or "").strip() for k in keys if k.get("ref_no")}

    # ค่าว่างไม่ใช่คีย์: รายการไม่มีรถ (แท็กซี่/ทางด่วน) ต้องไม่ดึงรายการไม่มีรถของคนอื่นมาทั้งคลัง
    codes.discard(""); plates.discard("")
    drivers = {" ".join(str(k.get("driver_name") or "").split()).lower() for k in keys} - {""}

    rows = (db.query(FinPettyClaimItem, FinPettyClaim.form_id, FinPettyClaim.payee_name, FinPettyClaim.amount,
                     FinPettyClaim.driver_name)
            .join(FinPettyClaim, FinPettyClaim.id == FinPettyClaimItem.claim_id)
            .filter(FinPettyClaim.expense_type == expense_type,
                    _counted(L.NOT_COUNTED + (L.NOT_HEAD_PASSED if head_passed_only else ())),
                    FinPettyClaimItem.event_date >= low,
                    FinPettyClaimItem.event_date <= high)
            .filter(FinPettyClaim.id != exclude_claim_id if exclude_claim_id else True)
            .limit(2000)  # ขอบเขตกันหลุด — ปกติได้ไม่กี่สิบแถว
            .all())

    out = []
    for item, form_id, payee_name, amount, claim_driver in rows:
        # แถวไม่ระบุ พจส. = คนขับของใบ · ไม่มีทั้งคู่ (ค่าเดินทาง) = ผู้รับเงิน ซึ่งคือผู้เดินทาง
        driver = item.driver_name or claim_driver or payee_name
        same_truck = (L.normalize_code(item.truck_code) in codes
                      or L.normalize_plate(item.truck_plate) in plates)
        same_ref = (item.ref_no or "").strip() in refs
        same_driver = " ".join(str(driver or "").split()).lower() in drivers
        if not same_truck and not same_ref and not same_driver:
            continue
        out.append({"event_date": item.event_date, "truck_code": item.truck_code,
                    "truck_plate": item.truck_plate, "ref_no": item.ref_no, "form_id": form_id,
                    "driver_name": driver,
                    "payee_name": payee_name, "amount": float(amount) if amount is not None else None})
    return out


def month_sequence(db: Session, claim, items) -> dict[int, int]:
    """ใบชั่งเป็นใบที่เท่าไรของรถคันนั้นในเดือน (REQUIREMENT §3.1) — นับทุกใบของประเภทเดียวกันที่ไม่ถูกตีกลับ
    เรียงตามวันที่ชั่งแล้วลำดับแถว · คืน {item.id: ลำดับ}"""
    if not items:
        return {}
    months = {(i.event_date.year, i.event_date.month) for i in items if i.event_date}
    codes = {L.normalize_code(i.truck_code) for i in items if i.truck_code}
    if not months or not codes:
        return {}
    lows = [date(y, m, 1) for y, m in months]
    highs = [date(y + (m == 12), (m % 12) + 1, 1) - timedelta(days=1) for y, m in months]
    rows = (db.query(FinPettyClaimItem.id, FinPettyClaimItem.truck_code, FinPettyClaimItem.event_date,
                     FinPettyClaimItem.claim_id)
            .join(FinPettyClaim, FinPettyClaim.id == FinPettyClaimItem.claim_id)
            .filter(FinPettyClaim.expense_type == claim.expense_type,
                    _counted(),
                    FinPettyClaimItem.event_date >= min(lows),
                    FinPettyClaimItem.event_date <= max(highs))
            .limit(5000).all())
    counters: dict[tuple, int] = {}
    out: dict[int, int] = {}
    for row in sorted(rows, key=lambda r: (r.event_date, r.claim_id, r.id)):
        code = L.normalize_code(row.truck_code)
        if code not in codes:
            continue
        key = (code, row.event_date.year, row.event_date.month)
        counters[key] = counters.get(key, 0) + 1
        out[row.id] = counters[key]
    return out


def employee_names(db: Session, employee_ids) -> dict[str, str]:
    """ชื่อ-สกุลของพนักงานหลายคนในคำสั่งเดียว — ใบพิมพ์และหน้าจอขึ้นชื่อ ไม่ใช่รหัส · ไม่พบ = ไม่มีคีย์"""
    from models.user_model import User
    wanted = sorted({str(i) for i in employee_ids if i})
    if not wanted:
        return {}
    rows = (db.query(User.employee_id, User.firstname, User.lastname)
            .filter(User.employee_id.in_(wanted)).all())
    out: dict[str, str] = {}
    for emp, first, last in rows:
        name = " ".join(part for part in (first, last) if part and str(part).strip()).strip()
        if emp and name:
            out[str(emp)] = name
    return out


def department_names(db: Session, department_ids) -> dict[int, str]:
    """ชื่อแผนก (ไทย) ตาม department_id · ไม่มีในตาราง = ไม่มีใน dict"""
    wanted = {int(d) for d in department_ids if d is not None}
    if not wanted:
        return {}
    from models.user_model import Department
    rows = (db.query(Department.department_id, Department.department_name_th)
            .filter(Department.department_id.in_(wanted)).all())
    return {int(did): name for did, name in rows if name}


def employee_department(db: Session, employee_id: Optional[str]) -> Optional[int]:
    """แผนกของพนักงานจาก users · ไม่พบ = None"""
    if not employee_id:
        return None
    from models.user_model import User
    row = db.query(User.department_id).filter(User.employee_id == str(employee_id)).first()
    return row[0] if row else None


def payee_account(db: Session, employee_id: Optional[str]) -> Optional[dict]:
    """บัญชีรับเงินที่ใช้อยู่ (ACTIVE) ของพนักงานจาก master ของ Advance · ไม่มี/ปิดอยู่ = None
    master มีแต่บัญชีธนาคาร (KBANK) จึงเป็นชนิด bank เสมอ"""
    if not employee_id:
        return None
    from models.finance_model import FinPayeeAccount
    row = (db.query(FinPayeeAccount)
           .filter(FinPayeeAccount.employee_id == employee_id, FinPayeeAccount.status == "ACTIVE")
           .first())
    if row is None:
        return None
    return {"payee_account_type": "bank", "bank": row.bank, "account_no": row.account_no,
            "account_name": row.account_name}


def employee_email(db: Session, employee_id: Optional[str]) -> Optional[str]:
    """อีเมลของพนักงานจาก users — ไม่มีก็คืน None แล้วให้ตัวส่งข้ามไป ไม่ใช่ส่งที่อยู่ว่าง"""
    if not employee_id:
        return None
    from models.user_model import User
    row = (db.query(User.email)
           .filter(User.employee_id == employee_id)
           .first())
    return row[0] if row and row[0] else None
