"""ขั้นผู้บริหาร (spec exec_approval · Bew 14/12/2026) — ระดับ route เรียกฟังก์ชันตรง

ผู้ขอเบิก 55555 (ระดับ 1 ฝ่าย 7) · ผจก.ฝ่าย 600090 (ระดับ 5 ฝ่าย 7) · รอง ผอ. 700070 (ระดับ 7 ผูกฝ่าย 7)
ผอ.สาย 800080 (ระดับ 8 ผูกฝ่าย 7) · หัวหน้า TOA 600050 (ระดับ 3) · เจ้าของเงินสด 12345
ใช้ประเภทค่าชั่งของชุดทดสอบเดิม แค่เติม exec_approval ลง spec (กติกาไม่ผูกกับประเภท)
"""
import pytest
from fastapi import HTTPException

from routes.finance import petty_routes as R
from schemas.finance_petty_schema import ClaimIn, HeadApproveIn, ReturnIn
from services.finance import petty_repo as repo

from tests.finance.test_petty_head_routes import _person, _toa, mails  # noqa: F401
from tests.finance.test_petty_routes import WEIGH_SPEC


def _line(monkeypatch, with_mgr=True):
    people = {p["employee_id"]: p for p in (
        _person("55555", 10, 1), _person("600050", 11, 3), _person("12345", 13, 4, dept=99, division=99),
        _person("700070", 15, 7, dept=1, division=29), _person("800080", 16, 8, dept=1, division=29),
        *([_person("600090", 12, 5)] if with_mgr else []),
    )}
    mappings = {"700070": {7}, "800080": {7}}
    monkeypatch.setattr(repo, "line_context", lambda db, fresh=True: (people, mappings))
    return people


@pytest.fixture
def exec_type(db_session):
    row = repo.get_expense_type(db_session, "WEIGH")
    row.spec = {**WEIGH_SPEC, "exec_approval": {"min_amount": 1}}
    db_session.commit()
    return row


def _open(db_session, claim_payload, weigh_items):
    body = ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items})
    return R.create_claim(body, db_session)


@pytest.fixture
def opened(db_session, fund, exec_type, claim_payload, weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
    _toa(monkeypatch)
    _line(monkeypatch)
    return _open(db_session, claim_payload, weigh_items)


def test_high_amount_starts_at_division_manager_not_head(opened):
    assert opened["status"] == "PENDING_DIV_MGR"


def test_two_steps_then_cash_owner(db_session, opened, mails):
    form_id = opened["form_id"]
    out = R.head_approve_claim(form_id, HeadApproveIn(employee_id="600090"), db_session)
    assert out["status"] == "PENDING_PATH_EXEC" and out["div_mgr_approved_by"] == "600090"
    out = R.head_approve_claim(form_id, HeadApproveIn(employee_id="700070"), db_session)
    assert out["status"] == "PENDING_APPROVAL"
    assert out["path_exec_approved_by"] == "700070" and out["head_approved_by"] == "700070"
    assert out["head_skipped"] is False
    assert mails and mails[-1][0] == ["12345@x"]  # เจ้าของเงินสดยังได้อีเมลเดิม


def test_director_may_stand_in_for_deputy(db_session, opened):
    R.head_approve_claim(opened["form_id"], HeadApproveIn(employee_id="600090"), db_session)
    out = R.head_approve_claim(opened["form_id"], HeadApproveIn(employee_id="800080"), db_session)
    assert out["status"] == "PENDING_APPROVAL"


@pytest.mark.parametrize("who", ["600050", "55555", "12345", "700070"])
def test_toa_head_requester_owner_and_exec_cannot_do_manager_step(db_session, opened, who):
    with pytest.raises(HTTPException) as exc:
        R.head_approve_claim(opened["form_id"], HeadApproveIn(employee_id=who), db_session)
    assert exc.value.status_code == 403


def test_exec_return_goes_back_to_requester(db_session, opened):
    out = R.return_claim(opened["form_id"], ReturnIn(employee_id="600090", reason="แนบใบเสร็จไม่ชัด"), db_session)
    assert out["status"] == "RETURNED"


def test_no_division_manager_skips_to_path_exec(db_session, fund, exec_type, claim_payload, weigh_items, seq_stub,
                                                frozen_bkk, monkeypatch, mails):
    _toa(monkeypatch)
    _line(monkeypatch, with_mgr=False)
    assert _open(db_session, claim_payload, weigh_items)["status"] == "PENDING_PATH_EXEC"


def test_division_manager_gets_email_when_opened(db_session, fund, exec_type, claim_payload, weigh_items, seq_stub,
                                                 frozen_bkk, monkeypatch, mails):
    _toa(monkeypatch)
    _line(monkeypatch)
    _open(db_session, claim_payload, weigh_items)
    assert mails == [(["600090@x"], mails[0][1])] and "ผู้จัดการฝ่าย" in mails[0][1]


def test_path_exec_email_goes_to_deputy_after_manager(db_session, opened, mails):
    R.head_approve_claim(opened["form_id"], HeadApproveIn(employee_id="600090"), db_session)
    assert mails[-1][0] == ["700070@x"] and "ผู้บริหารสายงาน" in mails[-1][1]


def test_queue_and_detail_show_claim_to_the_manager(db_session, opened):
    queue = R.list_claims(head_approver="600090", limit=50, offset=0, db=db_session)
    assert [c["form_id"] for c in queue["items"]] == [opened["form_id"]]
    assert R.get_claim(opened["form_id"], employee_id="600090", db=db_session)["can_head_approve"] is True
    assert R.get_claim(opened["form_id"], employee_id="600050", db=db_session)["can_head_approve"] is False


def test_below_threshold_keeps_the_old_way(db_session, fund, exec_type, claim_payload, weigh_items, seq_stub,
                                           frozen_bkk, monkeypatch, mails):
    exec_type.spec = {**WEIGH_SPEC, "exec_approval": {"min_amount": 999999}}
    db_session.commit()
    _toa(monkeypatch)
    _line(monkeypatch)
    assert _open(db_session, claim_payload, weigh_items)["status"] == "PENDING_HEAD"
