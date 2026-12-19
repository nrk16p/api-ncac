from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, selectinload
from database import get_db
from fastapi import BackgroundTasks
from services.email_service import render_form_rejected_th ,  send_email , render_form_approved_th
from services.notify_guard import ADVANCE_FORM_TYPE, notifications_enabled
from services.finance import advance_logic as fin_logic
from services.finance import approval_repo
from services.finance import advance_repo as fin_repo

REJECT_REMARK_REQUIRED = "กรุณาระบุเหตุผลที่ไม่อนุมัติ"
from services.finance import finance_mail as fin_mail

from models.master_model import (
    FormSubmission,
    FormApprovalRule,
    FormApprovalLog,
    FormMaster,
)
from models import User, Position, Department
from models.finance_model import FinAdvance
from models.form_approver_division import FormApproverDivision
from schemas.form_approver_schema import ApproverDivisionCreate
from datetime import datetime, timedelta

router = APIRouter(prefix="/forms", tags=["Forms - Approval"])


# ============================================================
# Helpers
# ============================================================

def parse_dt(val):
    if not val:
        return None
    if isinstance(val, datetime):
        return val
    try:
        return datetime.fromisoformat(val)
    except Exception:
        return None


def is_advance_submission(submission: FormSubmission) -> bool:
    return submission.form is not None and submission.form.form_type == ADVANCE_FORM_TYPE


# ------------------------------------------------------------
# Per-request cache
#
# One FastAPI request = one SQLAlchemy Session (see database.get_db,
# which opens/closes a fresh Session per request), so Session.info is a
# safe place to stash a request-scoped cache: it can never leak into
# another request, and nothing in approve/reject mutates these tables
# mid-request (they only write FormSubmission/FormApprovalLog), so the
# cache can't go stale within the lifetime of one request either.
#
# This replaces what used to be N+1 / N*M per-row queries (one
# get_user_by_employee_id + one Position lookup + a full "all active
# users" rescan per FormSubmission row, each doing its own queries) with
# a handful of bulk loads done at most once per request.
# ------------------------------------------------------------

_CACHE_KEY = "_approval_cache"


def _get_request_cache(db: Session) -> dict:
    cache = db.info.get(_CACHE_KEY)
    if cache is None:
        cache = {
            "users_by_employee_id": None,
            "active_users": None,
            "positions_level_by_id": None,
            "departments_by_id": None,
            "approver_division_pairs": None,
            "rules_by_form_level": None,
            "eligible_approver_memo": {},
        }
        db.info[_CACHE_KEY] = cache
    return cache


def _load_users(db: Session, cache: dict) -> dict:
    """Populates + returns users_by_employee_id; also fills active_users.

    Loaded ordered by id ascending so that, if duplicate employee_id rows
    ever exist, the first one (lowest id) wins — approximating the
    previous `.filter(...).first()` behavior without relying on
    Postgres's unspecified default row order.
    """
    if cache["users_by_employee_id"] is None:
        by_emp: dict[str, User] = {}
        active: list[User] = []
        for u in db.query(User).order_by(User.id.asc()).all():
            if u.employee_id is not None and u.employee_id not in by_emp:
                by_emp[u.employee_id] = u
            if u.employee_status == "Active":
                active.append(u)
        cache["users_by_employee_id"] = by_emp
        cache["active_users"] = active
    return cache["users_by_employee_id"]


def _load_position_levels(db: Session, cache: dict) -> dict:
    if cache["positions_level_by_id"] is None:
        cache["positions_level_by_id"] = {
            p.position_id: p.position_level_id for p in db.query(Position).all()
        }
    return cache["positions_level_by_id"]


def _load_departments(db: Session, cache: dict) -> dict:
    if cache["departments_by_id"] is None:
        cache["departments_by_id"] = {
            d.department_id: d for d in db.query(Department).all()
        }
    return cache["departments_by_id"]


def _load_approver_division_pairs(db: Session, cache: dict) -> set:
    if cache["approver_division_pairs"] is None:
        cache["approver_division_pairs"] = {
            (r.employee_id, r.division_id)
            for r in db.query(FormApproverDivision)
            .filter(FormApproverDivision.is_active == True)
            .all()
        }
    return cache["approver_division_pairs"]


