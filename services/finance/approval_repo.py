"""DB loading for ADV approval by amount. Rules live in approval_logic (pure)."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from sqlalchemy import or_

from models.finance_model import FinAdvance, FinApprovalTier
from models.form_approver_division import FormApproverDivision
from models.master_model import FormApprovalLog, FormMaster, FormSubmission
from models.user_model import Department, Position, User
from services.finance import advance_repo
from services.finance import approval_logic as rules
from services.finance.advance_logic import IN_APPROVAL_FIN_STATUSES, AdvanceRuleError


@dataclass
class ApprovalContext:
    tiers: list = field(default_factory=list)
    people: dict = field(default_factory=dict)
    mappings: dict = field(default_factory=dict)


def load_tiers(db):
    return [
        {"clause": t.clause, "amount_max": t.amount_max, "min_level": t.min_level,
         "approver_label": t.approver_label, "sort_order": t.sort_order}
        for t in db.query(FinApprovalTier).order_by(FinApprovalTier.sort_order).all()
    ]


def list_tiers(db):
    return [{**t, "amount_max": float(t["amount_max"]) if t["amount_max"] is not None else None}
            for t in load_tiers(db)]


def load_people(db):
    rows = db.query(User, Position.position_level_id, Department.division_id).outerjoin(
        Position, Position.position_id == User.position_id).outerjoin(
        Department, Department.department_id == User.department_id).all()
    return {
        user.employee_id: {"employee_id": user.employee_id, "id": user.id, "level": level,
                           "department_id": user.department_id, "division_id": division_id,
                           "site_id": user.site_id, "active": user.employee_status == "Active"}
        for user, level, division_id in rows if user.employee_id
    }


def load_mappings(db):
    mappings = {}
    rows = db.query(FormApproverDivision).filter(FormApproverDivision.is_active == True).all()  # noqa: E712
    for row in rows:
        mappings.setdefault(row.employee_id, set()).add(row.division_id)
    return mappings


# v3 §9: users/tiers/mappings change rarely, so the context is cached in-process for 60 s (level, department and division
# changes apply within a minute). One global entry (no key); the lock guards the swap, loading happens outside it.
# The cached ApprovalContext is SHARED and READ-ONLY: never mutate tiers/people/mappings (copy first).
# Authorization decisions (approve/reject) must use load_context(db, fresh=True); writers of approver-division
# mappings / approval tiers must call clear_context_cache(); readers that look up a person use ensure_people().
CONTEXT_TTL_SECONDS = 60
_clock = time.monotonic
_ctx_lock = threading.Lock()
_ctx_cache = None  # (expires_at, ApprovalContext)


def clear_context_cache():
    global _ctx_cache
    with _ctx_lock:
        _ctx_cache = None


def load_context(db, fresh=False) -> ApprovalContext:
    """The (read-only, shared) approval context. fresh=True bypasses the cache and refreshes it."""
    global _ctx_cache
    if not fresh:
        with _ctx_lock:
            hit = _ctx_cache
        if hit is not None and _clock() < hit[0]:
            return hit[1]
    ctx = ApprovalContext(tiers=load_tiers(db), people=load_people(db), mappings=load_mappings(db))
    with _ctx_lock:
        _ctx_cache = (_clock() + CONTEXT_TTL_SECONDS, ctx)
    return ctx


def ensure_people(db, ctx: ApprovalContext, *employee_ids) -> ApprovalContext:
    """`ctx` when it knows every given id; otherwise (e.g. a user created within the cache TTL) one fresh reload."""
    if all(i is None or i in ctx.people for i in employee_ids):
        return ctx
    return load_context(db, fresh=True)


def describe(db, requester_employee_id, amount, ctx: ApprovalContext | None = None):
    """v2 keys (clause, approver_label, min_level, required_level = final step, direct_level) + steps."""
    ctx = ctx or ensure_people(db, load_context(db), requester_employee_id)
    return rules.evaluate(ctx.tiers, ctx.people, ctx.mappings, requester_employee_id, amount)


def _amount_of(db, submission_id):
    return (advance_repo.request_values_by_submission(db, [submission_id]).get(submission_id) or {}).get("amount")


# ---------------------------- approval rounds ----------------------------

def _log_dict(log):
    return {"id": log.id, "level_no": log.level_no, "action": log.action, "action_by": log.action_by,
            "action_at": log.action_at, "remark": log.remark}


def round_logs_by_submission(db, submission_ids) -> dict:
    """{submission_id: current-round logs} in one query."""
    ids = [i for i in submission_ids if i is not None]
    if not ids:
        return {}
    grouped = {}
    rows = (db.query(FormApprovalLog).filter(FormApprovalLog.submission_id.in_(ids))
            .order_by(FormApprovalLog.id.asc()).all())
    for row in rows:
        grouped.setdefault(row.submission_id, []).append(_log_dict(row))
    return {sid: rules.current_round(logs) for sid, logs in grouped.items()}


def current_round_logs(db, submission_id) -> list:
    """form_approval_logs after the latest RESUBMITTED marker, or all of them when there is none."""
    return round_logs_by_submission(db, [submission_id]).get(submission_id, [])


# ---------------------------- current step ----------------------------

def approval_decision(db, submission, approver_employee_id) -> dict:
    """Eligibility for the submission's current step + what an approval would do (see rules.decide)."""
    ctx = load_context(db, fresh=True)  # authorization: never decide on a stale level/active/department
    try:
        info = describe(db, submission.created_by, _amount_of(db, submission.id), ctx)
    except AdvanceRuleError:
        return {"allowed": False}
    return rules.decide(info, ctx.people, ctx.mappings, submission.created_by, approver_employee_id,
                        submission.current_approval_level, current_round_logs(db, submission.id))


