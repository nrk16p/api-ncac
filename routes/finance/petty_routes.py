"""Finance — เบิกเงินสดย่อย.

auth ยังเป็นแบบเดียวกับ advance_routes (ไม่มี auth ที่ชั้นนี้ FE เป็นคนการ์ด) — ดู launch gate ใน spec
"""
import logging
import os
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from schemas.finance_petty_schema import ExpenseTypeUpdate, FundCreate, FundUpdate
from services.finance import advance_logic as adv_logic
from services.finance import permission_logic as perms
from services.finance import petty_logic as L
from services.finance.petty_cost_centers import expense_code_for
from services.finance import petty_repo as repo

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/finance/petty", tags=["Finance - Petty Cash"])


def _type_dict(t) -> dict:
    return {"code": t.code, "name_th": t.name_th, "atms_sku": t.atms_sku,
            "sort_order": t.sort_order, "is_active": t.is_active, "spec": t.spec}


def _fund_dict(f, names: dict | None = None, departments: dict | None = None) -> dict:
    return {"id": f.id, "branch_code": f.branch_code, "division_code": f.division_code,
            "holder_employee_id": f.holder_employee_id,
            "holder_name": (names or {}).get(f.holder_employee_id),
            "fund_limit": float(f.fund_limit) if f.fund_limit is not None else None,
            "claimer_department_id": f.claimer_department_id,
            "claimer_department_name": (departments or {}).get(f.claimer_department_id),
            "is_active": f.is_active}


def _funds_out(db: Session, rows) -> list[dict]:
    names = repo.employee_names(db, [f.holder_employee_id for f in rows])
    departments = repo.department_names(db, [f.claimer_department_id for f in rows])
    return [_fund_dict(f, names, departments) for f in rows]


_FUND_TAKEN = "สาขาและแผนกนี้มีวงเงินที่เปิดอยู่แล้ว ถ้าจะแยกวง ให้เลือกแผนกผู้เบิกให้ต่างจากวงเดิม"


@router.get("/expense-types")
def list_expense_types(active: bool = True, db: Session = Depends(get_db)):
    return [_type_dict(t) for t in repo.list_expense_types(db, active_only=active)]


@router.put("/expense-types/{code}")
def put_expense_type(code: str, payload: ExpenseTypeUpdate, db: Session = Depends(get_db)):
    data = payload.model_dump(exclude={"updated_by"})
    row = repo.upsert_expense_type(db, code, data, payload.updated_by or "")
    return _type_dict(row)


def _is_super(employee_id) -> bool:
    """ผู้ดูแล: เห็นและกดได้ทุกขั้นของเงินสดย่อยเหมือนเป็นทุกบทบาท
    - env PETTY_SUPERUSERS (รหัสพนักงานคั่นด้วย ,) สำหรับเครื่องทดสอบ (ผู้ใช้สั่ง 5/11/2026)
    - superadmin ของการเงิน (permission_logic.SUPERADMIN_EMPLOYEE_IDS = 670108) บน prod ด้วย
      (ผู้ใช้สั่ง 25/11/2026 "super admin เห็นทุกหน้า ดูและกดได้ทุกขั้น" ทั้งเงินสดย่อยและ Advance)"""
    eid = str(employee_id or "").strip()
    return bool(eid) and (eid in adv_logic.parse_id_list(os.getenv("PETTY_SUPERUSERS")) or perms.is_superadmin(eid))


@router.get("/funds")
def list_funds(holder: Optional[str] = Query(default=None), active: bool = True,
               db: Session = Depends(get_db)):
    if holder and _is_super(holder):
        holder = None  # ผู้ดูแลทดสอบเห็นทุกวงเงินในหน้าเจ้าของเงินสด
    return _funds_out(db, repo.list_funds(db, holder=holder, active_only=active))


@router.post("/funds", status_code=201)
def create_fund(payload: FundCreate, db: Session = Depends(get_db)):
    data = payload.model_dump(exclude={"updated_by"})
    try:
        fund = repo.create_fund(db, data, payload.updated_by or "")
        return _funds_out(db, [fund])[0]
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=_FUND_TAKEN)


@router.put("/funds/{fund_id}")
def update_fund(fund_id: int, payload: FundUpdate, db: Session = Depends(get_db)):
    data = payload.model_dump(exclude_unset=True, exclude={"updated_by"})
    try:
        fund = repo.update_fund(db, fund_id, data, payload.updated_by or "")
        return _funds_out(db, [fund])[0]
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except IntegrityError:
        # เปิดวงที่ปิดไว้ หรือเปลี่ยนแผนกผู้เบิกจนชนวงที่เปิดอยู่
        db.rollback()
        raise HTTPException(status_code=409, detail=_FUND_TAKEN)


# ---------------------------- claims ----------------------------

from schemas.finance_petty_schema import ClaimIn  # noqa: E402


def _item_dict(i) -> dict:
    return {"id": i.id, "line_no": i.line_no, "event_date": str(i.event_date),
            "truck_code": i.truck_code, "truck_plate": i.truck_plate, "truck_type": i.truck_type,
            "ref_no": i.ref_no, "qty": float(i.qty), "rate": float(i.rate),
            "amount": float(i.amount), "remark": i.remark, "driver_name": i.driver_name,
            "driver_role": i.driver_role, "tire_position": i.tire_position,
            "fleet": i.fleet, "driver_code": i.driver_code, "extra": i.extra or None}


def _needs_debt_doc(claim, items) -> bool:
    """มี พจร. ในใบ (แถวใดแถวหนึ่ง หรือหัวใบ) → ต้องมีเลขใบรับสภาพหนี้ก่อนส่งเคลียร์"""
    return validate.needs_debt_doc([{"driver_role": i.driver_role} for i in items], claim.detail)


def _claim_dict(c, items, names: dict | None = None) -> dict:
    names = names or {}
    return {
        "id": c.id, "form_id": c.form_id, "fund_id": c.fund_id, "expense_type": c.expense_type,
        "expense_date": str(c.expense_date),
        "period_from": str(c.period_from) if c.period_from else None,
        "period_to": str(c.period_to) if c.period_to else None,
        "driver_employee_id": c.driver_employee_id, "driver_name": c.driver_name,
        "payee_name": c.payee_name, "amount": float(c.amount), "dd_no": c.dd_no,
        "receipt_no": c.receipt_no, "wht_applicable": bool(c.wht_applicable),
        "wht_amount": float(c.wht_amount or 0), "net_amount": float(c.amount) - float(c.wht_amount or 0),
        "detail": c.detail or {}, "status": c.status, "created_by": c.created_by,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "cost_center": c.cost_center, "expense_code": c.expense_code,
        "created_by_name": names.get(c.created_by), "approved_by_name": names.get(c.approved_by),
        "head_approved_by": c.head_approved_by, "head_approved_by_name": names.get(c.head_approved_by),
        # TOA ให้เจ้าของเงินสดอนุมัติเอง ไม่มีขั้นหัวหน้า: ยังไม่อนุมัติ = ไม่มีชื่อหัวหน้า · อนุมัติแล้ว = ชื่อเดียวกับคนโอน
        "head_skipped": (c.status not in (L.PENDING_HEAD, *L.EXEC_STATUSES) and c.head_approved_by is None)
                        or (c.head_approved_by is not None and c.head_approved_by == c.approved_by),
        "head_approved_at": c.head_approved_at.isoformat() if c.head_approved_at else None,
        # ขั้นผู้บริหาร ค่าเดินทางยอดสูง (14/12/2026)
        "div_mgr_approved_by": c.div_mgr_approved_by, "div_mgr_approved_by_name": names.get(c.div_mgr_approved_by),
        "div_mgr_approved_at": c.div_mgr_approved_at.isoformat() if c.div_mgr_approved_at else None,
        "path_exec_approved_by": c.path_exec_approved_by, "path_exec_approved_by_name": names.get(c.path_exec_approved_by),
        "path_exec_approved_at": c.path_exec_approved_at.isoformat() if c.path_exec_approved_at else None,
        "approved_by": c.approved_by, "approved_at": c.approved_at.isoformat() if c.approved_at else None,
        "transfer_date": str(c.transfer_date) if c.transfer_date else None,
        "review_remark": c.review_remark, "return_reason": c.return_reason,
        "reviewed_by": c.reviewed_by,
        "reviewed_at": c.reviewed_at.isoformat() if c.reviewed_at else None,
        "submitted_to_acc_at": c.submitted_to_acc_at.isoformat() if c.submitted_to_acc_at else None,
        "cancel_alert_at": c.cancel_alert_at.isoformat() if c.cancel_alert_at else None,  # ยกเลิกหลังถึงบัญชี บัญชีเปิดดูได้
        "dup_override_reason": c.dup_override_reason, "batch_id": c.batch_id, "debt_doc_no": c.debt_doc_no,
        "needs_debt_doc": _needs_debt_doc(c, items),
        "items": [_item_dict(i) for i in items],
    }


def _reject_incomplete_rows(db: Session, expense_type: str, items: list[dict]) -> None:
    """ช่องที่ spec บังคับ (เลขที่บัตรชั่ง รถ ฯลฯ) ต้องครบตั้งแต่บันทึก ไม่ปล่อยให้ค้างถึงด่านอนุมัติ"""
    type_row = repo.get_expense_type(db, expense_type)
    if type_row is None:
        raise HTTPException(status_code=404, detail="ไม่พบประเภทการเบิกนี้ หรือถูกปิดใช้งานแล้ว")
    spec = type_row.spec or {}
    missing = validate.missing_item_fields(items, spec) + validate.future_dated_rows(items, L.bkk_today())
    if missing:
        raise HTTPException(status_code=422, detail={"error": "กรอกรายการไม่ครบ", "missing": missing})


@router.post("/claims", status_code=201)
def create_claim(payload: ClaimIn, db: Session = Depends(get_db), background: BackgroundTasks = None):
    body = payload.model_dump()
    items = body.pop("items")
    if body.pop("fund_override"):
        body["detail"] = {**(body.get("detail") or {}), "fund_override": True}
    _reject_incomplete_rows(db, payload.expense_type, items)
    _check_claim_rules(payload.expense_type, items)
    fund = repo.get_fund(db, payload.fund_id)
    if fund is not None and not L.division_allowed(payload.expense_type, fund.division_code):
        # เดิมคุมแค่ dropdown หน้าเว็บ ยิง API ตรงเปิดค่ายางบนวงเงินบัญชีได้ (เจอตอนทดสอบ 30/10)
        allowed = " ".join(L.EXPENSE_TYPE_DIVISIONS[payload.expense_type])
        raise HTTPException(status_code=422, detail=(
            f"ประเภทนี้เปิดได้เฉพาะวงเงินของแผนก {allowed} แต่วงเงินที่เลือกเป็นแผนก {fund.division_code}"))
    _require_locked_fund(db, payload, fund)
    status = _initial_status(db, payload.created_by, fund.holder_employee_id if fund else None, L.claim_total(items),
                             payload.expense_type)
    body["expense_code"] = body.get("expense_code") or expense_code_for(body.get("cost_center"), items)
    try:
        claim = repo.create_claim(db, body, items, actor=payload.created_by, status=status)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    _notify_next(db, claim, background)
    return _out(db, claim)


