"""DB reads + JSON shaping for the Finance advance-cash module. Business rules live in advance_logic."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, exists, false, func, not_, or_
from sqlalchemy.orm import joinedload, aliased

from models.finance_model import FinClearApprovalLog, FinAccount, FinAdvance, FinAdvanceClearItem, FinAdvanceLog
from models.master_model import FormApprovalLog, FormMaster, FormQuestion, FormSubmission, FormSubmissionValue
from models.user_model import Department, Position, Site, User
from services.finance import advance_logic as logic
from services.finance import payee_logic

BKK = ZoneInfo("Asia/Bangkok")
ADVANCE_FORM_TYPE = "Advance"


def today_bkk() -> date:
    return datetime.now(BKK).date()


def bkk_day_start_utc(day: date) -> datetime:
    """00:00 Bangkok on `day`, as a naive UTC datetime (ncacdb stores naive UTC)."""
    return datetime.combine(day, time.min, tzinfo=BKK).astimezone(timezone.utc).replace(tzinfo=None)


def _iso(value):
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)  # naive timestamps in ncacdb are UTC
    return value.isoformat()


def _num(value):
    return float(value) if value is not None else None


def _full_name(user):
    if user is None:
        return None
    return f"{user.firstname or ''} {user.lastname or ''}".strip() or None


def get_advance_submission(db, form_id):
    return (
        db.query(FormSubmission)
        .join(FormMaster, FormMaster.id == FormSubmission.form_master_id)
        .filter(FormMaster.form_type == ADVANCE_FORM_TYPE, FormSubmission.form_id == form_id)
        .first()
    )


def lock_submission_with_values(db, submission_id):
    """SELECT … FOR UPDATE on the form_submissions row — the column-only lock the ADV edit path takes
    (`_advance_edit_state`; approve/reject lock the same row), so no eager outer joins run under FOR UPDATE — then
    the submission with its values and form questions, reloaded after the lock so an edit committed meanwhile is
    what gets guarded."""
    (db.query(FormSubmission.status_approve, FormSubmission.current_approval_level)
     .filter(FormSubmission.id == submission_id)
     .with_for_update()
     .one())
    return (
        db.query(FormSubmission)
        .options(joinedload(FormSubmission.values),
                 joinedload(FormSubmission.form).joinedload(FormMaster.questions))
        .filter(FormSubmission.id == submission_id)
        .populate_existing()
        .one()
    )


def request_values_by_submission(db, submission_ids):
    if not submission_ids:
        return {}
    rows = (
        db.query(FormSubmissionValue, FormQuestion)
        .join(FormQuestion, FormQuestion.id == FormSubmissionValue.question_id)
        .filter(FormSubmissionValue.submission_id.in_(submission_ids))
        .all()
    )
    grouped = {}
    for value, question in rows:
        grouped.setdefault(value.submission_id, []).append({
            "name": question.question_name,
            "type": question.question_type,
            "sort_order": question.sort_order,
            "text": value.value_text,
            "number": value.value_number,
            "date": value.value_date,
        })
    return {sid: logic.pick_request_values(items) for sid, items in grouped.items()}


def people_by_employee_id(db, employee_ids):
    ids = {e for e in employee_ids if e}
    if not ids:
        return {}
    departments = {d.department_id: d.department_name_th for d in db.query(Department).all()}
    sites = {s.site_id: (s.site_name_th, s.site_code) for s in db.query(Site).all()}
    positions = {p.position_id: p.position_name_th for p in db.query(Position).all()}
    people = {}
    for user in db.query(User).filter(User.employee_id.in_(ids)).all():
        site_name, site_code = sites.get(user.site_id, (None, None))
        people[user.employee_id] = {
            "employee_id": user.employee_id,
            "name": _full_name(user),
            "department": departments.get(user.department_id),
            "site": site_name,
            "site_code": site_code,
            "position": positions.get(user.position_id),
        }
    return people


def account_names(db):
    return {a.acc_code: a.acc_name for a in db.query(FinAccount).all()}


def serialize_request(request):
    request = request or {}
    return {
        "purpose": request.get("purpose"),
        "amount": _num(request.get("amount")),
        "use_date": _iso(request.get("use_date")),
        "cost_center": request.get("cost_center"),
        "bank": request.get("bank"),
        "bank_label": logic.bank_label(request.get("bank")),
        "account_no": request.get("account_no"),
        "account_name": request.get("account_name"),
        "payee_type": _payee_type(request.get("payee_type")),
    }


def _payee_type(value):
    """'SELF' / 'SUPPLIER', else None (pre-payee requests have no adv_payee_type answer)."""
    return value if value in (payee_logic.PAYEE_SELF, payee_logic.PAYEE_SUPPLIER) else None


def clear_items_by_advance(db, advance_ids):
    """One query for all advances' clearing lines → {advance_id: [serialized item, ...]} ordered by line_no."""
    ids = [i for i in advance_ids if i is not None]
    grouped = {}
    if not ids:
        return grouped
    rows = (db.query(FinAdvanceClearItem).filter(FinAdvanceClearItem.advance_id.in_(ids))
            .order_by(FinAdvanceClearItem.advance_id, FinAdvanceClearItem.line_no).all())
    for r in rows:
        grouped.setdefault(r.advance_id, []).append({
            "line_no": r.line_no, "expense_date": _iso(r.expense_date), "vehicle": r.vehicle,
            "has_receipt": bool(r.has_receipt), "description": r.description,
            "amount_before_vat": _num(r.amount_before_vat), "vat_amount": _num(r.vat_amount),
            "total_amount": _num(r.total_amount), "wht_amount": _num(r.wht_amount),
            "net_amount": _num(r.net_amount),
        })
    return grouped