def can_approve_submission(db, submission, approver_employee_id) -> bool:
    return approval_decision(db, submission, approver_employee_id)["allowed"]


def record_approval(db, submission, approver_user_id, decision, remark=None):
    """Log the current step (level_no = step); a dynamic skip also logs each step it satisfied.
    Then finish (Approved) or move to the next step (stays In Progress)."""
    step = decision["step"]
    submission.current_approval_level = step
    db.add(FormApprovalLog(submission_id=submission.id, level_no=step, action=rules.ACTION_APPROVED,
                           action_by=approver_user_id, remark=remark))
    by_step = {s["step"]: s for s in decision["steps"]}
    for skipped in decision["skipped"]:
        db.add(FormApprovalLog(
            submission_id=submission.id, level_no=skipped, action=rules.ACTION_APPROVED,
            action_by=approver_user_id,
            remark=rules.skip_note(by_step[skipped], step, decision["approver_level"],
                                   decision.get("approver_employee_id"))))
    if decision["outcome"] == rules.OUTCOME_APPROVED:
        submission.status_approve = "Approved"
    else:
        submission.current_approval_level = decision["next_step"]
        submission.status_approve = "In Progress"


def _users_by_id(db, user_ids):
    ids = {i for i in user_ids if i is not None}
    if not ids:
        return {}
    return {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()}


def detail_approval(db, submission, amount) -> dict:
    """The detail `approval` block: v2 keys + steps, current_step, step_approvals (current round)."""
    ctx = ensure_people(db, load_context(db), submission.created_by)
    info = describe(db, submission.created_by, amount, ctx)
    logs = current_round_logs(db, submission.id)
    state = rules.evaluate_step(info, ctx.people, ctx.mappings, submission.created_by,
                                submission.current_approval_level, logs)
    approvals = rules.step_approvals(logs)
    users = _users_by_id(db, [a["action_by"] for a in approvals])
    step_approvals = []
    for approval in approvals:
        user = users.get(approval["action_by"])
        step_approvals.append({
            "step": approval["step"],
            "employee_id": user.employee_id if user is not None else None,
            "name": advance_repo._full_name(user),
            "action_at": advance_repo._iso(approval["action_at"]),
        })
    return {"clause": info["clause"], "approver_label": info["approver_label"],
            "required_level": info["required_level"], "steps": info["steps"],
            "current_step": state["step"], "step_approvals": step_approvals}