def _require_locked_fund(db: Session, payload: ClaimIn, fund) -> None:
    """วงเงินต้องเป็นวงที่ล็อกให้แผนก+สาขาของผู้เบิก (หรือวงเงินบัญชีสำรอง) — superadmin เครื่องทดสอบเลือกเองได้
    ใบที่ไม่ส่ง cost_center (ช่องทางเก่า) ไม่บังคับ เพราะไม่รู้แผนก"""
    # superadmin (670108) เลือกวงเงินเองได้บน prod ด้วย (ผู้ใช้สั่ง 16/11/2026 "ยกเว้นฉันที่เป็น superadmin")
    if fund is None or not payload.cost_center or _is_super(payload.created_by) or perms.is_superadmin(payload.created_by):
        return
    # ผู้เบิกกดยืนยันเลือกวงเงินอื่นเองบนหน้าเว็บ (Bew 2/12/2026) — ยังคุมแผนกตามประเภทที่ด่าน division_allowed ข้างบน
    if payload.fund_override:
        return
    want = L.locked_fund(repo.list_funds(db, active_only=True), payload.cost_center, payload.expense_type,
                         repo.employee_department(db, payload.created_by))
    if want is None:
        raise HTTPException(status_code=422, detail=(
            f"สาขาของ {payload.cost_center} ไม่มีวงเงินของแผนกนี้และไม่มีวงเงินบัญชีที่เบิกประเภทนี้ได้ ติดต่อฝ่ายบัญชี"))
    if want.id != fund.id:
        names = repo.employee_names(db, [want.holder_employee_id, fund.holder_employee_id])

        def label(f) -> str:
            holder = names.get(f.holder_employee_id) or f.holder_employee_id
            return f"{f.branch_code}/{f.division_code} ของ {holder}"
        raise HTTPException(status_code=422, detail=(
            f"ใบของแผนก {payload.cost_center} ต้องเบิกจากวงเงิน {label(want)} "
            f"ที่ระบบล็อกไว้ ไม่ใช่วงเงิน {label(fund)}"))


def _check_claim_rules(expense_type: str, items: list[dict]) -> None:
    """กติกาหัวใบที่ไม่ขึ้นกับ spec: เพดาน 2,000/ใบ · ค่าชั่งใบเดียวประเภทคนขับเดียว"""
    try:
        L.assert_claim_cap(L.claim_total(items))
        L.assert_single_driver_role(expense_type, items)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)


def _type_spec(db: Session, expense_type: Optional[str]) -> dict:
    type_row = repo.get_expense_type(db, expense_type) if expense_type else None
    return (type_row.spec if type_row else None) or {}


def _exec_steps(db: Session, expense_type: Optional[str], requester_id: str, amount, fresh: bool = True) -> list:
    """ขั้นผู้บริหารของใบนี้ (spec exec_approval ของประเภท + ยอดถึงเกณฑ์) · ว่าง = ทางเดิม"""
    if not exec_rules.needs_exec(_type_spec(db, expense_type), amount):
        return []
    people, mappings = repo.line_context(db, fresh=fresh)
    return exec_rules.plan(people, mappings, requester_id)


def _initial_status(db: Session, requester_id: str, holder_id: Optional[str], amount,
                    expense_type: Optional[str] = None) -> str:
    """ใบเริ่มที่ไหน: ค่าเดินทางยอดสูง → ผู้บริหาร (แทนหัวหน้า ไม่มีทางลัด TOA) ·
    TOA ให้เจ้าของเงินสดอนุมัติเองได้ → รอเจ้าของเงินสดเลย · ไม่ได้ → รอหัวหน้าก่อน"""
    steps = _exec_steps(db, expense_type, requester_id, amount)
    if steps:
        return _EXEC_STATUS_OF[steps[0]]
    if _holder_covers(db, requester_id, holder_id, amount):
        return L.PENDING_APPROVAL
    return L.PENDING_HEAD


def _holder_covers(db: Session, requester_id: str, holder_id: Optional[str], amount, fresh: bool = True) -> bool:
    people, mappings = repo.line_context(db, fresh=fresh)
    return clear.holder_covers(people, mappings, repo.toa_tiers(db), requester_id, holder_id, amount)


def _notify_next(db: Session, claim, background) -> None:
    """อีเมลคนที่ต้องกดต่อ: รอหัวหน้า → หัวหน้าตามสายงาน · ข้ามหัวหน้า → เจ้าของเงินสด · ขั้นผู้บริหาร → log อย่างเดียว"""
    if claim.status == L.PENDING_HEAD:
        _notify_heads(db, claim, background)
        return
    if claim.status in L.EXEC_STATUSES:
        _notify_exec(db, claim, background)
        return
    fund = repo.get_fund(db, claim.fund_id)
    holder_email = repo.employee_email(db, fund.holder_employee_id) if fund else None
    name = repo.employee_names(db, [claim.created_by]).get(claim.created_by)
    args = (claim.form_id, name, claim.amount, holder_email, True)
    if background is not None:
        background.add_task(mail.notify_head_approved, *args)
    else:
        mail.notify_head_approved(*args)


# เกณฑ์เตือน WHT: เจ้าเดียวกันจ่ายเกินนี้ต่อเดือน (ข้อ 13) — ตัวเลขเดียวกับ FE lib/finance/petty-wht.ts
WHT_MONTH_THRESHOLD = Decimal("1000")


@router.get("/claims/payee-month")
def payee_month(payee_name: str, month: str, exclude_claim_id: Optional[int] = None, db: Session = Depends(get_db)):
    """ยอดที่จ่ายให้เจ้านี้ในเดือน (YYYY-MM) — หน้าเปิดใบ/กล่องอนุมัติเตือนว่าควรหัก ณ ที่จ่ายเมื่อรวมแล้วเกิน 1,000"""
    out = repo.payee_month_total(db, payee_name, month, exclude_claim_id)
    return {"payee_name": payee_name, "month": month, "total": float(out["total"]), "count": out["count"],
            "threshold": float(WHT_MONTH_THRESHOLD)}


@router.get("/claims/route-preview")
def route_preview(created_by: str, fund_id: int, amount: Decimal = Query(ge=0), expense_type: Optional[str] = None,
                  db: Session = Depends(get_db)):
    """หน้าเปิดใบถามก่อนส่ง: ใบนี้จะไปหาใคร (เจ้าของเงินสดเลย หรือหัวหน้าระดับไหนก่อน) ตาม TOA
    exec_steps = ขั้นผู้บริหารของค่าเดินทางยอดสูง (ว่าง = ไม่เข้า) — มีแล้วไม่ใช้ทางลัด TOA"""
    fund = repo.get_fund(db, fund_id)
    holder_id = fund.holder_employee_id if fund else None
    people, mappings = repo.line_context(db, fresh=False)
    tiers = repo.toa_tiers(db)
    requester = people.get(created_by) or {}
    required = clear.toa_required_level(tiers, requester.get("level"), amount) if amount > 0 else None
    covers = amount > 0 and clear.holder_covers(people, mappings, tiers, created_by, holder_id, amount)
    holder_name = repo.employee_names(db, [holder_id]).get(holder_id) if holder_id else None
    exec_steps = _exec_steps(db, expense_type, created_by, amount, fresh=False) if amount > 0 else []
    return {"head_required": not covers and not exec_steps, "required_level": required,
            "exec_steps": exec_steps,
            "holder_employee_id": holder_id, "holder_name": holder_name,
            "over_cap": Decimal(str(amount)) > L.CLAIM_MAX_AMOUNT, "cap": float(L.CLAIM_MAX_AMOUNT)}


def _out(db: Session, claim) -> dict:
    names = repo.employee_names(db, [claim.created_by, claim.approved_by, claim.head_approved_by,
                                     claim.div_mgr_approved_by, claim.path_exec_approved_by])
    items = repo.claim_items(db, claim.id)
    body = _claim_dict(claim, items, names)
    seq = repo.month_sequence(db, claim, items)  # ใบที่เท่าไรของรถคันนั้นในเดือน (เฉพาะรายละเอียดใบ)
    for row in body["items"]:
        row["month_seq"] = seq.get(row["id"])
    return body


# ขอบเขตกันหลุดของคิวหัวหน้า (กรองสิทธิ์ใน Python ก่อนตัดหน้า) — ปกติใบรอหัวหน้าค้างพร้อมกันไม่กี่ร้อย
HEAD_QUEUE_CAP = 2000


@router.get("/claims")
def list_claims(employee_id: Optional[str] = None, holder: Optional[str] = None,
                status: Optional[str] = None, month: Optional[str] = None,
                head_approver: Optional[str] = None, head_approved_by: Optional[str] = None,
                team_head: Optional[str] = None, dept_of: Optional[str] = None,
                org_of: Optional[str] = None,
                limit: int = Query(default=50, le=200), offset: int = 0,
                db: Session = Depends(get_db)):
    """employee_id = ใบที่คนนั้นเปิด · holder = ทุกใบของกองทุนที่คนนั้นถือ · ไม่ส่งทั้งคู่ = ทุกใบ (บัญชี/การเงิน)
    head_approver = ใบรอหัวหน้าที่คนนั้นอนุมัติได้ (คิวหัวหน้า มี is_primary) · head_approved_by = ใบที่คนนั้นอนุมัติไปแล้ว
    team_head = ใบของลูกทีมคนนั้นทุกสถานะ ดูอย่างเดียว (ผู้ใช้สั่ง 26/11/2026) กรอง status/month ได้
    dept_of = ใบของคนแผนกเดียวกับคนนั้น รวมใบตัวเอง (4/12/2026) ทุกสถานะ ใบคนอื่นดูอย่างเดียว (ผู้ใช้สั่ง 2/12/2026)
    org_of = ทุกใบทั้งองค์กร เฉพาะผู้ดูแลทั้งองค์กร (L.ORG_ADMIN_IDS ผู้ใช้สั่ง 9/12/2026) คนอื่น 403"""
    def _names(rows):
        return repo.employee_names(db, [x for c in rows for x in (c.created_by, c.approved_by, c.head_approved_by,
                                                                  c.div_mgr_approved_by, c.path_exec_approved_by)])

    if team_head:
        rows, _ = repo.list_claims(db, fund_ids=None, created_by=None, status=status, month=month,
                                   limit=HEAD_QUEUE_CAP, offset=0, exclude_created_by=team_head)
        people, mappings = repo.line_context(db, fresh=False)
        is_super = _is_super(team_head)
        seen: dict = {}  # สิทธิ์ขึ้นกับผู้ขอเบิกอย่างเดียว คิดครั้งเดียวต่อคน
        team = []
        for c in rows:
            if c.created_by not in seen:
                seen[c.created_by] = is_super or clear.is_team_head(people, mappings, c.created_by, team_head)
            if seen[c.created_by]:
                team.append(c)
        page = team[offset:offset + limit]
        names = _names(page)
        return {"total": len(team), "items": [_claim_dict(c, repo.claim_items(db, c.id), names) for c in page]}

    if org_of:
        if not L.is_org_admin(org_of):
            raise HTTPException(status_code=403, detail="เฉพาะผู้ดูแลทั้งองค์กรเท่านั้น")
        rows, total = repo.list_claims(db, fund_ids=None, created_by=None, status=status, month=month,
                                       limit=limit, offset=offset)
        names = _names(rows)
        return {"total": total, "items": [_claim_dict(c, repo.claim_items(db, c.id), names) for c in rows]}

    if dept_of:
        people, _ = repo.line_context(db, fresh=False)
        peers = _dept_peers(people, dept_of) + [str(dept_of)]  # ทั้งแผนกต้องเห็นใบของฉันด้วย (ผู้ใช้สั่ง 4/12/2026)
        rows, total = repo.list_claims(db, fund_ids=None, created_by=None, status=status, month=month,
                                       limit=limit, offset=offset, created_by_in=peers)
        names = _names(rows)
        return {"total": total, "items": [_claim_dict(c, repo.claim_items(db, c.id), names) for c in rows]}

    if head_approver:
        queue = ",".join((L.PENDING_HEAD, *L.EXEC_STATUSES))
        pending, _ = repo.list_claims(db, fund_ids=None, created_by=None, status=queue, month=month,
                                      limit=HEAD_QUEUE_CAP, offset=0, exclude_created_by=head_approver)
        people, mappings = repo.line_context(db, fresh=False)
        holders = {f.id: f.holder_employee_id for f in repo.list_funds(db, active_only=False)}
        tiers = repo.toa_tiers(db)
        roles: dict = {}  # สิทธิ์ขึ้นกับผู้ขอเบิก + เจ้าของเงินสด + ยอด (ชั้น TOA) คิดครั้งเดียวต่อชุด
        is_super = _is_super(head_approver)
        mine = []
        for c in pending:
            if c.status in L.EXEC_STATUSES:
                key = ("exec", c.created_by, c.status)
                if key not in roles:
                    step = _EXEC_STEP_OF[c.status]
                    roles[key] = (True, True) if is_super else (
                        exec_rules.can_approve(people, mappings, c.created_by, step, head_approver),
                        exec_rules.is_notified(people, mappings, c.created_by, step, head_approver))
                if roles[key][0]:
                    mine.append((c, roles[key][1]))
                continue
            key = (c.created_by, holders.get(c.fund_id), c.amount)
            if key not in roles:
                roles[key] = (True, True) if is_super else _head_roles_in(people, mappings, c.created_by, key[1], head_approver, tiers, c.amount)
            if roles[key][0]:
                mine.append((c, roles[key][1]))
        page = mine[offset:offset + limit]
        names = _names([c for c, _ in page])
        items = []
        for c, primary in page:
            body = _claim_dict(c, repo.claim_items(db, c.id), names)
            body["is_primary"] = primary  # รอฉันอนุมัติ (ได้อีเมล) / อนุมัติแทนได้
            items.append(body)
        return {"total": len(mine), "items": items}

    fund_ids = [f.id for f in repo.list_funds(db, holder=holder)] if holder and not _is_super(holder) else None
    rows, total = repo.list_claims(db, fund_ids=fund_ids, created_by=employee_id, status=status,
                                   month=month, limit=limit, offset=offset, head_approved_by=head_approved_by)
    names = _names(rows)
    items = [_claim_dict(c, repo.claim_items(db, c.id), names) for c in rows]
    return {"total": total, "items": items}