def serialize_fin(adv, acc_names, people=None, clear_items=None):
    if adv is None:
        return None
    people = people or {}
    return {
        "acc_code": adv.acc_code,
        "acc_name": acc_names.get(adv.acc_code),
        "voucher_no": adv.voucher_no,
        "voucher_date": _iso(adv.voucher_date),
        "payment_doc_no": adv.payment_doc_no,
        "purpose": adv.purpose,
        "amount_paid": _num(adv.amount_paid),
        "transfer_date": _iso(adv.transfer_date),
        "clear_due_date": _iso(adv.clear_due_date),
        "paid_by": adv.paid_by,
        "paid_by_name": (people.get(adv.paid_by) or {}).get("name"),
        "paid_at": _iso(adv.paid_at),
        "clear_date": _iso(adv.clear_date),
        "amount_actual": _num(adv.amount_actual),
        "clear_doc_no": adv.clear_doc_no,
        "original_received_date": _iso(getattr(adv, "original_received_date", None)),
        "settle_amount": _num(adv.settle_amount),
        "settle_date": _iso(adv.settle_date),
        "remark": adv.remark,
        "clear_submitted_at": _iso(adv.clear_submitted_at),
        "review_remark": adv.review_remark,
        "closed_by": adv.closed_by,
        "closed_by_name": (people.get(adv.closed_by) or {}).get("name"),
        "closed_at": _iso(adv.closed_at),
        "fin_status": adv.fin_status,
        "clear_items": clear_items or [],
    }


def serialize_advance(sub, adv, request, people, acc_names, today, clear_items=None):
    status, overdue = logic.derive_status(
        sub.status_approve,
        adv.fin_status if adv is not None else None,
        adv.clear_due_date if adv is not None else None,
        today,
    )
    requester = people.get(sub.created_by) or {
        "employee_id": sub.created_by, "name": None, "department": None, "site": None, "site_code": None,
        "position": None,
    }
    return {
        "form_id": sub.form_id,
        "submission_id": sub.id,
        "created_at": _iso(sub.created_at),
        "status_approve": sub.status_approve,
        "status": status,
        "status_label": logic.STATUS_LABELS[status],
        "overdue": overdue,
        "requester": requester,
        "request": serialize_request(request),
        "fin": serialize_fin(adv, acc_names, people, clear_items),
    }