def _load_rules_by_form_level(db: Session, cache: dict) -> dict:
    """All active rules grouped by (form_master_id, level_no), each list
    ordered by id ascending.

    Used both for the fallback candidate scan (same order as the old
    explicit `.order_by(FormApprovalRule.id.asc())` query) and, in
    get_applicable_rule below, to approximate the old creator-range
    `.first()` query — which had **no** ORDER BY, so Postgres was free to
    return any matching row. We pick the lowest-id match deterministically;
    this only differs from the old behavior if a form/level ever has more
    than one rule whose creator_min/max band contains the same
    creator_level (an overlapping-rule misconfiguration), in which case
    the old code's choice was itself unspecified.
    """
    if cache["rules_by_form_level"] is None:
        grouped: dict[tuple[int, int], list[FormApprovalRule]] = {}
        for r in (
            db.query(FormApprovalRule)
            .filter(FormApprovalRule.is_active == True)
            .order_by(FormApprovalRule.id.asc())
            .all()
        ):
            grouped.setdefault((r.form_master_id, r.level_no), []).append(r)
        cache["rules_by_form_level"] = grouped
    return cache["rules_by_form_level"]


def get_user_by_employee_id(db: Session, employee_id: str | None) -> User | None:
    if not employee_id:
        return None
    cache = _get_request_cache(db)
    return _load_users(db, cache).get(employee_id)


def get_employee_position_level(db: Session, employee_id: str) -> int | None:
    user = get_user_by_employee_id(db, employee_id)
    if not user or not user.position_id:
        return None

    cache = _get_request_cache(db)
    return _load_position_levels(db, cache).get(user.position_id)


def get_applicable_rule(
    db: Session,
    form_master_id: int,
    creator_level: int,
    level_no: int,
) -> FormApprovalRule | None:
    cache = _get_request_cache(db)
    rules = _load_rules_by_form_level(db, cache).get((form_master_id, level_no), [])
    for r in rules:
        if r.creator_min <= creator_level <= r.creator_max:
            return r
    return None


# Approver scope: look in the requester's department first; only when no
# one there (incl. the cross-division responsibility table) has the
# rule's level do we widen to the whole division (ฝ่าย).
SCOPE_DEPARTMENT = "department"
SCOPE_DIVISION = "division"


def _rule_has_eligible_approver(
    db: Session,
    rule: FormApprovalRule,
    requester: User,
    scope: str = SCOPE_DEPARTMENT,
) -> bool:
    cache = _get_request_cache(db)
    memo_key = (rule.id, requester.department_id, scope)
    memo = cache["eligible_approver_memo"]
    if memo_key in memo:
        return memo[memo_key]

    _load_users(db, cache)  # ensures active_users is populated
    positions = _load_position_levels(db, cache)
    active_users = cache["active_users"]

    result = False
    for user in active_users:
        approver_level = positions.get(user.position_id) if user.position_id else None
        if not approver_level:
            continue

        if _approver_in_scope(
            db=db,
            rule=rule,
            approver=user,
            approver_level=approver_level,
            requester=requester,
            scope=scope,
        ):
            result = True
            break

    memo[memo_key] = result
    return result


def get_applicable_rule_with_fallback(
    db: Session,
    form_master_id: int,
    creator_level: int,
    level_no: int,
    requester: User,
) -> FormApprovalRule | None:
    rule = get_applicable_rule(db, form_master_id, creator_level, level_no)
    cache = _get_request_cache(db)
    candidates = _load_rules_by_form_level(db, cache).get((form_master_id, level_no), [])

    # department first (whole existing search), then the same search
    # widened to the division
    for scope in (SCOPE_DEPARTMENT, SCOPE_DIVISION):
        if rule and _rule_has_eligible_approver(db, rule, requester, scope):
            return rule

        for candidate in candidates:
            if rule and candidate.id == rule.id:
                continue
            if _rule_has_eligible_approver(db, candidate, requester, scope):
                return candidate

    return None


def approver_can_handle_division(
    db: Session,
    employee_id: str,
    division_id: int | None,
) -> bool:
    if division_id is None:
        return False
    cache = _get_request_cache(db)
    pairs = _load_approver_division_pairs(db, cache)
    return (employee_id, division_id) in pairs