@router.get("/claims/duplicate-check")
def duplicate_check(expense_type: str, event_date: str, truck_code: Optional[str] = None,
                    truck_plate: Optional[str] = None, ref_no: Optional[str] = None,
                    payee_name: Optional[str] = None,
                    exclude_claim_id: Optional[int] = None, db: Session = Depends(get_db)):
    """เตือนทันทีขณะกรอก — รับแถวเดียว คืน {hard, soft} ของแถวนั้น"""
    from datetime import date as _d
    try:
        parsed = _d.fromisoformat(event_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="วันที่ไม่ถูกต้อง")
    type_row = repo.get_expense_type(db, expense_type)
    spec = (type_row.spec if type_row else None) or {}
    row = {"event_date": parsed, "truck_code": truck_code, "truck_plate": truck_plate,
           "ref_no": ref_no, "payee_name": payee_name}
    hard_days = int(((spec.get("duplicate_check") or {}).get("hard") or {}).get("days", 365))
    prior = repo.find_prior_items(db, expense_type=expense_type, keys=[row], days=hard_days,
                                  exclude_claim_id=exclude_claim_id)
    return validate.split_duplicates([row], prior, spec)


def _claim_logs(db: Session, claim) -> list[dict]:
    """ประวัติใบพร้อมชื่อคนทำ (23/11/2026: เดิมไม่ส่ง FE เดาจากวันที่ในใบ ชื่อคนทำขึ้น "-") · ไม่ส่ง changes ดิบ"""
    rows = repo.claim_logs(db, claim.id)
    names = repo.employee_names(db, [r.action_by for r in rows])
    return [{"action": r.action, "actor": r.action_by, "actor_name": names.get(str(r.action_by or "")),
             "at": _iso(r.created_at), "remark": r.remark} for r in rows]


@router.get("/claims/{form_id}")
def get_claim(form_id: str, employee_id: Optional[str] = None, db: Session = Depends(get_db)):
    """employee_id = คนที่เปิดดู → can_head_approve บอกว่าคนนี้กดอนุมัติขั้นหัวหน้าได้ไหม (BFF ใช้ตัดสินสิทธิ์ดูด้วย)"""
    claim = repo.get_claim(db, form_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="ไม่พบใบเบิก")
    body = _out(db, claim)
    body["logs"] = _claim_logs(db, claim)
    # เลขรอบเคลียร์ไว้พิมพ์บนใบสำคัญจ่าย (ผู้ใช้สั่ง 21/12/2026) · ยังไม่เข้ารอบ = None
    batch = repo.get_round(db, claim.batch_id) if claim.batch_id else None
    body["batch_no"] = batch.batch_no if batch is not None else None
    if employee_id:
        body["can_head_approve"] = ((claim.status == L.PENDING_HEAD and _may_head_approve(db, claim, employee_id))
                                    or (claim.status in L.EXEC_STATUSES and _may_exec_approve(db, claim, employee_id)))
        body["can_team_view"] = _is_team_viewer(db, claim, employee_id)
        body["can_dept_view"] = _is_dept_viewer(db, claim, employee_id)
        body["can_dept_fix"] = claim.status in L.DEPT_FIXABLE and _is_dept_viewer(db, claim, employee_id)
        body["can_org_cancel"] = (L.is_org_admin(employee_id) and claim.status in L.ORG_CANCELLABLE
                                  and not L.paid_blocks_cancel(claim))
        # ปุ่มยกเลิก: ผู้ดูแลองค์กร หรือ ผู้เปิดใบ/คนแผนกเดียวกัน ตอนใบตีกลับ(ยังไม่จ่าย)/บัญชีส่งกลับ (22/12/2026)
        owner_side = (claim.status in L.OWNER_CANCELLABLE
                      and not L.paid_blocks_cancel(claim)
                      and (claim.created_by == employee_id or body["can_dept_view"]))
        body["can_cancel"] = bool(body["can_org_cancel"] or owner_side)
    # ตีกลับหลังจ่ายเงิน: ยอดเท่าเดิมกลับไปรอส่งเคลียร์เลย (หน้าเว็บใช้บอกปลายทาง · 22/12/2026)
    body["returned_after_pay"] = repo.returned_after_pay(db, claim)
    body["paid_amount"] = repo.paid_amount(db, claim)
    return body


def _dept_peers(people: dict, employee_id: str) -> list[str]:
    """คนแผนกเดียวกัน (ไม่รวมตัวเอง) · ไม่มีแผนก = ว่าง ไม่เห็นใบใคร"""
    dept = (people.get(str(employee_id)) or {}).get("department_id")
    if dept is None:
        return []
    return [eid for eid, p in people.items() if p.get("department_id") == dept and eid != str(employee_id)]


def _is_dept_viewer(db: Session, claim, employee_id: str, fresh: bool = False) -> bool:
    """คนแผนกเดียวกับผู้ขอเบิก ดูใบได้ทุกสถานะ ดูอย่างเดียว (BFF ใช้ตัดสินสิทธิ์ดูใบและไฟล์)
    fresh=True เมื่อใช้ตัดสินสิทธิ์กดที่ย้อนไม่ได้ (ยกเลิกใบ)"""
    people, _ = repo.line_context(db, fresh=fresh)
    return claim.created_by in _dept_peers(people, employee_id)


def _may_fix(db: Session, claim, employee_id: str) -> bool:
    """ใบตีกลับ/บัญชีส่งกลับ: ผู้เปิดใบ หรือคนแผนกเดียวกับผู้เปิดใบ แก้และส่งแทนกันได้ (ผู้ใช้สั่ง 16/12/2026)
    ใบยังเป็นของผู้เปิดใบ (สายอนุมัติ/วงเงินคิดจากผู้เปิด) · log บันทึกคนที่แก้จริง"""
    return claim.created_by == employee_id or (claim.status in L.DEPT_FIXABLE and _is_dept_viewer(db, claim, employee_id))


def _is_team_viewer(db: Session, claim, employee_id: str) -> bool:
    """หัวหน้าของผู้ขอเบิก ดูใบของลูกทีมได้ทุกสถานะ (BFF ใช้ตัดสินสิทธิ์ดูใบและไฟล์)"""
    if _is_super(employee_id):
        return True
    people, mappings = repo.line_context(db, fresh=False)  # ดูอย่างเดียว แคช 60 วิพอ ไม่ต้องโหลดสายงานทุกครั้งที่เปิดใบ
    return clear.is_team_head(people, mappings, claim.created_by, employee_id)


# ---------------------------- transitions ----------------------------

from datetime import datetime, timezone  # noqa: E402

from schemas.finance_petty_schema import ApproveIn, CancelIn, DdIn, DebtDocIn, HeadApproveIn, ReturnIn, ReviewIn, WhtIn  # noqa: E402
from services.finance import petty_clear as clear  # noqa: E402
from services.finance import petty_exec as exec_rules  # noqa: E402
from services.finance import petty_mail as mail  # noqa: E402
from services.finance import petty_validate as validate  # noqa: E402



def _gate(db: Session, claim, items, stage: str, attachments: dict, head_passed_only: bool = False) -> dict:
    """ด่านของใบนี้ตาม spec ของประเภท — BE เป็นผู้ตัดสิน ไม่เชื่อ FE"""
    type_row = repo.get_expense_type(db, claim.expense_type)
    spec = (type_row.spec if type_row else None) or {}
    item_dicts = [{"event_date": i.event_date, "truck_code": i.truck_code,
                   "truck_plate": i.truck_plate, "truck_type": i.truck_type,
                   "ref_no": i.ref_no, "rate": i.rate, "qty": i.qty,
                   "remark": i.remark,
                   # ค่าเดินทางไม่มีช่องคนขับ ผู้เดินทางคือผู้รับเงิน — ด่านอ่อน "คนเดิมใน 7 วัน" ต้องเทียบคนนี้
                   "driver_name": i.driver_name or claim.driver_name or claim.payee_name,
                   "driver_role": i.driver_role, "tire_position": i.tire_position,
                   # ใบค่าทางด่วน/ค่าเดินทางที่เปิดก่อนกรอกหลายแถว (8/12/2026) เก็บเส้นทางไว้ที่หัวใบ ไม่มี extra
                   "extra": i.extra or validate.legacy_item_extra(claim.detail),
                   "payee_name": claim.payee_name} for i in items]
    result = validate.validate_claim(
        {"amount": claim.amount, "dd_no": claim.dd_no, "receipt_no": claim.receipt_no,
         "expense_type": claim.expense_type, "detail": claim.detail or {},
         "payee_name": claim.payee_name, "driver_name": claim.driver_name},
        item_dicts, spec, stage, attachments or {})
    hard_days = int(((spec.get("duplicate_check") or {}).get("hard") or {}).get("days", 365))
    prior = repo.find_prior_items(db, expense_type=claim.expense_type, keys=item_dicts,
                                  days=hard_days, exclude_claim_id=claim.id, head_passed_only=head_passed_only)
    result["duplicates"] = validate.split_duplicates(item_dicts, prior, spec)
    return result


def _block_if_already_approved(db: Session, claim) -> None:
    """ขั้นหัวหน้า/ผู้บริหาร: รายการที่ใบอื่นผ่านอนุมัติไปแล้ว (ซ้ำเข้ม) กดอนุมัติไม่ได้ (ผู้ใช้สั่ง 14/12/2026)
    ไม่งั้นหัวหน้าอนุมัติทั้งสองใบ แล้วไปติดตอนเจ้าของเงินสดแนบสลิป · ซ้ำอ่อนปล่อยให้เจ้าของเงินสดตัดสินพร้อมเหตุผล"""
    _block_hard_duplicates(db, claim, repo.claim_items(db, claim.id))


_GATE_ITEM_KEYS = ("event_date", "truck_code", "truck_plate", "truck_type", "ref_no", "rate", "qty", "remark",
                   "driver_name", "driver_role", "tire_position", "extra")


def _block_hard_duplicates(db: Session, claim, items) -> None:
    gate = _gate(db, claim, items, validate.STAGE_APPROVE, {}, head_passed_only=True)
    hard = gate["duplicates"]["hard"]
    if hard:
        raise HTTPException(status_code=409, detail={
            "error": "รายการในใบนี้อนุมัติไปแล้วในใบอื่น อนุมัติซ้ำไม่ได้ ให้ตีกลับผู้เบิก",
            "duplicates": hard})