def _scoped_query(db, entities, *, employee_id=None, acc_code=None, date_from=None, date_to=None,
                  cost_center=None, q=None, department=None, same_department_as=None, same_division_as=None):
    """Advance submissions (+ optional fin row) in scope. date_from/date_to filter form_submissions.created_at by
    Bangkok calendar day — the same field the FE month filter uses (toBkkYM(item.created_at))."""
    query = (
        db.query(*entities)
        .select_from(FormSubmission)
        .join(FormMaster, FormMaster.id == FormSubmission.form_master_id)
        .outerjoin(FinAdvance, FinAdvance.submission_id == FormSubmission.id)
        .filter(FormMaster.form_type == ADVANCE_FORM_TYPE)
    )
    if employee_id:
        query = query.filter(FormSubmission.created_by == employee_id)
    if acc_code:
        query = query.filter(FinAdvance.acc_code == acc_code)
    if date_from:
        query = query.filter(FormSubmission.created_at >= bkk_day_start_utc(date_from))
    if date_to:
        query = query.filter(FormSubmission.created_at < bkk_day_start_utc(date_to + timedelta(days=1)))
    if cost_center:
        query = query.filter(_has_answer("adv_cost_center", lambda text: text == cost_center))
    if department:
        # aliased: the options/summary queries also join users/departments, and an un-aliased EXISTS would
        # auto-correlate to them and lose its FROM
        u, d = aliased(User), aliased(Department)
        query = query.filter(exists().where(
            u.employee_id == FormSubmission.created_by,
            d.department_id == u.department_id,
            d.department_name_th == department))
    if same_department_as:
        # ทั้งแผนก (ผู้ใช้สั่ง 19/12/2026): ผู้เบิกอยู่ department_id เดียวกับคนนี้ · คนที่ไม่มีแผนกไม่เห็นใบใคร
        u, me = aliased(User), aliased(User)
        mine = (db.query(me.department_id).filter(me.employee_id == same_department_as,
                                                  me.department_id.isnot(None)).scalar_subquery())
        query = query.filter(exists().where(u.employee_id == FormSubmission.created_by,
                                            u.department_id == mine))
    if same_division_as:
        # ทั้งฝ่าย (ผู้ใช้สั่ง 19/12/2026): แผนกของผู้เบิกอยู่ division_id เดียวกับแผนกของคนนี้ · ไม่มีฝ่าย = ไม่เห็นใบใคร
        u, d, me, md = aliased(User), aliased(Department), aliased(User), aliased(Department)
        mine = (db.query(md.division_id).select_from(me)
                .join(md, md.department_id == me.department_id)
                .filter(me.employee_id == same_division_as, md.division_id.isnot(None))
                .scalar_subquery())
        query = query.filter(exists().where(u.employee_id == FormSubmission.created_by,
                                            d.department_id == u.department_id,
                                            d.division_id == mine))
    q = logic.clean_q(q)
    if q:
        query = query.filter(_search_condition(q))
    return query


def _has_answer(question_name, value_condition):
    """EXISTS an answer to `question_name` whose value_text satisfies value_condition(text_column).
    Aliased tables: the options query joins form_submission_values / form_questions, and an un-aliased EXISTS
    would auto-correlate to them and lose its FROM."""
    v, qn = aliased(FormSubmissionValue), aliased(FormQuestion)
    return exists().where(
        v.submission_id == FormSubmission.id,
        qn.id == v.question_id,
        qn.question_name == question_name,
        value_condition(v.value_text),
    )


def _search_condition(q):
    """ILIKE on form_id, requester employee_id / name (users), purpose (fin_advances.purpose or the adv_purpose
    answer). `%` and `_` in q are matched literally."""
    pattern = f"%{logic.escape_like(q)}%"

    def like(column):
        return column.ilike(pattern, escape="\\")

    u = aliased(User)  # see the department filter: never correlate to an outer users join
    requester = exists().where(
        u.employee_id == FormSubmission.created_by,
        or_(like(u.employee_id), like(u.firstname), like(u.lastname),
            like(func.concat_ws(" ", u.firstname, u.lastname))),
    )
    return or_(like(FormSubmission.form_id), requester, like(FinAdvance.purpose), like(FinAdvance.voucher_no),
               _has_answer("adv_purpose", like))


def status_clause(statuses):
    """SQL for 'derived status in statuses' (translated from logic.status_condition_spec)."""
    clauses = []
    for status in statuses:
        spec = logic.status_condition_spec(status)
        if spec is None:
            continue
        parts = [FormSubmission.status_approve.in_(spec["approve"])]
        if spec["fin"] is not None:
            fin = []
            if spec["fin"]:
                fin.append(FinAdvance.fin_status.in_(spec["fin"]))
            if spec["fin_null"]:
                fin.append(FinAdvance.id.is_(None))
            parts.append(or_(*fin))
        clauses.append(and_(*parts))
    return or_(*clauses) if clauses else false()


def overdue_clause(today):
    """derive_status's overdue: fin_status in (PAID, SENT_BACK) and clear_due_date before today (Bangkok).
    Also requires Approved, which a PAID/SENT_BACK fin row always is (a resubmit moves fin_status off PAID)."""
    return and_(FormSubmission.status_approve == "Approved",
                FinAdvance.fin_status.in_(logic.OVERDUE_FIN_STATUSES),
                FinAdvance.clear_due_date.isnot(None),
                FinAdvance.clear_due_date < today)