def get_division_id(db: Session, department_id: int | None) -> int | None:
    if department_id is None:
        return None
    cache = _get_request_cache(db)
    dept = _load_departments(db, cache).get(department_id)
    return dept.division_id if dept else None


def _approver_in_scope(
    *,
    db: Session,
    rule: FormApprovalRule,
    approver: User,
    approver_level: int,
    requester: User,
    scope: str,
) -> bool:

    # --------------------------------
    # Position Level Rule
    # --------------------------------
    if rule.approve_by_type == "position_level":
        if approver_level != rule.approve_by_value:
            return False

    elif rule.approve_by_type == "position_level_range":
        if not (rule.approve_by_min <= approver_level <= rule.approve_by_max):
            return False

    # --------------------------------
    # Department Logic
    # --------------------------------

    # 1️⃣ Same department first
    if requester.department_id == approver.department_id:
        return True

    # 2️⃣ Cross division via responsibility table (form_approver_divisions)
    if approver_can_handle_division(
        db=db,
        employee_id=approver.employee_id,
        division_id=get_division_id(db, requester.department_id),
    ):
        return True

    # 3️⃣ Same division — only for the division pass
    if scope == SCOPE_DIVISION:
        division_id = get_division_id(db, requester.department_id)
        if division_id is not None and division_id == get_division_id(db, approver.department_id):
            return True

    return False


def can_user_approve(
    *,
    db: Session,
    rule: FormApprovalRule,
    approver: User,
    approver_level: int,
    requester: User,
) -> bool:
    if _approver_in_scope(
        db=db, rule=rule, approver=approver, approver_level=approver_level,
        requester=requester, scope=SCOPE_DEPARTMENT,
    ):
        return True

    # Division approvers count only when the department has no one at
    # this rule's level.
    if _rule_has_eligible_approver(db, rule, requester, SCOPE_DEPARTMENT):
        return False

    return _approver_in_scope(
        db=db, rule=rule, approver=approver, approver_level=approver_level,
        requester=requester, scope=SCOPE_DIVISION,
    )


# ============================================================
# 🔎 Pending Approvals
# ============================================================

@router.get("/pending-approvals")
def get_pending_approvals(
    employee_id: str = Query(...),
    db: Session = Depends(get_db),
):
    approver = get_user_by_employee_id(db, employee_id)
    if not approver:
        return []

    approver_level = get_employee_position_level(db, employee_id)
    if not approver_level:
        return []

    cache = _get_request_cache(db)
    positions = _load_position_levels(db, cache)

    submissions = (
        db.query(FormSubmission)
        .options(selectinload(FormSubmission.form))
        .filter(FormSubmission.status_approve == "In Progress")
        .all()
    )

    result = []

    for sub in submissions:
        if is_advance_submission(sub): continue  # ADV has its own queue: GET /finance/approvals/pending
        requester = get_user_by_employee_id(db, sub.created_by)
        if not requester or not requester.position_id:
            continue

        creator_level = positions.get(requester.position_id)
        if creator_level is None:
            continue

        rule = get_applicable_rule_with_fallback(
            db=db,
            form_master_id=sub.form_master_id,
            creator_level=creator_level,
            level_no=sub.current_approval_level,
            requester=requester,
        )
        if not rule:
            continue

        if can_user_approve(
            db=db,
            rule=rule,
            approver=approver,
            approver_level=approver_level,
            requester=requester,
        ):
            result.append({
                "submission_id": sub.id,
                "form_id": sub.form_id,
                "form_code": sub.form.form_code,
                "form_name": sub.form.form_name,
                "current_level": sub.current_approval_level,
                "status": sub.status_approve,
                "created_by": sub.created_by,
                "created_at": sub.created_at,
                "firstname": requester.firstname,
                "lastname": requester.lastname,
                "email": requester.email,
                "image_url": requester.image_url,
                
            })

    return result


# ============================================================
# 🕘 Approval History (งานที่อนุมัติ/ปฏิเสธไปแล้ว)
# ============================================================