def _raise_if_blocked(gate: dict, *, check_duplicates: bool, override_reason,
                      notify=None) -> None:
    """notify = callable(kind, payload) สำหรับแจ้งเจ้าหน้าที่ก่อนจะโยน error ออกไป"""
    if gate["missing"]:
        if notify:
            notify("missing", gate["missing"])
        raise HTTPException(status_code=403, detail={"error": "เอกสารไม่ครบ อนุมัติไม่ได้",
                                                     "missing": gate["missing"]})
    if not check_duplicates:
        return
    dups = gate["duplicates"]
    if dups["hard"]:
        if notify:
            notify("duplicate", dups["hard"])
        raise HTTPException(status_code=409, detail={"error": "มีรายการที่เบิกไปแล้ว",
                                                    "duplicates": dups["hard"]})
    if dups["soft"] and not override_reason:
        if notify:
            notify("duplicate", dups["soft"])
        raise HTTPException(status_code=422,
                            detail={"error": "มีรายการที่อาจซ้ำ ยืนยันทับได้แต่ต้องระบุเหตุผล",
                                    "duplicates": dups["soft"]})


def _claim_or_404(db: Session, form_id: str):
    claim = repo.get_claim(db, form_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="ไม่พบใบเบิก")
    return claim


def _require_holder(db: Session, claim, employee_id: str):
    fund = repo.get_fund(db, claim.fund_id)
    if fund is not None and _is_super(employee_id):
        return fund
    if not L.is_fund_holder(fund, employee_id):
        raise HTTPException(status_code=403, detail="เฉพาะผู้อนุมัติของกองทุนนี้เท่านั้น")
    return fund


def _rule_error(exc: L.PettyRuleError) -> HTTPException:
    return HTTPException(status_code=exc.http_status, detail=str(exc))


def _head_roles_in(people: dict, mappings: dict, requester_id: Optional[str], holder_id: Optional[str],
                   employee_id: str, tiers: list = (), amount=None) -> tuple[bool, bool]:
    """(อนุมัติใบนี้ได้ไหม, เป็นคนที่ระบบส่งอีเมลหาไหม) — หัวหน้าของผู้ขอเบิก ใช้ engine เดียวกับ Advance
    แผนกเดียวกันก่อน · ระดับตามชั้น TOA ของยอดและสูงกว่าผู้ขอเบิก · ผู้ขอเบิกกดเองไม่ได้ (flow v3.2 7/11/2026)"""
    if not requester_id:
        return False, False
    if not clear.can_head(people, mappings, requester_id, holder_id, employee_id, tiers, amount):
        return False, False
    heads = clear.head_notify(people, mappings, requester_id, holder_id, tiers, amount)
    return True, any(str(p.get("employee_id")) == str(employee_id) for p in heads)


def _holder_of(db: Session, claim) -> Optional[str]:
    fund = repo.get_fund(db, claim.fund_id)
    return fund.holder_employee_id if fund else None


def _may_head_approve(db: Session, claim, employee_id: str) -> bool:
    if _is_super(employee_id):
        return True
    people, mappings = repo.line_context(db, fresh=True)  # ตัดสินสิทธิ์ต้องใช้สายงานล่าสุด
    return _head_roles_in(people, mappings, claim.created_by, _holder_of(db, claim), employee_id,
                          repo.toa_tiers(db), claim.amount)[0]


def _require_head(db: Session, claim, employee_id: str) -> None:
    if not _may_head_approve(db, claim, employee_id):
        raise HTTPException(status_code=403, detail="เฉพาะหัวหน้าของผู้ขอเบิกเท่านั้น")


_EXEC_STEP_OF = {L.PENDING_DIV_MGR: exec_rules.STEP_DIV_MGR, L.PENDING_PATH_EXEC: exec_rules.STEP_PATH_EXEC}
_EXEC_STATUS_OF = {step: status for status, step in _EXEC_STEP_OF.items()}
_EXEC_STEP_LABEL = {exec_rules.STEP_DIV_MGR: "ผู้จัดการฝ่าย", exec_rules.STEP_PATH_EXEC: "ผู้บริหารสายงาน"}


def _may_exec_approve(db: Session, claim, employee_id: str) -> bool:
    if claim.status not in L.EXEC_STATUSES:
        return False
    if _is_super(employee_id):
        return True
    people, mappings = repo.line_context(db, fresh=True)
    return exec_rules.can_approve(people, mappings, claim.created_by, _EXEC_STEP_OF[claim.status], employee_id)


def _require_exec(db: Session, claim, employee_id: str) -> None:
    if not _may_exec_approve(db, claim, employee_id):
        label = _EXEC_STEP_LABEL.get(_EXEC_STEP_OF.get(claim.status), "ผู้บริหาร")
        raise HTTPException(status_code=403, detail=f"เฉพาะ{label}ของผู้ขอเบิกเท่านั้น")


def _notify_exec(db: Session, claim, background=None) -> None:
    """ขั้นผู้บริหาร: อีเมลถึงคนที่ระบบแจ้ง (ไม่รวม exec_rules.NEVER_EMAIL) · ล้มก็ไม่กระทบใบ"""
    try:
        step = _EXEC_STEP_OF[claim.status]
        people, mappings = repo.line_context(db, fresh=False)
        _, notify = exec_rules.approvers(people, mappings, claim.created_by, step)
        emails = [repo.employee_email(db, p["employee_id"]) for p in notify]
        name = repo.employee_names(db, [claim.created_by]).get(claim.created_by)
    except Exception:  # noqa: BLE001
        logger.exception("petty exec notify failed: %s", claim.form_id)
        db.rollback()
        return
    args = (claim.form_id, _EXEC_STEP_LABEL[step], name, claim.amount, emails)
    if background is not None:
        background.add_task(mail.notify_exec_pending, *args)
    else:
        mail.notify_exec_pending(*args)


def _exec_approve(db: Session, claim, employee_id: str, background) -> dict:
    """กดขั้นผู้บริหาร → ขั้นถัดไป หรือครบแล้วไปรอเจ้าของเงินสด (คนกดคนสุดท้ายลง head_approved_by ให้หน้าจอ/ใบพิมพ์เดิม)"""
    _require_exec(db, claim, employee_id)
    _block_if_already_approved(db, claim)
    step = _EXEC_STEP_OF[claim.status]
    people, mappings = repo.line_context(db, fresh=True)
    nxt = exec_rules.next_step(exec_rules.plan(people, mappings, claim.created_by), step)
    prefix = "div_mgr" if step == exec_rules.STEP_DIV_MGR else "path_exec"
    fields = {f"{prefix}_approved_by": employee_id, f"{prefix}_approved_at": datetime.now(timezone.utc)}
    target = _EXEC_STATUS_OF[nxt] if nxt else L.PENDING_APPROVAL
    if target == L.PENDING_APPROVAL:
        fields["head_approved_by"] = employee_id
    try:
        out = repo.set_status(db, claim, target, employee_id, f"{step}_APPROVE", fields=fields)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    if target == L.PENDING_APPROVAL:
        fund = repo.get_fund(db, out.fund_id)
        holder_email = repo.employee_email(db, fund.holder_employee_id) if fund else None
        approver_name = repo.employee_names(db, [employee_id]).get(employee_id)
        args = (out.form_id, approver_name, out.amount, holder_email)
        if background is not None:
            background.add_task(mail.notify_head_approved, *args)
        else:
            mail.notify_head_approved(*args)
    else:
        _notify_exec(db, out, background)
    return _out(db, out)


def _notify_heads(db: Session, claim, background) -> None:
    """อีเมลหาหัวหน้าชั้นที่ต้องอนุมัติ (สาขาเดียวกันก่อน) — ไม่มีใครก็ข้าม ไม่ทำให้การเปิดใบล้ม"""
    try:
        people, mappings = repo.line_context(db, fresh=False)
        heads = clear.head_notify(people, mappings, claim.created_by, _holder_of(db, claim),
                                  repo.toa_tiers(db), claim.amount)
        emails = [repo.employee_email(db, p["employee_id"]) for p in heads]
        name = repo.employee_names(db, [claim.created_by]).get(claim.created_by)
    except Exception:  # noqa: BLE001 — อีเมลแจ้งเตือนห้ามทำให้ใบเปิดไม่ได้ (ใบ commit ไปแล้ว)
        logger.exception("petty head notify failed: %s", claim.form_id)
        db.rollback()
        return
    args = (claim.form_id, name, claim.amount, emails)
    if background is not None:
        background.add_task(mail.notify_head_pending, *args)
    else:
        mail.notify_head_pending(*args)


@router.get("/claims/{form_id}/approvers")
def claim_approvers(form_id: str, db: Session = Depends(get_db)):
    """ใบนี้รอใครกด — ผู้เปิดใบใช้ส่งลิงก์ขออนุมัติทาง LINE (แบบ Advance)
    รอหัวหน้า = คนที่ระบบส่งอีเมลหา (head_notify) · รอเจ้าของเงินสด = เจ้าของกองทุน · ขั้นอื่น step = None"""
    from services.finance import advance_repo
    claim = _claim_or_404(db, form_id)
    holder_id = _holder_of(db, claim)
    step, required, ids = None, None, []
    if claim.status == L.PENDING_HEAD:
        step = "head"
        people, mappings = repo.line_context(db, fresh=False)
        tiers = repo.toa_tiers(db)
        required = clear.toa_required_level(tiers, (people.get(claim.created_by) or {}).get("level"), claim.amount)
        ids = [str(p["employee_id"]) for p in
               clear.head_notify(people, mappings, claim.created_by, holder_id, tiers, claim.amount)]
    elif claim.status in L.EXEC_STATUSES:
        step = _EXEC_STEP_OF[claim.status].lower()  # div_mgr / path_exec
        people, mappings = repo.line_context(db, fresh=False)
        ids = [str(p["employee_id"]) for p in exec_rules.approvers(people, mappings, claim.created_by,
                                                                    _EXEC_STEP_OF[claim.status])[1]]
    elif claim.status == L.PENDING_APPROVAL:
        step = "holder"
        ids = [holder_id] if holder_id else []
    details = advance_repo.people_by_employee_id(db, ids)
    approvers = [{"employee_id": eid, **{k: (details.get(eid) or {}).get(k) for k in ("name", "position", "department")}}
                 for eid in dict.fromkeys(ids)]
    approvers.sort(key=lambda a: (a["name"] or "", a["employee_id"]))
    return {"form_id": claim.form_id, "status": claim.status, "step": step,
            "required_level": required, "approvers": approvers}


@router.post("/claims/{form_id}/head-approve")
def head_approve_claim(form_id: str, payload: HeadApproveIn, db: Session = Depends(get_db),
                       background: BackgroundTasks = None):
    """หัวหน้าของผู้ขอเบิกอนุมัติ → ใบไปรอเจ้าของเงินสดอนุมัติพร้อมโอน (ยังไม่ตัดวงเงิน)"""
    claim = _claim_or_404(db, form_id)
    if claim.status in L.EXEC_STATUSES:  # ขั้นผู้บริหารใช้ปุ่ม/endpoint เดียวกับหัวหน้า (14/12/2026)
        return _exec_approve(db, claim, payload.employee_id, background)
    if claim.status != L.PENDING_HEAD:
        raise _rule_error(L.PettyRuleError(
            f"ทำรายการนี้ไม่ได้ ใบนี้สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)} อยู่แล้ว", 409))
    _require_head(db, claim, payload.employee_id)
    _block_if_already_approved(db, claim)
    try:
        out = repo.set_status(db, claim, L.PENDING_APPROVAL, payload.employee_id, "HEAD_APPROVE",
                              fields={"head_approved_by": payload.employee_id})
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    fund = repo.get_fund(db, out.fund_id)
    holder_email = repo.employee_email(db, fund.holder_employee_id) if fund else None
    head_name = repo.employee_names(db, [payload.employee_id]).get(payload.employee_id)
    args = (out.form_id, head_name, out.amount, holder_email)
    if background is not None:
        background.add_task(mail.notify_head_approved, *args)
    else:
        mail.notify_head_approved(*args)
    return _out(db, out)