def suggested_approvers(db, submission) -> dict:
    """The lowest eligible approvers of the submission's current step (share link)."""
    requester_id = submission.created_by
    ctx = ensure_people(db, load_context(db), requester_id)
    info = describe(db, requester_id, _amount_of(db, submission.id), ctx)
    requester = ctx.people[requester_id]
    state = rules.evaluate_step(info, ctx.people, ctx.mappings, requester_id, submission.current_approval_level,
                                current_round_logs(db, submission.id))
    direct = rules.direct_approvers(ctx.people.values(), requester, state["required_level"], ctx.mappings,
                                    state["excluded"], state.get("approver"))
    details = advance_repo.people_by_employee_id(db, [p["employee_id"] for p in direct])
    approvers = []
    for p in direct:
        d = details.get(p["employee_id"]) or {}
        approvers.append({"employee_id": p["employee_id"], "name": d.get("name"),
                          "position": d.get("position"), "department": d.get("department")})
    approvers.sort(key=lambda a: (a["name"] or "", a["employee_id"]))
    return {"requester_employee_id": requester_id, "clause": info["clause"],
            "approver_label": info["approver_label"], "required_level": info["required_level"],
            "steps": info["steps"], "step": state["step"], "total_steps": state["total_steps"],
            "step_required_level": state["required_level"], "step_label": state["label"],
            "approvers": approvers}


def _in_progress_advances(db):
    """In Progress advances still waiting for an approver: one sent back / withdrawn to the requester (fin row
    RETURNED or CANCELLED while In Progress) sits with the requester, not in anyone's queue."""
    return (
        db.query(FormSubmission)
        .join(FormMaster, FormMaster.id == FormSubmission.form_master_id)
        .outerjoin(FinAdvance, FinAdvance.submission_id == FormSubmission.id)
        .filter(FormMaster.form_type == advance_repo.ADVANCE_FORM_TYPE,
                FormSubmission.status_approve == "In Progress",
                or_(FinAdvance.id.is_(None), FinAdvance.fin_status.is_(None),
                    FinAdvance.fin_status.notin_(IN_APPROVAL_FIN_STATUSES)))
        .order_by(FormSubmission.id.desc())
        .all()
    )


def is_with_requester(db, submission) -> bool:
    """ใบ In Progress ที่ถูกตีกลับ/ดึงกลับไปแก้ (หรือยกเลิกแล้ว) — อนุมัติ/ไม่อนุมัติไม่ได้จนกว่าผู้เบิกจะส่งใหม่"""
    fin_status = db.query(FinAdvance.fin_status).filter(FinAdvance.submission_id == submission.id).scalar()
    return fin_status in IN_APPROVAL_FIN_STATUSES


def _may_approve_any_step(ctx, approver, requester, info) -> bool:
    for spec in info["steps"]:
        if rules.may_approve(ctx.people.values(), approver, requester, spec["required_level"], ctx.mappings, (),
                             spec.get("approver"), spec.get("stand_in_level")):
            return True
    return False