def _history_item(log, sub, approver, requester, department):
    return {
        "submission_id": sub.id,
        "form_id": sub.form_id,
        "form_code": sub.form.form_code,
        "form_name": sub.form.form_name,
        "current_level": sub.current_approval_level,
        "level_no": log.level_no,
        "status": sub.status,
        "status_approve": "Approved" if log.action == "APPROVED" else "Rejected",
        "submission_status_approve": sub.status_approve,
        "action": log.action,
        "action_at": log.action_at,
        "action_by_firstname": approver.firstname,
        "action_by_lastname": approver.lastname,
        "remark": log.remark,
        "created_by": sub.created_by,
        "created_at": sub.created_at,
        "firstname": requester.firstname if requester else None,
        "lastname": requester.lastname if requester else None,
        "email": requester.email if requester else None,
        "image_url": requester.image_url if requester else None,
        "department_name_th": department.department_name_th if department else None,
    }


def _history_filters(query, approver, start_date, end_date):
    query = query.filter(
        FormApprovalLog.action_by == approver.id,
        FormApprovalLog.action.in_(["APPROVED", "REJECTED"]),
    )
    if start_date and end_date:
        start = parse_dt(start_date)
        end = parse_dt(end_date)
        if start and end:
            query = query.filter(
                FormApprovalLog.action_at >= start,
                FormApprovalLog.action_at < end + timedelta(days=1),
            )
    return query


def latest_log_per_submission(rows):
    """rows: (log_id, submission_id) already in history order → the log ids kept, one per submission (the first
    seen = the approver's latest action)."""
    seen, kept = set(), []
    for log_id, submission_id in rows:
        if submission_id in seen:
            continue
        seen.add(submission_id)
        kept.append(log_id)
    return kept


def users_by_employee_ids(db: Session, employee_ids) -> dict:
    """ONE query for many employee_ids → {employee_id: User}; the lowest id wins on a duplicate (as _load_users)."""
    ids = {e for e in employee_ids if e}
    if not ids:
        return {}
    found: dict[str, User] = {}
    for u in db.query(User).filter(User.employee_id.in_(ids)).order_by(User.id.asc()).all():
        found.setdefault(u.employee_id, u)
    return found


def _history_outcome_clause(outcome):
    """rejected = the case ended unapproved (ไม่อนุมัติ at any step, or finance's ยกเลิก); approved = everything else.
    Needs FinAdvance outer-joined; coalesce keeps an approved case with no fin row yet on the approved side."""
    fin = func.coalesce(FinAdvance.fin_status, "")
    if outcome == "rejected":
        return or_(FormSubmission.status_approve == "Rejected", fin == fin_logic.FIN_CANCELLED)
    return and_(FormSubmission.status_approve != "Rejected", fin != fin_logic.FIN_CANCELLED)


def _approval_history_page(db, employee_id, start_date, end_date, page, page_size, scope="all", outcome="all", q=None):
    approver = users_by_employee_ids(db, [employee_id]).get(employee_id)
    if not approver:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    # light ordered scan (ids only) → dedupe → slice; only the page's rows are loaded in full
    order = (FormApprovalLog.action_at.desc(), FormApprovalLog.id.asc())
    light_q = _history_filters(
        db.query(FormApprovalLog.id, FormApprovalLog.submission_id), approver, start_date, end_date)
    if scope in ("advance", "it"):
        light_q = (light_q.join(FormSubmission, FormApprovalLog.submission_id == FormSubmission.id)
                   .join(FormMaster, FormMaster.id == FormSubmission.form_master_id))
        light_q = light_q.filter(FormMaster.form_type == ADVANCE_FORM_TYPE if scope == "advance"
                                 else FormMaster.form_type != ADVANCE_FORM_TYPE)
    if scope == "advance" and (outcome in ("approved", "rejected") or q):
        light_q = light_q.outerjoin(FinAdvance, FinAdvance.submission_id == FormSubmission.id)
        if outcome in ("approved", "rejected"):
            light_q = light_q.filter(_history_outcome_clause(outcome))
        if q:
            light_q = light_q.filter(fin_repo._search_condition(q))
    light = light_q.order_by(*order).all()
    kept = latest_log_per_submission((r[0], r[1]) for r in light)
    page_ids = kept[(page - 1) * page_size: page * page_size]

    full = {}
    if page_ids:
        for log, sub in (
            db.query(FormApprovalLog, FormSubmission)
            .join(FormSubmission, FormApprovalLog.submission_id == FormSubmission.id)
            .options(selectinload(FormSubmission.form))
            .filter(FormApprovalLog.id.in_(page_ids))
            .all()
        ):
            full[log.id] = (log, sub)
    rows = [full[i] for i in page_ids if i in full]

    requesters = users_by_employee_ids(db, [sub.created_by for _, sub in rows])
    departments = _load_departments(db, _get_request_cache(db)) if rows else {}
    case_states = _advance_case_states(db, [sub for _, sub in rows])
    items = []
    for log, sub in rows:
        requester = requesters.get(sub.created_by)
        department = departments.get(requester.department_id) if requester and requester.department_id else None
        item = _history_item(log, sub, approver, requester, department)
        item.update(case_states.get(sub.id, {}))
        items.append(item)
    return {"items": items, "total": len(kept), "page": page, "page_size": page_size}