@router.put("/claims/{form_id}")
def update_claim(form_id: str, payload: ClaimIn, db: Session = Depends(get_db), background: BackgroundTasks = None):
    claim = _claim_or_404(db, form_id)
    if not _may_fix(db, claim, payload.created_by):
        raise HTTPException(status_code=403, detail="แก้ได้เฉพาะใบที่ตัวเองเปิด หรือใบตีกลับของคนแผนกเดียวกัน")
    body = payload.model_dump(exclude={"created_by", "fund_id", "expense_type", "fund_override"})
    items = body.pop("items")
    if body.get("cost_center") is None:
        body.pop("cost_center", None)  # FE เก่าไม่ส่งมา — คงรหัสเดิมไว้ ไม่ล้างทิ้ง
    body["expense_code"] = body.get("expense_code") or expense_code_for(body.get("cost_center") or claim.cost_center, items)
    _reject_incomplete_rows(db, claim.expense_type, items)
    _check_claim_rules(claim.expense_type, items)
    before = claim.status
    next_status = None
    same_total = L.claim_total(items) == Decimal(str(claim.amount or 0)).quantize(Decimal("0.01"))
    # บัญชีส่งกลับ (จ่ายเงินไปแล้ว): ยอดเท่าเดิม → ส่งตรงกลับบัญชี · ยอดเปลี่ยน → อนุมัติใหม่ตาม TOA ก่อน
    # เพราะเงินที่โอนไปแล้วไม่ตรงกับยอดใหม่ (ผู้ใช้สั่ง 21/12/2026) · ใบยังอยู่ในรอบเดิม อนุมัติแล้วกลับเข้ารอบ
    # เจ้าของเงินสดตีกลับหลังจ่าย (22/12/2026) ใช้กติกาเดียวกัน: ยอดเท่าเดิม → กลับไปรอส่งเคลียร์
    if same_total and repo.returned_after_pay(db, claim):
        # ตรวจด้วยหัวใบที่แก้มา ไม่ใช่ค่าเดิม — ผู้รับเงิน/คนขับเป็นส่วนหนึ่งของกุญแจกันซ้ำ
        header = SimpleNamespace(id=claim.id, expense_type=claim.expense_type, amount=claim.amount, **{
            k: body.get(k, getattr(claim, k)) for k in ("dd_no", "receipt_no", "detail", "payee_name", "driver_name")})
        _block_hard_duplicates(db, header, [SimpleNamespace(**{k: i.get(k) for k in _GATE_ITEM_KEYS}) for i in items])
        next_status = L.APPROVED
    elif claim.status != L.SENT_BACK or not same_total:
        next_status = _initial_status(db, claim.created_by, _holder_of(db, claim), L.claim_total(items),
                                      claim.expense_type)
    try:
        out = repo.update_draft(db, claim, body, items, actor=payload.created_by, next_status=next_status)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    if out.status in (L.PENDING_HEAD, L.PENDING_APPROVAL, *L.EXEC_STATUSES) and before != out.status:
        _notify_next(db, out, background)  # ส่งใหม่หลังถูกตีกลับ หรือแก้แล้วเริ่มอนุมัติใหม่
    return _out(db, out)


@router.post("/claims/{form_id}/approve")
def approve_claim(form_id: str, payload: ApproveIn, db: Session = Depends(get_db),
                  background: BackgroundTasks = None):
    claim = _claim_or_404(db, form_id)
    _require_holder(db, claim, payload.employee_id)
    # flow v3.2: ใบที่ยังรอหัวหน้า เจ้าของเงินสดโอนได้ก็ต่อเมื่อ TOA ให้อำนาจเขาเอง (ใบเก่าก่อนกติกานี้ก็เข้าทางนี้)
    head_skipped = False
    if claim.status == L.PENDING_HEAD:
        if not _holder_covers(db, claim.created_by, _holder_of(db, claim), claim.amount):
            raise HTTPException(status_code=409, detail="ใบนี้ยอดเกินอำนาจอนุมัติของเจ้าของเงินสด ต้องรอหัวหน้าอนุมัติก่อน")
        head_skipped = True
    items = repo.claim_items(db, claim.id)
    gate = _gate(db, claim, items, validate.STAGE_APPROVE, payload.attachments, head_passed_only=True)

    clerk_email = repo.employee_email(db, claim.created_by)
    approver_email = repo.employee_email(db, payload.employee_id)

    def _notify(kind: str, rows):
        # แจ้งทั้งเจ้าหน้าที่ผู้เปิดใบและผู้อนุมัติ — เจ้าหน้าที่คือคนที่ต้องแก้
        send = (mail.notify_gate_blocked if kind == "missing" else mail.notify_duplicate)
        if background is not None:
            background.add_task(send, claim.form_id, rows, clerk_email, approver_email)
        else:
            send(claim.form_id, rows, clerk_email, approver_email)

    # เลขใบรับสภาพหนี้ไม่บังคับตอนอนุมัติแล้ว (ผู้ใช้สั่ง 29/10/2026 "ทำหลังจากโอนเงินแล้วได้")
    # ส่งมาก็เก็บ · ไม่ส่งก็ใส่ทีหลังทาง /debt-doc · ด่านบังคับอยู่ตอนส่งเคลียร์
    debt_doc_no = (payload.debt_doc_no or "").strip() or claim.debt_doc_no

    _raise_if_blocked(gate, check_duplicates=True, override_reason=payload.dup_override_reason,
                      notify=_notify)

    # flow v2: อนุมัติ = จ่ายเงินในจังหวะเดียวกัน (สลิปโอนอยู่ในด่าน APPROVE อยู่แล้ว)
    # วันที่โอนย้อนหลังได้ (โอนไปก่อนแล้วค่อยกดอนุมัติ) แต่เป็นวันข้างหน้าไม่ได้ — รายงานยึดวันนี้ (ผู้ใช้สั่ง 7/11/2026)
    if payload.transfer_date and payload.transfer_date > L.bkk_today():
        raise HTTPException(status_code=422, detail="วันที่โอนเป็นวันข้างหน้าไม่ได้ ใส่วันที่โอนจริง")
    fields = {"approved_by": payload.employee_id, "transfer_date": payload.transfer_date or L.bkk_today(),
              "debt_doc_no": debt_doc_no}
    if payload.dup_override_reason:
        fields["dup_override_reason"] = payload.dup_override_reason
    if not claim.head_approved_by:
        # ข้ามขั้นหัวหน้าตาม TOA → เจ้าของเงินสดเป็นหัวหน้าผู้อนุมัติของใบนี้ด้วย (หน้าจอ/ประวัติเห็นชื่อเขา)
        fields.update({"head_approved_by": payload.employee_id, "head_approved_at": datetime.now(timezone.utc)})
    try:
        if head_skipped:
            repo.set_status(db, claim, L.PENDING_APPROVAL, payload.employee_id, "HEAD_SKIP_TOA", commit=False,
                            log_extra={"head_skipped": "TOA"})
        out = repo.set_status(db, claim, L.APPROVED, payload.employee_id, "APPROVE", fields=fields,
                              commit=claim.batch_id is None)
        if out.batch_id is not None:
            # ใบที่บัญชีส่งกลับแล้วแก้ยอด (21/12/2026): อนุมัติยอดใหม่แล้วกลับเข้ารอบเดิมที่บัญชีตรวจอยู่ ไม่ต้องจัดรอบใหม่
            out = repo.rejoin_round(db, out, payload.employee_id)
            db.commit()
            db.refresh(out)
    except L.PettyRuleError as exc:
        db.rollback()
        raise _rule_error(exc)
    return _out(db, out)


@router.post("/claims/{form_id}/return")
def return_claim(form_id: str, payload: ReturnIn, db: Session = Depends(get_db),
                 background: BackgroundTasks = None):
    claim = _claim_or_404(db, form_id)
    # ล็อกแถวและอ่านสถานะล่าสุด: ส่งเคลียร์พร้อมกับตีกลับ ต้องไม่เหลือใบตีกลับค้างอยู่ในรอบ
    db.refresh(claim, with_for_update=True)
    action = "RETURN"
    if claim.status == L.PENDING_HEAD:  # ขั้นหัวหน้า: หัวหน้าตีกลับ (เจ้าของเงินสดยังไม่ถึงคิว)
        _require_head(db, claim, payload.employee_id)
        action = "HEAD_RETURN"
    elif claim.status in L.EXEC_STATUSES:  # ผู้บริหารตีกลับ
        _require_exec(db, claim, payload.employee_id)
        action = f"{_EXEC_STEP_OF[claim.status]}_RETURN"
    else:
        _require_holder(db, claim, payload.employee_id)
        if claim.status == L.APPROVED:  # จ่ายแล้วแต่ต้องแก้ เช่น หัวหน้าไม่อนุมัติเคลียร์ (ผู้ใช้สั่ง 22/12/2026)
            action = "CLEAR_RETURN"
    clerk_email = repo.employee_email(db, claim.created_by)
    try:
        out = repo.set_status(db, claim, L.RETURNED, payload.employee_id, action,
                              fields={"return_reason": payload.reason}, remark=payload.reason)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    if background is not None:
        background.add_task(mail.notify_returned, out.form_id, payload.reason, clerk_email)
    else:
        mail.notify_returned(out.form_id, payload.reason, clerk_email)
    return _out(db, out)


@router.post("/claims/{form_id}/cancel")
def cancel_claim(form_id: str, payload: CancelIn, db: Session = Depends(get_db)):
    """ผู้เปิดใบยกเลิกเอง (ผู้ใช้สั่ง 4/12/2026) — เฉพาะใบที่ถูกตีกลับมาอยู่กับผู้เปิด ยังไม่จ่ายเงิน
    ใบที่ถึงหัวหน้า/เจ้าของเงินสดแล้ว ต้องให้เขาตีกลับก่อน · ยกเลิกแล้วจบใบ แก้/ส่งใหม่ไม่ได้
    ผู้ดูแลทั้งองค์กร (ผู้ใช้สั่ง 9/12/2026) ยกเลิกใบของใครก็ได้ที่ยังไม่จ่ายเงิน (L.ORG_CANCELLABLE)
    ใบที่บัญชีตรวจไม่ผ่าน (SENT_BACK) ยกเลิกได้ ถือว่ายังไม่ได้ทำจ่าย (ผู้ใช้สั่ง 22/12/2026) — ใบหลุดจากรอบ"""
    claim = _claim_or_404(db, form_id)
    # เคยอนุมัติจ่ายแล้วแต่กลับไปอนุมัติใหม่ (แก้ยอด) ยังยกเลิกไม่ได้ · SENT_BACK / ตีกลับหลังหัวหน้าไม่อนุมัติเคลียร์ ยกเลิกได้
    if L.paid_blocks_cancel(claim):
        raise HTTPException(status_code=409, detail="ใบนี้เจ้าของเงินสดจ่ายเงินไปแล้ว ยกเลิกไม่ได้ ต้องเคลียร์ตามรอบ")
    if L.is_org_admin(payload.employee_id):
        if claim.status not in L.ORG_CANCELLABLE:
            raise HTTPException(status_code=409, detail=(
                f"ใบนี้สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)} ยกเลิกไม่ได้ "
                "ยกเลิกได้เฉพาะใบที่ยังไม่อนุมัติจ่าย (รอหัวหน้า / รอเจ้าของเงินสด / ตีกลับ) หรือบัญชีตรวจไม่ผ่าน"))
    else:
        # ผู้เปิดใบ หรือคนแผนกเดียวกัน (ผู้ใช้สั่ง 22/12/2026 กติกาเดียวกับสิทธิ์แก้ใบ) · log เก็บคนกดจริง
        if claim.created_by != payload.employee_id and not _is_dept_viewer(db, claim, payload.employee_id, fresh=True):
            raise HTTPException(status_code=403, detail="ยกเลิกได้เฉพาะใบของคุณหรือของคนแผนกเดียวกัน")
        if claim.status not in L.OWNER_CANCELLABLE:
            raise HTTPException(status_code=409, detail=(
                f"ใบนี้สถานะ {L.STATUS_LABELS.get(claim.status, claim.status)} ยกเลิกไม่ได้ "
                "ยกเลิกได้เฉพาะใบที่ถูกตีกลับหรือบัญชีส่งกลับ ถ้าใบอยู่ที่ผู้อนุมัติ ให้เขาตีกลับก่อน"))
    try:
        out = repo.cancel_claim(db, claim, payload.employee_id, payload.reason.strip())
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    body = _out(db, out)
    # ใบที่เคยถึงบัญชี: ข้อความสำเร็จรูปให้คนกดส่งแจ้งบัญชีทาง LINE (แบบ RC Alert)
    body["alert_text"] = _alert_text(db, [(out, repo.claim_logs(db, out.id)[-1])]) if out.cancel_alert_at else None
    return body