def team_submission_ids(db, employee_id) -> set:
    """ใบเบิกที่ผู้อนุมัติคนนี้ดูได้ทุกสถานะ (ผู้ใช้สั่ง 01/12/2026 'คนที่ตัวเองมีสิทธิ์อนุมัติ'): มีสิทธิ์อนุมัติขั้นใดขั้นหนึ่ง
    ในสายของใบนั้น (ตามยอดของใบ) หรือเคยลงชื่ออนุมัติ/ไม่อนุมัติใบนั้น · ไม่รวมใบของตัวเอง · superadmin เห็นทุกใบ"""
    ctx = load_context(db)
    subs = (db.query(FormSubmission.id, FormSubmission.created_by)
            .join(FormMaster, FormMaster.id == FormSubmission.form_master_id)
            .filter(FormMaster.form_type == advance_repo.ADVANCE_FORM_TYPE,
                    FormSubmission.created_by != employee_id)
            .all())
    if not subs:
        return set()
    if rules.is_superadmin(employee_id):
        return {sid for sid, _ in subs}
    ctx = ensure_people(db, ctx, employee_id, *{c for _, c in subs})
    approver = ctx.people.get(employee_id)
    visible = set()
    me = db.query(User.id).filter(User.employee_id == employee_id).scalar()
    if me is not None:
        visible |= {sid for (sid,) in db.query(FormApprovalLog.submission_id)
                    .filter(FormApprovalLog.action_by == me, FormApprovalLog.level_no >= 1)
                    .filter(FormApprovalLog.submission_id.in_([sid for sid, _ in subs])).distinct().all()}
    if approver is None or approver.get("level") is None:
        return visible
    pending = [sid for sid, _ in subs if sid not in visible]
    amounts = {sid: v.get("amount") for sid, v in advance_repo.request_values_by_submission(db, pending).items()}
    memo = {}
    for sid, created_by in subs:
        if sid in visible:
            continue
        requester = ctx.people.get(created_by)
        if requester is None:
            continue
        key = (created_by, str(amounts.get(sid)))
        if key not in memo:
            try:
                info = describe(db, created_by, amounts.get(sid), ctx)
                memo[key] = _may_approve_any_step(ctx, approver, requester, info)
            except AdvanceRuleError:
                memo[key] = False
        if memo[key]:
            visible.add(sid)
    return visible


def approved_in_current_round(db, submission, user_id) -> bool:
    """ผู้อนุมัติคนนี้ลงชื่ออนุมัติขั้นใดขั้นหนึ่งในรอบปัจจุบันของใบนี้ (หลังส่งใหม่ครั้งล่าสุด)"""
    return any(log.get("action") == rules.ACTION_APPROVED and (log.get("level_no") or 0) >= 1
               and log.get("action_by") == user_id
               for log in current_round_logs(db, submission.id))


def pending_for(db, employee_id):
    """ADV In Progress items whose *current* step this user can approve; tab per step."""
    subs = _in_progress_advances(db)
    ctx = ensure_people(db, load_context(db), employee_id, *[s.created_by for s in subs])
    approver = ctx.people.get(employee_id)
    superadmin = rules.is_superadmin(employee_id)
    if approver is None or (approver["level"] is None and not superadmin):
        return []
    ids = [s.id for s in subs]
    requests = advance_repo.request_values_by_submission(db, ids)
    rounds = round_logs_by_submission(db, ids)
    people_info = advance_repo.people_by_employee_id(db, [s.created_by for s in subs])
    items = []
    for sub in subs:
        requester = ctx.people.get(sub.created_by)
        if requester is None:
            continue
        request = requests.get(sub.id) or {}
        try:
            result = describe(db, sub.created_by, request.get("amount"), ctx)
        except AdvanceRuleError:
            continue
        state = rules.evaluate_step(result, ctx.people, ctx.mappings, sub.created_by, sub.current_approval_level,
                                    rounds.get(sub.id, []))
        normal = approver["level"] is not None and rules.may_approve(
            ctx.people.values(), approver, requester, state["required_level"], ctx.mappings, state["excluded"],
            state.get("approver"), state.get("stand_in_level"))
        if not normal and not rules.superadmin_may_approve(employee_id, sub.created_by, requester):
            continue
        items.append({
            "form_id": sub.form_id,
            "submission_id": sub.id,
            "created_at": advance_repo._iso(sub.created_at),
            "requester": people_info.get(sub.created_by) or {
                "employee_id": sub.created_by, "name": None, "department": None, "site": None, "site_code": None,
                "position": None},
            "request": advance_repo.serialize_request(request),
            "tier": {"clause": result["clause"], "approver_label": result["approver_label"],
                     "required_level": result["required_level"]},
            "step": state["step"],
            "total_steps": state["total_steps"],
            "step_required_level": state["required_level"],
            "step_label": state["label"],
            "tab": (rules.approval_tab(approver["level"], state["direct_level"]) if normal else rules.TAB_MINE),
        })
    return items