def _advance_case_states(db, subs):
    """The case's own status next to the approver's action: an approver who passed step 1 still sees the case as
    ไม่อนุมัติ when a later step rejected it, or ปิดแล้ว once finance closed it. Advance rows only; two queries per page
    (fin rows, rejection logs); {} without any advance row so IT history is untouched."""
    adv_subs = [s for s in subs if getattr(s.form, "form_type", None) == ADVANCE_FORM_TYPE]
    if not adv_subs:
        return {}
    ids = [s.id for s in adv_subs]
    fins = {a.submission_id: a for a in db.query(FinAdvance).filter(FinAdvance.submission_id.in_(ids)).all()}
    rejections = {}
    rejected_ids = [s.id for s in adv_subs if s.status_approve == "Rejected"]
    if rejected_ids:
        # newest REJECTED log per submission = the decision that ended the case
        for log, user in (
            db.query(FormApprovalLog, User)
            .outerjoin(User, User.id == FormApprovalLog.action_by)
            .filter(FormApprovalLog.submission_id.in_(rejected_ids), FormApprovalLog.action == "REJECTED")
            .order_by(FormApprovalLog.action_at.desc(), FormApprovalLog.id.desc())
            .all()
        ):
            rejections.setdefault(log.submission_id, (log, user))
    today = fin_repo.today_bkk()
    out = {}
    for s in adv_subs:
        fin = fins.get(s.id)
        status, overdue = fin_logic.derive_status(
            s.status_approve, fin.fin_status if fin else None, fin.clear_due_date if fin else None, today)
        state = {"case_status": status, "case_status_label": fin_logic.STATUS_LABELS[status], "case_overdue": overdue}
        hit = rejections.get(s.id)
        if hit:
            log, user = hit
            state["case_rejection"] = {
                "level_no": log.level_no,
                "by_employee_id": user.employee_id if user else None,
                "by_name": f"{user.firstname or ''} {user.lastname or ''}".strip() if user else None,
                "remark": log.remark,
                "action_at": log.action_at,
            }
        out[s.id] = state
    return out