def _alert_rows(db: Session, pairs) -> list[dict]:
    names = repo.employee_names(db, [lg.action_by for _, lg in pairs if lg is not None])
    rows = []
    for c, lg in pairs:
        changes = (lg.changes if lg is not None else None) or {}
        by = lg.action_by if lg is not None else None
        rows.append({
            "form_id": c.form_id, "amount": float(c.amount or 0), "batch_no": changes.get("batch_no"),
            "reason": lg.remark if lg is not None else None,
            "cancelled_by": by, "cancelled_by_name": names.get(by) if by else None,
            # เวลาเดียวกับที่ใช้เรียง (cancel_alert_at) — หน้าเว็บจำว่าอ่านถึงเวลาไหน ต้องไม่ย้อนเวลา
            "cancelled_at": c.cancel_alert_at or (lg.created_at if lg is not None else None),
            "link": mail._claim_url(c.form_id),
        })
    return rows


def _alert_text(db: Session, pairs) -> str:
    return L.cancel_alert_text(_alert_rows(db, pairs))


# action ที่ remark เก็บเลขรอบ ไม่ใช่ข้อความของคน
_BATCH_REMARK_ACTIONS = ("SUBMIT_ROUND", "CLEAR_APPROVE", "VOUCHER", "PAY_CLOSE")


@router.get("/activity")
def petty_activity(employee_id: str, db: Session = Depends(get_db)):
    """ความเคลื่อนไหวของใบที่เข้ารอบเคลียร์แล้ว 30 วันล่าสุด (ผู้ใช้สั่ง 22/12/2026) — กระดิ่งหน้างานเงินสดย่อยของบัญชี
    ทุก action ทุกคน · ทำพร้อมกันทั้งรอบ (action+คน+เวลาเดียวกัน) รวมเป็นแถวเดียว · แจ้งอย่างเดียว · ฝ่ายบัญชี/การเงินเท่านั้น"""
    _finance_only(db, employee_id)
    pairs = repo.petty_activity(db)
    rounds = repo.batch_nos(db, [c.batch_id for _, c in pairs])
    groups: dict[tuple, dict] = {}
    for lg, c in pairs:
        key = (lg.action, lg.action_by, lg.created_at)
        changes = lg.changes or {}
        batch_no = (changes.get("batch_no") or (lg.remark if lg.action in _BATCH_REMARK_ACTIONS else None)
                    or rounds.get(c.batch_id))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "key": f"{lg.action}|{lg.action_by or ''}|{_iso(lg.created_at)}",
                "action": lg.action, "actor": lg.action_by, "at": _iso(lg.created_at),
                "batch_no": batch_no, "form_ids": [], "amount": 0.0,
                "remark": None if lg.action in _BATCH_REMARK_ACTIONS else lg.remark,
            }
        if c.form_id not in g["form_ids"]:
            g["form_ids"].append(c.form_id)
            g["amount"] += float(c.amount or 0)
        g["batch_no"] = g["batch_no"] or batch_no
    items = list(groups.values())[:ACTIVITY_ITEM_CAP]
    names = repo.employee_names(db, [i["actor"] for i in items if i["actor"]])
    for i in items:
        i["actor_name"] = names.get(i["actor"]) if i["actor"] else None
        i["count"] = len(i["form_ids"])
    return {"items": items}


ACTIVITY_ITEM_CAP = 300


def _finance_only(db: Session, employee_id: Optional[str]) -> str:
    eid = str(employee_id or "").strip()
    if not (eid and (_is_super(eid) or perms.is_superadmin(eid) or _is_finance_staff(db, eid))):
        raise HTTPException(status_code=403, detail="เฉพาะฝ่ายบัญชี/การเงินเท่านั้น")
    return eid


@router.post("/claims/{form_id}/dd")
def set_claim_dd(form_id: str, payload: DdIn, db: Session = Depends(get_db)):
    """เจ้าของเงินสดใส่เลข DD ระหว่างรอส่งเคลียร์ — ด่านตอนรวมรอบบังคับ DD เมื่อยอดถึงเกณฑ์ของประเภท
    ใบที่บัญชีส่งกลับ: ผู้เปิดใบ หรือคนแผนกเดียวกัน แก้เลข DD ได้ แล้วส่งกลับบัญชี (ผู้ใช้สั่ง 16/12/2026)"""
    claim = _claim_or_404(db, form_id)
    if claim.status == L.SENT_BACK:
        if not _may_fix(db, claim, payload.employee_id):
            raise HTTPException(status_code=403, detail="ใบที่บัญชีส่งกลับ แก้เลข DD ได้เฉพาะผู้เปิดใบหรือคนแผนกเดียวกัน")
    else:
        _require_holder(db, claim, payload.employee_id)
    try:
        out = repo.set_dd(db, claim, payload.dd_no.strip(), payload.employee_id)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _out(db, out)


@router.post("/claims/{form_id}/debt-doc")
def set_claim_debt_doc(form_id: str, payload: DebtDocIn, db: Session = Depends(get_db)):
    """เจ้าของเงินสดใส่เลขใบรับสภาพหนี้หลังโอนเงิน (ช่วงเดียวกับ /dd) — ใบที่มี พจร. เท่านั้น
    ด่านตอนรวมรอบบังคับเลขนี้ ไม่ใช่ด่านอนุมัติ (ผู้ใช้สั่ง 29/10/2026)"""
    try:
        number = L.clean_debt_doc_no(payload.debt_doc_no)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    claim = _claim_or_404(db, form_id)
    _require_holder(db, claim, payload.employee_id)
    if not _needs_debt_doc(claim, repo.claim_items(db, claim.id)):
        raise HTTPException(status_code=409, detail="ใบนี้ไม่มี พจร. ไม่ต้องใส่เลขใบรับสภาพหนี้")
    try:
        out = repo.set_debt_doc(db, claim, number, payload.employee_id)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _out(db, out)


@router.post("/claims/{form_id}/wht")
def set_claim_wht(form_id: str, payload: WhtIn, db: Session = Depends(get_db)):
    """บัญชีใส่/แก้หัก ณ ที่จ่ายตอนตรวจใบ (feedback 14/12/2026 ผู้เบิกไม่ใส่ WH บัญชีเติมเองได้ ไม่ต้องส่งกลับ)"""
    eid = payload.employee_id.strip()
    if not (_is_super(eid) or perms.is_superadmin(eid) or _is_finance_staff(db, eid)):
        raise HTTPException(status_code=403, detail="เฉพาะฝ่ายบัญชี/การเงินเท่านั้น")
    claim = _claim_or_404(db, form_id)
    try:
        out = repo.set_wht(db, claim, payload.wht_amount, payload.wht_base, payload.wht_rate, eid)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _out(db, out)


def _snapshot_dd(db: Session, claim) -> None:
    """เก็บรายละเอียด DD ที่ดึงได้ตอนส่งบัญชี เพื่อให้ใบที่ส่งไปแล้วไม่เปลี่ยนตามที่ ATMS แก้ย้อนหลัง

    ล้มเหลวไม่ทำให้การส่งบัญชีล้ม — DD เป็นข้อมูลอ้างอิง ไม่ใช่เงื่อนไขของการส่ง
    """
    if not claim.dd_no:
        return
    try:
        from datetime import datetime as _dt

        from services.finance import petty_atms
        type_row = repo.get_expense_type(db, claim.expense_type)
        spec = ((type_row.spec if type_row else None) or {}).get("atms", {})
        dd = petty_atms.fetch_dd(claim.dd_no, atms_spec=spec)
        if not dd.get("found"):
            return
        claim.dd_snapshot = {
            "fetched_at": _dt.now(timezone.utc).isoformat(),
            "dd_no": dd["dd_no"], "received_date": dd["received_date"],
            "warehouse": dd["warehouse"], "supplier": dd["supplier"],
            "total": float(dd["total"]), "unit": dd["unit"], "vat": dd["vat"],
            "lines": [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in line.items()}
                      for line in dd["lines"]],
        }
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()  # ไม่งั้น session ค้างสถานะ PendingRollback แล้วคำตอบที่ส่งกลับพังทั้งที่สถานะเปลี่ยนไปแล้ว
        logger.warning("DD snapshot failed for %s: %s", claim.form_id, exc)


@router.post("/claims/{form_id}/review")
def review_claim(form_id: str, payload: ReviewIn, db: Session = Depends(get_db)):
    """บัญชีตรวจทีละใบ — ผ่าน หรือตีกลับให้เจ้าหน้าที่ผู้เปิดใบแก้ (แก้แล้วส่งตรงกลับบัญชี)"""
    claim = _claim_or_404(db, form_id)
    if payload.action == "SEND_BACK":
        if not payload.remark:
            raise HTTPException(status_code=422, detail="ส่งกลับต้องระบุเหตุผล")
        try:
            out = repo.set_status(db, claim, L.SENT_BACK, payload.employee_id, "SEND_BACK",
                                  fields={"review_remark": payload.remark}, remark=payload.remark)
        except L.PettyRuleError as exc:
            raise _rule_error(exc)
        return _out(db, out)
    if claim.status != L.AWAITING_REVIEW:
        raise HTTPException(status_code=409,
                            detail=f"ตรวจได้เฉพาะใบที่รอบัญชีตรวจ ใบนี้สถานะ "
                                   f"{L.STATUS_LABELS.get(claim.status, claim.status)}")
    # PASS: ใบเป็น "ตรวจผ่าน รอตั้งเบิก" · ใบสุดท้ายของรอบผ่านเมื่อไร รอบพร้อมตั้งเบิก
    try:
        out = repo.review_pass(db, claim, payload.employee_id, payload.remark)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _out(db, out)


# ---------------------------- ยอดคงเหลือ และรอบคืนยอด ----------------------------

from decimal import Decimal  # noqa: E402

from models.finance_petty_model import FinPettyBatch  # noqa: E402
from schemas.finance_petty_schema import (  # noqa: E402
    DocNumbersIn, PayIn, RoundActionIn, RoundIn, RoundRejectIn, VoucherIn,
)
from services.finance import petty_clear as clear  # noqa: E402


@router.get("/funds/{fund_id}/balance")
def fund_balance(fund_id: int, db: Session = Depends(get_db)):
    try:
        bal = repo.fund_balance(db, fund_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in bal.items()}


def _iso(value):
    return value.isoformat() if value is not None else None


def _round_dict(db: Session, b, fund=None, claims=None, names: dict | None = None,
                claim_count: Optional[int] = None) -> dict:
    fund = fund or repo.get_fund(db, b.fund_id)
    holder = fund.holder_employee_id if fund else None
    named = clear.clear_named(fund)
    names = names if names is not None else repo.employee_names(
        db, [holder, b.submitted_by, b.clear_approved_by, b.vouchered_by, b.paid_by, *named])
    body = {
        "id": b.id, "batch_no": b.batch_no, "fund_id": b.fund_id, "status": b.status,
        "status_label": L.BATCH_STATUS_LABELS.get(b.status, b.status),
        "branch_code": fund.branch_code if fund else None, "division_code": fund.division_code if fund else None,
        "holder_employee_id": holder, "holder_name": names.get(holder),
        "total_amount": float(b.total_amount), "remark": b.remark,
        "submitted_by": b.submitted_by, "submitted_at": _iso(b.submitted_at),
        "clear_required_level": b.clear_required_level,
        # กองที่กำหนดผู้อนุมัติเคลียร์ไว้ — ว่าง = ตามสายงาน (ดู clear_required_level)
        "clear_named": [{"employee_id": eid, "name": names.get(eid)} for eid in named],
        "clear_approved_by": b.clear_approved_by, "clear_approved_by_name": names.get(b.clear_approved_by),
        "clear_approved_at": _iso(b.clear_approved_at), "clear_reject_reason": b.clear_reject_reason,
        "voucher_no": b.voucher_no, "voucher_date": _iso(b.voucher_date),
        "vouchered_by": b.vouchered_by, "vouchered_at": _iso(b.vouchered_at),
        "pay_date": str(b.pay_date) if b.pay_date else None, "pay_doc_no": b.pay_doc_no,
        "paid_by": b.paid_by, "paid_at": _iso(b.paid_at),
        "closed_by": b.closed_by, "closed_at": _iso(b.closed_at),
    }
    if claims is not None:
        body["claim_count"] = len(claims)
    elif claim_count is not None:
        body["claim_count"] = claim_count
    return body