def _serialize_rows(db, rows):
    requests = request_values_by_submission(db, [sub.id for sub, _ in rows])
    people = people_by_employee_id(
        db, [sub.created_by for sub, _ in rows]
        + [a.paid_by for _, a in rows if a is not None] + [a.closed_by for _, a in rows if a is not None])
    acc_names = account_names(db)
    today = today_bkk()
    clear_items = clear_items_by_advance(db, [a.id for _, a in rows if a is not None])
    return [serialize_advance(sub, adv, requests.get(sub.id), people, acc_names, today,
                              clear_items.get(adv.id) if adv is not None else None) for sub, adv in rows]


def _filter_options(db, **scope):
    """Distinct non-empty cost centers / requester department names in scope (no status, overdue, cost_center or
    department filter), sorted — the FE fills its two dropdowns from this."""
    centers = (_scoped_query(db, (FormSubmissionValue.value_text,), **scope)
               .join(FormSubmissionValue, FormSubmissionValue.submission_id == FormSubmission.id)
               .join(FormQuestion, FormQuestion.id == FormSubmissionValue.question_id)
               .filter(FormQuestion.question_name == "adv_cost_center",
                       FormSubmissionValue.value_text.isnot(None), FormSubmissionValue.value_text != "")
               .distinct().all())
    depts = (_scoped_query(db, (Department.department_name_th,), **scope)
             .join(User, User.employee_id == FormSubmission.created_by)
             .join(Department, Department.department_id == User.department_id)
             .filter(Department.department_name_th.isnot(None), Department.department_name_th != "")
             .distinct().all())
    return {"cost_centers": sorted({r[0] for r in centers}), "departments": sorted({r[0] for r in depts})}


def list_advances(db, *, status=None, overdue=None, employee_id=None, acc_code=None, date_from=None, date_to=None):
    """The full (unpaged) list, newest id first. `status` may be a comma list of derived statuses."""
    query = _scoped_query(db, (FormSubmission, FinAdvance), employee_id=employee_id, acc_code=acc_code,
                          date_from=date_from, date_to=date_to)
    rows = query.order_by(FormSubmission.id.desc()).all()
    items = _serialize_rows(db, rows)
    if status:
        wanted = set(logic.parse_id_list(status))
        items = [item for item in items if item["status"] in wanted]
    if overdue is not None:
        items = [item for item in items if item["overdue"] == overdue]
    return items


def list_advances_page(db, *, page, page_size, statuses=None, overdue=None, employee_id=None, acc_code=None,
                       date_from=None, date_to=None, cost_center=None, q=None, department=None,
                       sort="desc", same_department_as=None, same_division_as=None):
    """Server-side paging (v3 §9): status/overdue/search filtering and paging run in SQL. Queries: summary
    GROUP BY, total count, one page, then one batch each for values, people, accounts and clear items."""
    scope = dict(employee_id=employee_id, acc_code=acc_code, date_from=date_from, date_to=date_to,
                 cost_center=logic.clean_text(cost_center), q=q, department=logic.clean_text(department),
                 same_department_as=logic.clean_text(same_department_as),
                 same_division_as=logic.clean_text(same_division_as))
    today = today_bkk()
    overdue_flag = case((overdue_clause(today), 1), else_=0)
    overdue_paid = case((overdue_clause(today), FinAdvance.amount_paid), else_=0)
    group_rows = (
        _scoped_query(db, (FormSubmission.status_approve, FinAdvance.fin_status, func.count(),
                           func.coalesce(func.sum(overdue_flag), 0), func.sum(FinAdvance.amount_paid),
                           func.coalesce(func.sum(overdue_paid), 0)), **scope)
        .group_by(FormSubmission.status_approve, FinAdvance.fin_status).all()
    )
    summary = logic.fold_summary([(a, f, int(n), int(o), amt, o_amt) for a, f, n, o, amt, o_amt in group_rows])

    filtered = _scoped_query(db, (FormSubmission, FinAdvance), **scope)
    if statuses:
        filtered = filtered.filter(status_clause(statuses))
    if overdue is True:
        filtered = filtered.filter(overdue_clause(today))
    elif overdue is False:
        filtered = filtered.filter(not_(func.coalesce(overdue_clause(today), false())))
    total = filtered.order_by(None).with_entities(func.count(FormSubmission.id)).scalar() or 0
    direction = (lambda c: c.asc()) if sort == "asc" else (lambda c: c.desc())
    rows = (filtered.order_by(direction(FormSubmission.created_at), direction(FormSubmission.id))
            .offset((page - 1) * page_size).limit(page_size).all())
    return {"items": _serialize_rows(db, rows), "total": int(total), "page": page, "page_size": page_size,
            "summary": summary,
            "options": _filter_options(db, **{k: v for k, v in scope.items()
                                              if k not in ("cost_center", "department")})}