@router.get("/approval-history")
def get_approval_history(
    employee_id: str = Query(...),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    page: int | None = Query(None, ge=1, le=1_000_000),
    page_size: str | None = Query("20"),
    scope: str | None = Query("all"),
    outcome: str | None = Query("all"),
    q: str | None = Query(None, max_length=200),
    db: Session = Depends(get_db),
):
    """`scope` (paged mode only): advance = form_type Advance (is_advance_submission), it = others, all; applied in
    SQL before paging. Without `page`: the full array (IT and ADV, unchanged). With `page` (1-based): {items, total, page,
    page_size}; page < 1 or > 1,000,000, page_size outside 1..200 or scope not advance|it|all → 422. Without `page`,
    `page_size` and `scope` are ignored (never a 422). `outcome` (approved|rejected|all, by the case's own result) and
    `q` (form_id / requester / purpose / voucher, as the finance list) apply to scope=advance pages only."""
    if isinstance(page, int):  # (a direct call without the arg leaves the Query default object here)
        size = fin_logic.parse_page_size(page_size if isinstance(page_size, (int, str)) else None)
        if size is None:
            raise HTTPException(422, "page_size ต้องเป็นตัวเลข 1..200")
        scope = scope if isinstance(scope, str) else "all"
        if scope not in ("advance", "it", "all"):
            raise HTTPException(422, "scope ต้องเป็น advance, it หรือ all")
        outcome = outcome if isinstance(outcome, str) else "all"
        if outcome not in ("approved", "rejected", "all"):
            raise HTTPException(422, "outcome ต้องเป็น approved, rejected หรือ all")
        q = fin_logic.clean_q(q if isinstance(q, str) else None)
        return _approval_history_page(db, employee_id, start_date, end_date, page, size, scope, outcome, q)

    approver = get_user_by_employee_id(db, employee_id)
    if not approver:
        return []

    query = _history_filters(
        db.query(FormApprovalLog, FormSubmission)
        .join(FormSubmission, FormApprovalLog.submission_id == FormSubmission.id)
        .options(selectinload(FormSubmission.form)),
        approver, start_date, end_date,
    )

    # newest first; on a tie (an ADV dynamic skip writes the approver's own step log and then a system step-2 log in
    # one transaction, so both share action_at) the earlier log — the approver's own — comes first and is kept below
    rows = query.order_by(FormApprovalLog.action_at.desc(), FormApprovalLog.id.asc()).all()

    cache = _get_request_cache(db)
    departments = _load_departments(db, cache)

    result = []
    seen_submissions = set()

    for log, sub in rows:
        # one row per submission — keep only the latest action of this approver
        if sub.id in seen_submissions:
            continue
        seen_submissions.add(sub.id)

        requester = get_user_by_employee_id(db, sub.created_by)
        department = None
        if requester and requester.department_id:
            department = departments.get(requester.department_id)
        result.append(_history_item(log, sub, approver, requester, department))

    return result


# ============================================================
# ✅ Approve
# ============================================================

@router.post("/{form_id}/approve")
def approve_submission(
    form_id: str,
    background_tasks: BackgroundTasks,   # 👈 add here
    employee_id: str = Query(...),
    remark: str | None = None,
    db: Session = Depends(get_db),
):
    submission = db.query(FormSubmission).filter(
        FormSubmission.form_id == form_id
    ).first()
    if not submission:
        raise HTTPException(404, "ไม่พบคำขอนี้ในระบบ")

    if submission.status_approve != "In Progress":
        raise HTTPException(400, "คำขอนี้ไม่ได้อยู่ในสถานะที่อนุมัติได้ กรุณารีเฟรชหน้าจอ")

    requester = get_user_by_employee_id(db, submission.created_by)
    approver = get_user_by_employee_id(db, employee_id)
    if not requester or not approver:
        raise HTTPException(404, "ไม่พบข้อมูลผู้ใช้ในระบบ")

    advance = is_advance_submission(submission)
    if advance:
        # two-step chain (v3 §5): lock the row so concurrent approvals of the same step serialize
        db.refresh(submission, with_for_update=True)
        if submission.status_approve != "In Progress":
            raise HTTPException(400, "คำขอนี้ไม่ได้อยู่ในสถานะที่อนุมัติได้ กรุณารีเฟรชหน้าจอ")
        decision = approval_repo.approval_decision(db, submission, employee_id)
        if not decision["allowed"]:
            raise HTTPException(403, "คุณไม่มีอำนาจอนุมัติคำขอนี้")
    else:
        approver_level = get_employee_position_level(db, employee_id)
        if not approver_level:
            raise HTTPException(403, "ไม่พบระดับตำแหน่งของผู้อนุมัติ กรุณาติดต่อฝ่ายบุคคล")

        pos_req = db.query(Position).filter(
            Position.position_id == requester.position_id
        ).first()
        if not pos_req:
            raise HTTPException(400, "ไม่พบระดับตำแหน่งของผู้ขอเบิก กรุณาติดต่อฝ่ายบุคคล")

        rule = get_applicable_rule_with_fallback(
            db=db,
            form_master_id=submission.form_master_id,
            creator_level=pos_req.position_level_id,
            level_no=submission.current_approval_level,
            requester=requester,
        )
        if not rule:
            raise HTTPException(400, "ไม่พบกติกาการอนุมัติของแบบฟอร์มนี้ กรุณาติดต่อผู้ดูแลระบบ")

        if not can_user_approve(
            db=db,
            rule=rule,
            approver=approver,
            approver_level=approver_level,
            requester=requester,
        ):
            raise HTTPException(403, "คุณไม่มีอำนาจอนุมัติคำขอนี้")

    if advance:
        # log level_no = current step; finish (Approved) or move to step 2 (stays In Progress)
        approval_repo.record_approval(db, submission, approver.id, decision, remark)
    else:
        db.add(FormApprovalLog(
            submission_id=submission.id,
            level_no=submission.current_approval_level,
            action="APPROVED",
            action_by=approver.id,
            remark=remark,
        ))
        next_rule = get_applicable_rule(
            db=db,
            form_master_id=submission.form_master_id,
            creator_level=pos_req.position_level_id,
            level_no=submission.current_approval_level + 1,
        )
        if next_rule:
            submission.current_approval_level += 1
            submission.status_approve = "In Progress"
        else:
            submission.status_approve = "Approved"

    db.commit()
    if advance:  # finance email (off unless FINANCE_EMAIL_ENABLED): next-step approvers, or the requester
        fin_mail.queue_event(
            background_tasks,
            db,
            fin_mail.APPROVED if submission.status_approve == "Approved" else fin_mail.STEP_PENDING,
            submission,
            approver_name=f"{approver.firstname} {approver.lastname}".strip() or None,
        )
    if submission.status_approve == "Approved" and notifications_enabled(submission.form):

        creator = db.query(User).filter(
            User.employee_id == submission.created_by
        ).first()

        if creator and creator.email:

            body = render_form_approved_th({
                "form_id": submission.form_id,
                "form_name": submission.form.form_name if submission.form else "",
                "system_url": f"https://menait-service.vercel.app/mytickets/{submission.form_id}"
            })

            background_tasks.add_task(
                send_email,
                creator.email,
                f"[IT Service] {submission.form_id}",
                body,
                ["itcenter@menatransport.co.th"]
            )
    return {
        "message": "Approved successfully",
        "form_id": submission.form_id,
        "status": submission.status_approve,
        "current_level": submission.current_approval_level,
    }