def _round_rows(db: Session, batches) -> list[dict]:
    """แถวของรายการรอบ — กองทุน ชื่อ และจำนวนใบดึงทีเดียวทั้งหน้า (เดิมดึงทีละแถว)"""
    funds = repo.funds_by_id(db, {b.fund_id for b in batches})
    counts = repo.round_claim_counts(db, [b.id for b in batches])
    holders = [funds[b.fund_id].holder_employee_id for b in batches if b.fund_id in funds]
    named = [eid for f in funds.values() for eid in clear.clear_named(f)]
    names = repo.employee_names(db, holders + named + [x for b in batches for x in (
        b.submitted_by, b.clear_approved_by, b.vouchered_by, b.paid_by)])
    return [_round_dict(db, b, fund=funds.get(b.fund_id), names=names, claim_count=counts.get(b.id, 0))
            for b in batches]


def _utc(value):
    """เทียบเวลาได้ทั้งค่าที่มีและไม่มี timezone (sqlite คืนแบบไม่มี) — ถือว่าเป็น UTC ตามที่บันทึก"""
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _round_logs(db: Session, b) -> list[dict]:
    """ประวัติรอบ เก่าสุดก่อน: ขั้นของรอบจากช่องของรอบเอง + การแก้เลขเอกสาร
    ขั้นตั้งเบิก/จ่ายโชว์เลขที่บันทึกตอนนั้น (จาก log ของใบ) ไม่ใช่ค่าที่แก้ทีหลัง"""
    claim_logs = repo.round_claim_logs(db, b.id)
    edits = [row for row in claim_logs if row.action == "EDIT_DOC_NUMBERS"]
    voucher = next((row for row in claim_logs if row.action == "VOUCHER"), None)
    pay = next((row for row in claim_logs if row.action == "PAY_CLOSE"), None)
    saved = L.saved_doc_values(voucher.changes if voucher else None, pay.changes if pay else None,
                               [row.changes for row in edits])
    events = L.round_events(b, saved)
    events += [{"action": row.action, "actor": row.action_by, "at": row.created_at, "remark": row.remark}
               for row in edits]
    events.sort(key=lambda e: _utc(e["at"]))  # sort คงลำดับเดิมเมื่อเวลาเท่ากัน (จ่ายเงินมาก่อนปิดรอบ)
    names = repo.employee_names(db, [e["actor"] for e in events])
    return [{"action": e["action"], "action_label": L.ROUND_LOG_LABELS.get(e["action"], e["action"]),
             "actor": e["actor"], "actor_name": names.get(e["actor"]), "at": _iso(e["at"]),
             "remark": e["remark"]} for e in events]


def _may_see_bank_account(db: Session, holder_id: Optional[str], employee_id: Optional[str], fund_key=None) -> bool:
    """เลขบัญชีของเจ้าของเงินสด: เจ้าของเอง ฝ่ายการเงิน/บัญชี (ชุดเดียวกับ Advance: FINANCE_DEPARTMENT_IDS
    ค่าเริ่มต้น 4,6 + FINANCE_EMPLOYEE_IDS) และ superadmin เท่านั้น"""
    eid = str(employee_id or "").strip()
    if not eid:
        return False
    if (holder_id and eid == str(holder_id)) or perms.is_superadmin(eid) or _is_super(eid):
        return True
    if fund_key and L.is_co_holder(*fund_key, eid):
        return True
    return _is_finance_staff(db, eid)


def _is_finance_staff(db: Session, eid: str) -> bool:
    """ฝ่ายการเงิน/บัญชี ชุดเดียวกับ Advance (FINANCE_DEPARTMENT_IDS + FINANCE_EMPLOYEE_IDS)"""
    depts = [int(x) for x in adv_logic.parse_id_list(os.getenv("FINANCE_DEPARTMENT_IDS", "4,6")) if x.isdigit()]
    depts = sorted(set(depts) | perms.FINANCE_DEPARTMENT_IDS)  # แผนกการเงินรับ/จ่าย นับเป็นการเงินเสมอ
    emps = adv_logic.parse_id_list(os.getenv("FINANCE_EMPLOYEE_IDS"))
    return adv_logic.is_finance_user(repo.employee_department(db, eid), eid, depts, emps)


def _round_out(db: Session, b, employee_id: Optional[str] = None, with_payee: bool = False) -> dict:
    """รายละเอียดรอบ · with_payee = GET รายละเอียดเท่านั้น: ใส่เลขบัญชีของเจ้าของเงินสดเมื่อคนดูมีสิทธิ์
    (BE ไม่มี auth — ไม่ใส่ในรายการ และไม่ใส่ในคำตอบของปุ่ม หน้าเว็บดึงรายละเอียดใหม่หลังกดอยู่แล้ว)"""
    claims = repo.round_claims(db, b.id)
    body = _round_dict(db, b, claims=claims)
    fund_key = (body["branch_code"], body["division_code"])
    if with_payee and _may_see_bank_account(db, body["holder_employee_id"], employee_id, fund_key):
        body["holder_payee"] = repo.payee_account(db, body["holder_employee_id"])
    body["logs"] = _round_logs(db, b)
    claim_names = repo.employee_names(db, [x for c in claims for x in (c.created_by, c.approved_by)])
    body["claims"] = [_claim_dict(c, repo.claim_items(db, c.id), claim_names) for c in claims]
    if employee_id:
        body["can_clear"], body["is_primary"] = _clear_roles(db, b, employee_id, fresh=False)
    return body


def _round_or_404(db: Session, batch_id: int):
    batch = repo.get_round(db, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="ไม่พบรอบส่งเคลียร์")
    return batch


def _required_level(people: dict, holder_id: Optional[str]) -> int:
    return L.clear_required_level((people.get(holder_id) or {}).get("level"))


def _clear_roles(db: Session, batch, employee_id: str, fresh: bool = True) -> tuple[bool, bool]:
    """(กดอนุมัติเคลียร์ได้ไหม, เป็นคนที่ระบบส่งอีเมลหาไหม) — หัวหน้าตามสายงานของเจ้าของเงินสด
    (engine เดียวกับ Advance) · รอบต้องรออนุมัติเคลียร์อยู่

    ข้อสองใช้แยกแถบ "รอฉันอนุมัติ" (ได้อีเมลตาม clear_notify) กับ "อนุมัติแทนได้" (กดได้แต่ไม่ได้อีเมล)
    """
    if batch.status != L.BATCH_CLEAR_PENDING:
        return False, False
    if _is_super(employee_id):
        return True, True
    fund = repo.get_fund(db, batch.fund_id)
    if fund is None:
        return False, False
    people, mappings = repo.line_context(db, fresh=fresh)
    return _clear_roles_in(people, mappings, fund, batch.clear_required_level, employee_id)


def _clear_roles_in(people: dict, mappings: dict, fund, required_level: Optional[int],
                    employee_id: str) -> tuple[bool, bool]:
    """แกนของ _clear_roles ที่ไม่แตะ DB — คิวหัวหน้าเรียกซ้ำได้ทุกรอบโดยโหลดสายงานครั้งเดียว
    กองที่กำหนดผู้อนุมัติเคลียร์ไว้ (clear.CLEAR_APPROVER_OVERRIDES) ใช้รายชื่อนั้นแทนสายงาน"""
    required = required_level or _required_level(people, fund.holder_employee_id)
    if not clear.can_clear_fund(people, mappings, fund, required, employee_id):
        return False, False
    heads = clear.clear_notify_fund(people, mappings, fund, required)
    return True, any(str(p.get("employee_id")) == str(employee_id) for p in heads)


def _may_clear(db: Session, batch, employee_id: str, fresh: bool = True) -> bool:
    return _clear_roles(db, batch, employee_id, fresh=fresh)[0]


@router.post("/batches", status_code=201)
def create_round(payload: RoundIn, db: Session = Depends(get_db), background: BackgroundTasks = None):
    """เจ้าของเงินสดรวมใบที่อนุมัติจ่ายแล้วเป็นรอบ (พร้อมใบปะหน้า) ส่งให้หัวหน้าตามสายงานอนุมัติเคลียร์"""
    fund = repo.get_fund(db, payload.fund_id)
    if fund is None:
        raise HTTPException(status_code=404, detail="ไม่พบกองทุน")
    if not L.is_fund_holder(fund, payload.employee_id) and not _is_super(payload.employee_id):
        raise HTTPException(status_code=403, detail="ส่งเคลียร์ได้เฉพาะเจ้าของเงินสดของกองทุนนี้")

    blocked, no_debt_doc = [], []
    for claim_id in dict.fromkeys(payload.claim_ids):
        claim = db.query(repo.FinPettyClaim).filter(repo.FinPettyClaim.id == claim_id).first()
        if claim is None or claim.status != L.APPROVED or claim.fund_id != fund.id:
            continue  # ให้ repo.create_round บอกเหตุผล (404/409) ด้วยข้อความเดียวกันทุกที่
        items = repo.claim_items(db, claim.id)
        gate = _gate(db, claim, items, validate.STAGE_SUBMIT_ACC, payload.attachments.get(claim.form_id, {}))
        if gate["missing"]:
            blocked.append({"form_id": claim.form_id, "missing": gate["missing"]})
        # มี พจร. ต้องมีเลขใบรับสภาพหนี้ก่อนส่งเคลียร์ (ย้ายมาจากด่านอนุมัติ 29/10/2026)
        if not (claim.debt_doc_no or "").strip() and _needs_debt_doc(claim, items):
            no_debt_doc.append(claim.form_id)
    if blocked:
        raise HTTPException(status_code=403, detail={"error": "ส่งเคลียร์ไม่ได้ เอกสารบางใบยังไม่ครบ",
                                                     "claims": blocked})
    if no_debt_doc:
        raise HTTPException(status_code=409, detail={"error": L.missing_debt_doc_text(no_debt_doc),
                                                     "form_ids": no_debt_doc})

    people, mappings = repo.line_context(db, fresh=True)
    required = _required_level(people, fund.holder_employee_id)
    try:
        batch = repo.create_round(db, fund.id, payload.claim_ids, payload.employee_id, payload.remark,
                                  required_level=required)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except L.PettyRuleError as exc:
        raise _rule_error(exc)

    heads = clear.clear_notify_fund(people, mappings, fund, required)
    emails = [repo.employee_email(db, p["employee_id"]) for p in heads]
    holder_name = repo.employee_names(db, [fund.holder_employee_id]).get(fund.holder_employee_id)
    args = (batch.id, batch.batch_no, holder_name, len(payload.claim_ids), batch.total_amount, emails)
    if background is not None:
        background.add_task(mail.notify_round_submitted, *args)
    else:
        mail.notify_round_submitted(*args)
    return _round_out(db, batch)


# ขอบเขตกันหลุดของคิวรออนุมัติเคลียร์ (กรองสิทธิ์ใน Python ก่อนตัดหน้า) — ปกติค้างพร้อมกันไม่กี่สิบรอบ
CLEAR_QUEUE_CAP = 2000