def get_advance_detail(db, form_id):
    sub = get_advance_submission(db, form_id)
    if sub is None:
        return None
    adv = db.query(FinAdvance).filter(FinAdvance.submission_id == sub.id).first()
    item = serialize_advance(
        sub, adv,
        request_values_by_submission(db, [sub.id]).get(sub.id),
        people_by_employee_id(db, [sub.created_by] + ([adv.paid_by, adv.closed_by] if adv is not None else [])),
        account_names(db),
        today_bkk(),
        clear_items_by_advance(db, [adv.id]).get(adv.id) if adv is not None else None,
    )
    approval_rows = (
        db.query(FormApprovalLog, User)
        .outerjoin(User, User.id == FormApprovalLog.action_by)
        .filter(FormApprovalLog.submission_id == sub.id)
        .order_by(FormApprovalLog.id.asc())
        .all()
    )
    item["approval_logs"] = [
        {"level_no": log.level_no, "action": log.action, "remark": log.remark,
         "action_at": _iso(log.action_at), "actor_name": _full_name(user)}
        for log, user in approval_rows
    ]
    fin_rows = []
    if adv is not None:
        fin_rows = (db.query(FinAdvanceLog).filter(FinAdvanceLog.advance_id == adv.id)
                    .order_by(FinAdvanceLog.id.asc()).all())
    clear_rows = (db.query(FinClearApprovalLog).filter(FinClearApprovalLog.form_id == form_id)
                  .order_by(FinClearApprovalLog.id).all())
    # ชื่อคนทำ ให้ประวัติโชว์ชื่อแทนรหัสพนักงาน (รอบทดสอบ UI 20/10/2026)
    actors = {r.action_by for r in [*fin_rows, *clear_rows] if r.action_by}
    names = {k: v.get("name") for k, v in people_by_employee_id(db, list(actors)).items()} if actors else {}
    item["fin_logs"] = [
        {"action": log.action, "changes": {k: v for k, v in (log.changes or {}).items() if k != "snapshot"} or log.changes, "remark": log.remark,
         "action_by": log.action_by, "action_by_name": names.get(log.action_by), "created_at": _iso(log.created_at)}
        for log in fin_rows
    ]
    item["clear_logs"] = [
        {"step": r.step, "action": r.action, "clause": r.clause, "remark": r.remark,
         "action_by": r.action_by, "action_by_name": names.get(r.action_by), "created_at": _iso(r.created_at)}
        for r in clear_rows
    ]
    return item


def outstanding_summary(db):
    items = [i for i in list_advances(db) if i["status"] in (logic.AWAITING_CLEARING, logic.SENT_BACK, logic.AWAITING_REVIEW)]
    by_employee, by_account = {}, {}
    for item in items:
        amount = item["fin"]["amount_paid"] or 0.0
        person = item["requester"]
        emp = by_employee.setdefault(person["employee_id"], {
            "employee_id": person["employee_id"], "name": person["name"], "department": person["department"],
            "count": 0, "amount_paid": 0.0, "overdue": 0,
        })
        emp["count"] += 1
        emp["amount_paid"] = round(emp["amount_paid"] + amount, 2)
        emp["overdue"] += 1 if item["overdue"] else 0
        acc = by_account.setdefault(item["fin"]["acc_code"], {
            "acc_code": item["fin"]["acc_code"], "acc_name": item["fin"]["acc_name"], "count": 0, "amount_paid": 0.0,
        })
        acc["count"] += 1
        acc["amount_paid"] = round(acc["amount_paid"] + amount, 2)
    return {
        "total_count": len(items),
        "total_amount": round(sum((i["fin"]["amount_paid"] or 0.0) for i in items), 2),
        "by_employee": sorted(by_employee.values(), key=lambda e: -e["amount_paid"]),
        "by_account": sorted(by_account.values(), key=lambda a: -a["amount_paid"]),
    }