# ============================================================
# ❌ Reject
# ============================================================

@router.post("/{form_id}/reject")
def reject_submission(
    form_id: str,
    background_tasks: BackgroundTasks,   # 👈 add here

    employee_id: str = Query(...),
    remark: str = Query(...),
    db: Session = Depends(get_db),
):
    submission = db.query(FormSubmission).filter(
        FormSubmission.form_id == form_id
    ).first()
    if not submission:
        raise HTTPException(404, "ไม่พบคำขอนี้ในระบบ")

    if submission.status_approve != "In Progress":
        raise HTTPException(400, "คำขอนี้ไม่ได้อยู่ในสถานะที่อนุมัติได้ กรุณารีเฟรชหน้าจอ")

    requester = get_user_by_employee_id(db, submission.created_by)
    approver = get_user_by_employee_id(db, employee_id)
    if not requester or not approver:
        raise HTTPException(404, "ไม่พบข้อมูลผู้ใช้ในระบบ")

    advance = is_advance_submission(submission)
    level_no = submission.current_approval_level
    if advance and not (remark or "").strip():
        # หน้าจอบังคับอยู่แล้ว แต่ยิง API ตรงด้วยเหตุผลว่างเคยผ่าน ผู้เบิกจะไม่รู้ว่าถูกปฏิเสธเพราะอะไร
        raise HTTPException(400, REJECT_REMARK_REQUIRED)
    if advance:
        # same eligibility as approve, at the current step (v3 §5): a reject at any step → Rejected
        db.refresh(submission, with_for_update=True)
        if submission.status_approve != "In Progress":
            raise HTTPException(400, "คำขอนี้ไม่ได้อยู่ในสถานะที่อนุมัติได้ กรุณารีเฟรชหน้าจอ")
        decision = approval_repo.approval_decision(db, submission, employee_id)
        if not decision["allowed"]:
            raise HTTPException(403, "คุณไม่มีอำนาจไม่อนุมัติคำขอนี้")
        level_no = decision["step"]
    else:
        approver_level = get_employee_position_level(db, employee_id)
        if not approver_level:
            raise HTTPException(403, "ไม่พบระดับตำแหน่งของผู้อนุมัติ กรุณาติดต่อฝ่ายบุคคล")

        pos_req = db.query(Position).filter(
            Position.position_id == requester.position_id
        ).first()
        if not pos_req:
            raise HTTPException(400, "ไม่พบระดับตำแหน่งของผู้ขอเบิก กรุณาติดต่อฝ่ายบุคคล")

        rule = get_applicable_rule_with_fallback(
            db=db,
            form_master_id=submission.form_master_id,
            creator_level=pos_req.position_level_id,
            level_no=submission.current_approval_level,
            requester=requester,
        )
        if not rule:
            raise HTTPException(400, "ไม่พบกติกาการอนุมัติของแบบฟอร์มนี้ กรุณาติดต่อผู้ดูแลระบบ")

        if not can_user_approve(
            db=db,
            rule=rule,
            approver=approver,
            approver_level=approver_level,
            requester=requester,
        ):
            raise HTTPException(403, "คุณไม่มีอำนาจไม่อนุมัติคำขอนี้")

    db.add(FormApprovalLog(
        submission_id=submission.id,
        level_no=level_no,
        action="REJECTED",
        action_by=approver.id,
        remark=remark,
    ))

    submission.status_approve = "Rejected"
    db.commit()
    if advance:
        fin_mail.queue_event(background_tasks, db, fin_mail.REJECTED, submission, remark=remark)
    creator = db.query(User).filter(
        User.employee_id == submission.created_by
    ).first()

    if creator and creator.email and notifications_enabled(submission.form):

        body = render_form_rejected_th({
            "form_id": submission.form_id,
            "form_name": submission.form.form_name if submission.form else "",
            "remark": remark,
            "system_url": f"https://menait-service.vercel.app/mytickets/{submission.form_id}"
        })

        background_tasks.add_task(
            send_email,
            creator.email,
            f"[IT Service] {submission.form_id}",
            body,
            ["itcenter@menatransport.co.th"]
        )
    return {
        "message": "Rejected successfully",
        "form_id": submission.form_id,
        "status": submission.status_approve,
    }