@router.get("/batches")
def list_rounds(fund_id: Optional[int] = None, status: Optional[str] = None, holder: Optional[str] = None,
                clear_approver: Optional[str] = None, cleared_by: Optional[str] = None,
                limit: int = Query(default=50, le=200), offset: int = 0,
                db: Session = Depends(get_db)):
    """holder = รอบของกองทุนที่คนนั้นถือ · clear_approver = รอบที่คนนั้นอนุมัติเคลียร์ได้ · status คั่นด้วย ,
    cleared_by = รอบที่คนนั้นอนุมัติ/ไม่อนุมัติเคลียร์ไปแล้ว ตัดสินล่าสุดก่อน (แถบ อนุมัติ/ไม่อนุมัติแล้ว ของหัวหน้า)"""
    fund_ids = None
    if holder and not _is_super(holder):
        fund_ids = [f.id for f in repo.list_funds(db, holder=holder, active_only=False)]
    if fund_id:
        fund_ids = [fund_id] if fund_ids is None else [x for x in fund_ids if x == fund_id]
    if not clear_approver:
        rows = repo.list_rounds(db, fund_ids=fund_ids, status=status, cleared_by=cleared_by,
                                limit=limit, offset=offset)
        return _round_rows(db, rows)

    # คิวหัวหน้า: กรองสิทธิ์ก่อนแล้วค่อยตัดหน้า ไม่งั้นหน้าแรกว่างได้ทั้งที่มีรอบรอคนนี้อยู่
    pending = repo.list_rounds(db, fund_ids=fund_ids, status=L.BATCH_CLEAR_PENDING, cleared_by=cleared_by,
                               limit=CLEAR_QUEUE_CAP, offset=0)
    funds = repo.funds_by_id(db, {b.fund_id for b in pending})
    people, mappings = repo.line_context(db, fresh=False)
    roles: dict = {}  # สิทธิ์ขึ้นกับกองทุนกับระดับที่ต้องใช้ ไม่ใช่ตัวรอบ คิดครั้งเดียวต่อคู่
    is_super = _is_super(clear_approver)
    mine = []
    for b in pending:
        fund = funds.get(b.fund_id)
        if fund is None:
            continue
        key = (fund.id, b.clear_required_level)  # รายกองทุน: บางกองกำหนดผู้อนุมัติเคลียร์ไว้เอง
        if key not in roles:
            roles[key] = (True, True) if is_super else _clear_roles_in(people, mappings, fund,
                                                                       b.clear_required_level, clear_approver)
        if roles[key][0]:
            mine.append((b, roles[key][1]))
    page = mine[offset:offset + limit]
    out = _round_rows(db, [b for b, _ in page])
    for body, (_, primary) in zip(out, page):
        body["is_primary"] = primary  # แถบรอฉันอนุมัติ / อนุมัติแทนได้
    return out


@router.get("/batches/duplicate-doc-no")
def round_duplicate_doc_no(field: str, value: str, exclude_id: Optional[int] = None,
                           db: Session = Depends(get_db)):
    """รอบอื่นที่ใช้เลขที่ตั้งเบิก / เลขที่ทำจ่ายเดียวกัน — หน้าเว็บถามก่อนบันทึกแบบ Advance
    เตือนอย่างเดียว ไม่บล็อก · ต้องประกาศก่อน /batches/{batch_id} ไม่งั้นโดนจับไปเป็นเลขรอบ"""
    if field not in L.ROUND_DOC_NO_FIELDS:
        raise HTTPException(status_code=400, detail="ช่องนี้เช็กเลขซ้ำไม่ได้")
    text = (value or "").strip()
    if not text:
        return {"field": field, "value": text, "batch_nos": []}
    return {"field": field, "value": text, "batch_nos": repo.rounds_with_doc_no(db, field, text, exclude_id)}


@router.get("/batches/{batch_id}")
def get_round(batch_id: int, employee_id: Optional[str] = None, db: Session = Depends(get_db)):
    """รอบ + ใบทั้งหมดในรอบ · ส่ง employee_id มาเพื่อรู้ว่าคนนั้นกดอนุมัติเคลียร์ได้ไหม (can_clear)
    และได้ holder_payee (บัญชีรับเงินของเจ้าของเงินสด) เมื่อเป็นฝ่ายการเงิน/บัญชี เจ้าของเงินสด หรือ superadmin"""
    return _round_out(db, _round_or_404(db, batch_id), employee_id, with_payee=True)


@router.post("/batches/{batch_id}/clear-approve")
def clear_approve_round(batch_id: int, payload: RoundActionIn, db: Session = Depends(get_db)):
    batch = _round_or_404(db, batch_id)
    if batch.status == L.BATCH_CLEAR_PENDING and not _may_clear(db, batch, payload.employee_id):
        raise HTTPException(status_code=403, detail="อนุมัติเคลียร์ได้เฉพาะผู้จัดการตามสายงานของเจ้าของเงินสด")
    try:
        out = repo.clear_approve_round(db, batch, payload.employee_id)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    for claim in repo.round_claims(db, out.id):
        _snapshot_dd(db, claim)  # ส่งถึงบัญชีแล้ว ล็อกรายละเอียด DD ไว้ ไม่ให้เปลี่ยนตามที่ ATMS แก้ย้อนหลัง
    return _round_out(db, out)


@router.post("/batches/{batch_id}/clear-reject")
def clear_reject_round(batch_id: int, payload: RoundRejectIn, db: Session = Depends(get_db),
                       background: BackgroundTasks = None):
    batch = _round_or_404(db, batch_id)
    if batch.status == L.BATCH_CLEAR_PENDING and not _may_clear(db, batch, payload.employee_id):
        raise HTTPException(status_code=403, detail="ไม่อนุมัติได้เฉพาะผู้จัดการตามสายงานของเจ้าของเงินสด")
    try:
        out = repo.clear_reject_round(db, batch, payload.employee_id, payload.reason.strip())
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    fund = repo.get_fund(db, out.fund_id)
    holder_email = repo.employee_email(db, fund.holder_employee_id) if fund else None
    args = (out.id, out.batch_no, out.clear_reject_reason, holder_email)
    if background is not None:
        background.add_task(mail.notify_round_rejected, *args)
    else:
        mail.notify_round_rejected(*args)
    return _round_out(db, out)


def _doc_no(value: Optional[str]) -> Optional[str]:
    """เลขเอกสารที่คนพิมพ์: ตัดช่องว่างหัวท้าย · ว่าง = ไม่มีเลข"""
    return (value or "").strip() or None


@router.post("/batches/{batch_id}/voucher")
def voucher_round(batch_id: int, payload: VoucherIn, db: Session = Depends(get_db)):
    """บัญชีตั้งเบิกทั้งรอบ (ทุกใบต้องตรวจผ่านแล้ว)"""
    batch = _round_or_404(db, batch_id)
    try:
        out = repo.voucher_round(db, batch, payload.employee_id, _doc_no(payload.voucher_no),
                                 payload.voucher_date)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _round_out(db, out)


def _require_pay_line(db: Session, employee_id: str) -> None:
    """ทำจ่ายรอบ = สิทธิ์ pay ของ Advance (แผนกการเงิน สายจ่าย) · ผู้ดูแลทดสอบ/superadmin/L.PAY_EMPLOYEE_IDS ผ่าน"""
    if _is_super(employee_id) or perms.is_superadmin(employee_id) or str(employee_id) in L.PAY_EMPLOYEE_IDS:
        return
    user = repo.user_row(db, employee_id)
    if user is None or not perms.allowed(perms.PERM_PAY, employee_id, user.department_id, perms.position_text(user)):
        raise HTTPException(status_code=403, detail=perms.denied_message(perms.PERM_PAY))


@router.post("/batches/{batch_id}/pay")
def pay_round(batch_id: int, payload: PayIn, db: Session = Depends(get_db)):
    """การเงินทำจ่ายคืนเจ้าของเงินสด → ปิดรอบและทุกใบในรอบ · เฉพาะการเงินสายจ่าย (ผู้ใช้สั่ง 7/11/2026) หรือ superadmin"""
    batch = _round_or_404(db, batch_id)
    _require_pay_line(db, payload.employee_id)
    try:
        out = repo.pay_round(db, batch, payload.employee_id, payload.pay_date, _doc_no(payload.pay_doc_no))
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _round_out(db, out)


@router.post("/batches/{batch_id}/doc-numbers")
def edit_round_doc_numbers(batch_id: int, payload: DocNumbersIn, db: Session = Depends(get_db)):
    """แก้เลขที่ตั้งเบิก / วันที่ตั้งเบิก / เลขที่ทำจ่ายที่พิมพ์ผิด แบบปุ่มแก้ไขเลขเอกสารของ Advance
    ตั้งเบิกแล้วแก้ได้แค่ของตั้งเบิก · จ่ายแล้วแก้เลขที่ทำจ่ายได้ด้วย · สถานะรอบไม่เปลี่ยน"""
    batch = _round_or_404(db, batch_id)
    sent = payload.model_fields_set
    wanted = {key: _doc_no(getattr(payload, key)) for key in ("voucher_no", "pay_doc_no") if key in sent}
    if "voucher_date" in sent:
        if payload.voucher_date is None:
            raise HTTPException(status_code=422, detail="วันที่ตั้งเบิกต้องมี ลบออกไม่ได้")
        wanted["voucher_date"] = payload.voucher_date
    try:
        out = repo.edit_doc_numbers(db, batch, payload.employee_id, wanted)
    except L.PettyRuleError as exc:
        raise _rule_error(exc)
    return _round_out(db, out)


@router.get("/trucks")
def search_trucks(q: str = Query(default=""), limit: int = Query(default=20, le=50)):
    """ค้นรถจาก master ATMS — ค้นได้ทั้งเบอร์รถและทะเบียน · Mongo ล่มคืนลิสต์ว่าง ไม่ทำให้ฟอร์มพัง"""
    from services.finance import petty_master
    return petty_master.search_trucks(q, limit=limit)


@router.get("/drivers")
def search_drivers(q: str = Query(default=""), date: Optional[str] = None, limit: int = Query(default=20, le=50)):
    """ค้นคนขับจากรายงานรถประจำวัน ATMS (ชื่อหรือรหัส) ในช่วง 45 วันก่อน date — ได้ พจส./พจร. ฟลีท และรถที่ขับเป็นค่าแนะนำ (7/11/2026)"""
    from services.finance import petty_master
    return petty_master.search_drivers(q, on_date=date, limit=limit)


@router.get("/fleet")
def fleet_lookup(truck_code: Optional[str] = None, truck_plate: Optional[str] = None,
                 driver_code: Optional[str] = None, date: Optional[str] = None):
    """ฟลีทของรถ/คนขับ ณ วันทำรายการ (Mixer L / Mixer S / Trailer / Side curtain) จากรายงานรถประจำวัน ATMS · ไม่พบ = null"""
    from services.finance import petty_master
    return petty_master.fleet_at(truck_code=truck_code, truck_plate=truck_plate, driver_code=driver_code, on_date=date)


@router.get("/dd/{dd_no}")
def get_dd(dd_no: str, expense_type: Optional[str] = None, claim_amount: Optional[float] = None,
           db: Session = Depends(get_db)):
    """รายละเอียด DD จาก ATMS — อ่านอย่างเดียว · ไม่พบ/Mongo ล่ม ก็คืนรูปทรงเดิมพร้อมเหตุผล"""
    from services.finance import petty_atms
    spec = {}
    if expense_type:
        row = repo.get_expense_type(db, expense_type)
        spec = ((row.spec if row else None) or {}).get("atms", {})
    dd = petty_atms.fetch_dd(dd_no, atms_spec=spec)
    body = {k: (float(v) if isinstance(v, Decimal) else v) for k, v in dd.items() if k != "lines"}
    body["lines"] = [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in line.items()}
                     for line in dd["lines"]]
    if claim_amount is not None:
        cmp_result = petty_atms.compare_total(dd, Decimal(str(claim_amount)))
        body["total_match"] = cmp_result["match"]
        body["total_difference"] = float(cmp_result["difference"])
    return body
