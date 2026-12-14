"""ขั้นผู้บริหารของค่าเดินทางยอดสูง (Bew 14/12/2026) — กฎล้วน ไม่ต่อฐาน"""
from services.finance import petty_exec as E


def _p(eid, level, division, active=True):
    return {"employee_id": eid, "id": int(eid[-3:]), "level": level, "division_id": division, "active": active}


PEOPLE = {p["employee_id"]: p for p in [
    _p("100001", 1, 22),            # คนขับ ลาดกระบัง
    _p("100002", 5, 22),            # ผจก.ฝ่ายจัดส่งลาดกระบัง
    _p("100003", 6, 22),            # ผจก.อาวุโส ฝ่ายเดียวกัน
    _p("100004", 5, 15),            # ผจก. ฝ่ายอื่น
    _p("100005", 5, 22, active=False),
    _p("100006", 1, 28),            # พนักงาน HR (ฝ่ายไม่มีผู้จัดการ)
    _p("650400", 7, 29),            # รอง ผอ. ผูกฝ่าย 22
    _p("670488", 8, 29),            # ผอ.ปฏิบัติการ ผูกฝ่าย 15
    _p("660338", 8, 29),            # ผอ.สนับสนุน ผูกฝ่าย 28
    _p("563328", 9, 29),            # ระดับ 9 ดูแลฝ่าย 15/22
    _p("360002", 9, 29),            # ระดับ 9 ดูแลฝ่าย 28
    _p("660239", 9, 29),            # ไม่ใช่ผู้อนุมัติงานการเงิน
]}
MAPPINGS = {"650400": {14, 22, 23}, "670488": {15, 16}, "660338": {28}}
SPEC = {"exec_approval": {"min_amount": 1000}}


def _ids(rows):
    return [p["employee_id"] for p in rows]


def test_needs_exec_at_threshold():
    assert E.needs_exec(SPEC, 1000) is True
    assert E.needs_exec(SPEC, "999.99") is False
    assert E.needs_exec({}, 5000) is False
    assert E.needs_exec(None, 5000) is False


def test_div_managers_same_division_active_higher_level():
    assert _ids(E.div_managers(PEOPLE, "100001")) == ["100002", "100003"]
    # ผจก.เปิดใบเอง → เหลือคนที่ระดับสูงกว่า
    assert _ids(E.div_managers(PEOPLE, "100002")) == ["100003"]


def test_path_exec_deputy_notified_first_but_top_can_stand_in():
    eligible, notify = E.path_execs(PEOPLE, MAPPINGS, "100001")
    assert _ids(eligible) == ["650400", "563328"]
    assert _ids(notify) == ["650400"]


def test_path_exec_without_deputy_goes_to_director():
    eligible, notify = E.path_execs(PEOPLE, MAPPINGS, "100006")
    assert _ids(eligible) == ["660338", "360002"]
    assert _ids(notify) == ["660338"]


def test_plan_skips_step_without_people():
    assert E.plan(PEOPLE, MAPPINGS, "100001") == [E.STEP_DIV_MGR, E.STEP_PATH_EXEC]
    assert E.plan(PEOPLE, MAPPINGS, "100006") == [E.STEP_PATH_EXEC]


def test_excluded_and_self_never_approve():
    assert not E.can_approve(PEOPLE, MAPPINGS, "100001", E.STEP_PATH_EXEC, "660239")
    assert not E.can_approve(PEOPLE, MAPPINGS, "100002", E.STEP_DIV_MGR, "100002")
    assert E.can_approve(PEOPLE, MAPPINGS, "100001", E.STEP_PATH_EXEC, "563328")
    assert not E.can_approve(PEOPLE, MAPPINGS, "100001", E.STEP_DIV_MGR, "100004")


def test_never_email_can_approve_but_gets_no_email():
    people = {k: v for k, v in PEOPLE.items() if k not in ("650400",)}
    eligible, notify = E.path_execs(people, MAPPINGS, "100001")
    assert "563328" in _ids(eligible) and notify == [p for p in notify if p["employee_id"] == "563328"]
    _, notify = E.approvers(people, MAPPINGS, "100001", E.STEP_PATH_EXEC)
    assert notify == []
    assert E.can_approve(people, MAPPINGS, "100001", E.STEP_PATH_EXEC, "563328")


def test_next_step():
    steps = [E.STEP_DIV_MGR, E.STEP_PATH_EXEC]
    assert E.next_step(steps, E.STEP_DIV_MGR) == E.STEP_PATH_EXEC
    assert E.next_step(steps, E.STEP_PATH_EXEC) is None
    assert E.next_step([E.STEP_PATH_EXEC], E.STEP_DIV_MGR) == E.STEP_PATH_EXEC
    assert E.next_step([E.STEP_DIV_MGR], E.STEP_DIV_MGR) is None