# ============================================================
# 🛠 Approver Responsibility (Admin)
# ============================================================

@router.post("/approvers/divisions")
def assign_divisions(
    payload: ApproverDivisionCreate,
    db: Session = Depends(get_db),
):
    division_ids = set(payload.division_ids)

    for division_id in division_ids:
        row = db.query(FormApproverDivision).filter(
            FormApproverDivision.employee_id == payload.employee_id,
            FormApproverDivision.division_id == division_id,
        ).first()

        if not row:
            db.add(FormApproverDivision(
                employee_id=payload.employee_id,
                division_id=division_id,
                is_active=True,
            ))
        else:
            row.is_active = True

    db.commit()
    approval_repo.clear_context_cache()  # approver-division mappings feed the cached approval context

    return {
        "message": "Divisions assigned",
        "employee_id": payload.employee_id,
        "division_ids": list(division_ids),
    }


@router.get("/approvers/{employee_id}/divisions")
def get_divisions_by_employee(
    employee_id: str,
    db: Session = Depends(get_db),
):
    rows = db.query(FormApproverDivision).filter(
        FormApproverDivision.employee_id == employee_id,
        FormApproverDivision.is_active == True,
    ).all()

    return {
        "employee_id": employee_id,
        "divisions": [r.division_id for r in rows],
    }


@router.delete("/approvers/{employee_id}/divisions/{division_id}")
def remove_division(
    employee_id: str,
    division_id: int,
    db: Session = Depends(get_db),
):
    row = db.query(FormApproverDivision).filter(
        FormApproverDivision.employee_id == employee_id,
        FormApproverDivision.division_id == division_id,
    ).first()

    if not row:
        raise HTTPException(404, "ไม่พบการผูกฝ่ายของผู้อนุมัติ")

    row.is_active = False
    db.commit()
    approval_repo.clear_context_cache()

    return {
        "message": "Division removed",
        "employee_id": employee_id,
        "division_id": division_id,
    }
