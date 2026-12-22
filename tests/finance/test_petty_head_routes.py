"""ขั้นหัวหน้าอนุมัติก่อนโอน (flow v3 ผู้ใช้สั่ง 30/10/2026) — ระดับ route เรียกฟังก์ชันตรง

ผู้ขอเบิก 55555 (ระดับ 1 แผนก 30) · หัวหน้า 600050 (ระดับ 3 แผนกเดียวกัน) · เจ้าของเงินสด 12345
"""
import pytest
from fastapi import HTTPException

from models.finance_petty_model import FinPettyLog
from routes.finance import petty_routes as R
from schemas.finance_petty_schema import ApproveIn, CancelIn, ClaimIn, HeadApproveIn, ReturnIn
from services.finance import petty_logic as L
from services.finance import petty_mail
from services.finance import petty_repo as repo

from tests.finance.test_petty_routes import FULL, WEIGH_SPEC  # noqa: F401  (ใช้สเปกค่าชั่งชุดเดียวกัน)


def _person(eid, uid, level, dept=30, division=7, site=3, active=True):
    return {"employee_id": eid, "id": uid, "level": level, "department_id": dept,
            "division_id": division, "site_id": site, "active": active}


def _toa(monkeypatch):
    """ชั้น TOA ชุด prod: ไม่เกิน 2,000 → ระดับ 2 · ไม่เกิน 5,000 → ระดับ 3"""
    from tests.finance.test_petty_head_logic import TOA
    monkeypatch.setattr(repo, "toa_tiers", lambda db: TOA)


def _line(monkeypatch, holder_dept=99):
    """holder_dept=30 = เจ้าของเงินสดอยู่แผนกเดียวกับผู้ขอเบิก และระดับสูงพอเป็นหัวหน้าได้"""
    people = {p["employee_id"]: p for p in (
        _person("55555", 10, 1), _person("600050", 11, 3), _person("600090", 12, 5),
        _person("12345", 13, 4, dept=holder_dept, division=7 if holder_dept == 30 else 99),
        _person("700000", 14, 2),
    )}
    monkeypatch.setattr(repo, "line_context", lambda db, fresh=True: (people, {}))
    return people


@pytest.fixture
def weigh_type(db_session):
    row = repo.get_expense_type(db_session, "WEIGH")
    row.spec = WEIGH_SPEC
    db_session.commit()
    return row


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(petty_mail.mail, "send_finance_email", lambda to, subject, html: sent.append((to, subject)))
    monkeypatch.setattr(repo, "employee_email", lambda db, eid: f"{eid}@x" if eid else None)
    return sent


@pytest.fixture
def claim(db_session, fund, weigh_type, claim_payload, weigh_items, seq_stub, frozen_bkk):
    return repo.create_claim(db_session, claim_payload(), weigh_items, actor="55555")


def _actions(db_session, claim):
    return [r.action for r in db_session.query(FinPettyLog).filter(FinPettyLog.claim_id == claim.id)
            .order_by(FinPettyLog.id).all()]


def _owner_approve(db_session, claim, eid="12345"):
    return R.approve_claim(claim.form_id, ApproveIn(employee_id=eid, attachments=FULL,
                                                    dup_override_reason="ชั่ง 2 เที่ยว"), db_session)


class TestNewClaimWaitsForTheHead:
    def test_a_new_claim_goes_to_the_head_first(self, claim):
        assert claim.status == "PENDING_HEAD"

    def test_heads_get_an_email_when_the_claim_is_opened(self, db_session, fund, weigh_type, claim_payload,
                                                         weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        body = ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items})
        out = R.create_claim(body, db_session)
        assert out["status"] == "PENDING_HEAD"
        assert mails and mails[0][0] == ["600050@x"] and "รอหัวหน้าอนุมัติ" in mails[0][1]


class TestHeadApprove:
    def test_the_head_moves_it_to_the_cash_owner(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        out = R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        assert out["status"] == "PENDING_APPROVAL"
        assert out["head_approved_by"] == "600050" and out["head_approved_at"]
        assert _actions(db_session, claim)[-1] == "HEAD_APPROVE"
        assert mails and mails[-1][0] == ["12345@x"]

    def test_a_higher_manager_in_the_line_may_approve_too(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        out = R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600090"), db_session)
        assert out["status"] == "PENDING_APPROVAL"

    @pytest.mark.parametrize("who", ["55555", "700000", "12345"])
    def test_requester_juniors_and_other_departments_cannot(self, db_session, claim, monkeypatch, mails, who):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id=who), db_session)
        assert exc.value.status_code == 403
        assert repo.get_claim(db_session, claim.form_id).status == "PENDING_HEAD"

    def test_cannot_approve_twice(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        with pytest.raises(HTTPException) as exc:
            R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        assert exc.value.status_code == 409


class TestDuplicateClaimAtTheHead:
    """เปิดใบค่าชั่งซ้ำ 2 รอบ หัวหน้าอนุมัติทั้งคู่ แล้วบัญชีแนบสลิปไม่ได้ (feedback 14/12/2026)"""

    def _two(self, db_session, claim_payload, weigh_items):
        first = repo.create_claim(db_session, claim_payload(), weigh_items[:1], actor="55555")
        again = repo.create_claim(db_session, claim_payload(), weigh_items[:1], actor="55555")
        return first, again

    def test_the_second_claim_cannot_pass_the_head_once_the_first_did(
            self, db_session, fund, weigh_type, claim_payload, weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        first, again = self._two(db_session, claim_payload, weigh_items)
        R.head_approve_claim(first.form_id, HeadApproveIn(employee_id="600050"), db_session)
        with pytest.raises(HTTPException) as exc:
            R.head_approve_claim(again.form_id, HeadApproveIn(employee_id="600050"), db_session)
        assert exc.value.status_code == 409
        assert exc.value.detail["duplicates"][0]["form_id"] == first.form_id
        assert repo.get_claim(db_session, again.form_id).status == "PENDING_HEAD"

    def test_a_copy_still_waiting_for_the_head_does_not_block_the_first(
            self, db_session, fund, weigh_type, claim_payload, weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        first, _again = self._two(db_session, claim_payload, weigh_items)
        R.head_approve_claim(first.form_id, HeadApproveIn(employee_id="600050"), db_session)
        out = R.approve_claim(first.form_id, ApproveIn(employee_id="12345", attachments=FULL), db_session)
        assert out["status"] == "APPROVED"

    def test_after_the_copy_is_returned_and_cancelled_nothing_blocks(
            self, db_session, fund, weigh_type, claim_payload, weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        first, again = self._two(db_session, claim_payload, weigh_items)
        R.head_approve_claim(first.form_id, HeadApproveIn(employee_id="600050"), db_session)
        R.return_claim(again.form_id, ReturnIn(employee_id="600050", reason="ซ้ำกับใบแรก"), db_session)
        out = R.approve_claim(first.form_id, ApproveIn(employee_id="12345", attachments=FULL), db_session)
        assert out["status"] == "APPROVED"


class TestCashOwnerWaitsForTheHead:
    def test_owner_cannot_pay_before_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            _owner_approve(db_session, claim)
        assert exc.value.status_code == 409 and "หัวหน้า" in str(exc.value.detail)
        assert repo.get_claim(db_session, claim.form_id).status == "PENDING_HEAD"

    def test_owner_pays_after_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        out = _owner_approve(db_session, claim)
        assert out["status"] == "APPROVED" and out["head_approved_by"] == "600050"

    def test_owner_covered_by_toa_pays_at_once_without_a_head(self, db_session, fund, weigh_type, claim_payload,
                                                              weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        """TOA ให้เจ้าของเงินสด (ระดับ 4 แผนกเดียวกัน) อนุมัติ 1,640 ได้เอง → ใบไปรอเขาเลย ไม่มีขั้นหัวหน้า (7/11/2026)"""
        _line(monkeypatch, holder_dept=30)
        _toa(monkeypatch)
        out = R.create_claim(ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items}), db_session)
        assert out["status"] == "PENDING_APPROVAL" and out["head_skipped"] is True and out["head_approved_by"] is None
        assert mails and mails[0][0] == ["12345@x"]  # อีเมลไปหาเจ้าของเงินสดเลย ไม่ใช่หัวหน้า
        paid = _owner_approve(db_session, repo.get_claim(db_session, out["form_id"]))
        assert paid["status"] == "APPROVED" and paid["head_approved_by"] == "12345" and paid["head_skipped"] is True

    def test_owner_without_toa_cover_still_waits_for_the_head(self, db_session, fund, weigh_type, claim_payload,
                                                              weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        """เจ้าของเงินสดคนละสายงาน → ยังรอหัวหน้าระดับตาม TOA (1,640 → ระดับ 2 ขึ้นไป สูงกว่าผู้ขอ)"""
        _line(monkeypatch)
        _toa(monkeypatch)
        out = R.create_claim(ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items}), db_session)
        assert out["status"] == "PENDING_HEAD" and out["head_skipped"] is False
        assert mails and mails[0][0] == ["700000@x"]  # ชั้นต่ำสุดที่กดได้ = ระดับ 2 ในแผนก
        with pytest.raises(HTTPException) as exc:
            _owner_approve(db_session, repo.get_claim(db_session, out["form_id"]))
        assert exc.value.status_code == 409

    def test_old_pending_head_claim_can_be_paid_by_a_covered_owner(self, db_session, claim, monkeypatch, mails):
        """ใบที่เปิดไว้ก่อนกติกานี้ (ค้างรอหัวหน้า) เจ้าของเงินสดที่ TOA ครอบกดอนุมัติจ่ายได้เลย"""
        _line(monkeypatch, holder_dept=30)
        _toa(monkeypatch)
        out = _owner_approve(db_session, claim)
        assert out["status"] == "APPROVED" and out["head_approved_by"] == "12345"
        assert "HEAD_SKIP_TOA" in _actions(db_session, claim)

    def test_resubmit_after_a_return_goes_straight_to_a_covered_owner(self, db_session, claim, claim_payload,
                                                                      weigh_items, monkeypatch, mails):
        _line(monkeypatch, holder_dept=30)
        _toa(monkeypatch)
        R.return_claim(claim.form_id, ReturnIn(employee_id="12345", reason="แก้ยอด"), db_session)
        out = R.update_claim(claim.form_id, ClaimIn(**{**claim_payload(), "items": weigh_items}), db_session)
        assert out["status"] == "PENDING_APPROVAL" and out["head_skipped"] is True

    def test_transfer_date_may_be_in_the_past_but_not_in_the_future(self, db_session, claim, monkeypatch, mails):
        from datetime import date
        _line(monkeypatch, holder_dept=30)
        _toa(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.approve_claim(claim.form_id, ApproveIn(employee_id="12345", attachments=FULL, dup_override_reason="x",
                                                    transfer_date=date(2099, 1, 1)), db_session)
        assert exc.value.status_code == 422 and "วันข้างหน้า" in str(exc.value.detail)
        out = R.approve_claim(claim.form_id, ApproveIn(employee_id="12345", attachments=FULL, dup_override_reason="x",
                                                       transfer_date=date(2026, 9, 20)), db_session)
        assert out["status"] == "APPROVED" and out["transfer_date"] == "2026-09-20"

    def test_claim_over_two_thousand_is_refused(self, db_session, fund, weigh_type, claim_payload, weigh_items,
                                                seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        big = [dict(weigh_items[0], rate="2500")]
        with pytest.raises(HTTPException) as exc:
            R.create_claim(ClaimIn(**{**claim_payload(), "items": big}), db_session)
        assert exc.value.status_code == 422 and "2,000" in str(exc.value.detail)

    def test_weigh_claim_with_both_driver_roles_is_refused(self, db_session, fund, weigh_type, claim_payload,
                                                           weigh_items, seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        rows = [dict(weigh_items[0], driver_role="พจส."), dict(weigh_items[1], driver_role="พจร.")]
        with pytest.raises(HTTPException) as exc:
            R.create_claim(ClaimIn(**{**claim_payload(), "items": rows}), db_session)
        assert exc.value.status_code == 422 and "พจส." in str(exc.value.detail)


class TestHeadReturn:
    def test_the_head_sends_it_back_with_a_reason(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        out = R.return_claim(claim.form_id, ReturnIn(employee_id="600050", reason="ยอดไม่ตรงบิล"), db_session)
        assert out["status"] == "RETURNED" and out["return_reason"] == "ยอดไม่ตรงบิล"
        assert _actions(db_session, claim)[-1] == "HEAD_RETURN"
        assert mails[-1][0] == ["55555@x"]

    def test_the_cash_owner_cannot_return_while_it_waits_for_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.return_claim(claim.form_id, ReturnIn(employee_id="12345", reason="x"), db_session)
        assert exc.value.status_code == 403

    def test_resubmitting_goes_back_to_the_head_and_clears_the_old_approval(
            self, db_session, claim, claim_payload, weigh_items, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        R.return_claim(claim.form_id, ReturnIn(employee_id="12345", reason="แนบสลิปผิด"), db_session)
        body = ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items})
        out = R.update_claim(claim.form_id, body, db_session)
        assert out["status"] == "PENDING_HEAD" and out["head_approved_by"] is None
        assert any(to == ["600050@x"] for to, _ in mails[-1:])

    def test_editing_after_the_head_approved_needs_the_head_again(
            self, db_session, claim, claim_payload, weigh_items, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        body = ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items[:3]})
        out = R.update_claim(claim.form_id, body, db_session)
        assert out["status"] == "PENDING_HEAD" and out["head_approved_by"] is None


class TestCreatorCancels:
    """ผู้เปิดใบยกเลิกเองได้เฉพาะใบที่ถูกตีกลับมาอยู่กับเขา (ผู้ใช้สั่ง 4/12/2026)"""

    def test_a_returned_claim_can_be_cancelled_by_its_creator(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.return_claim(claim.form_id, ReturnIn(employee_id="600050", reason="ไม่ต้องเบิกแล้ว"), db_session)
        out = R.cancel_claim(claim.form_id, CancelIn(employee_id="55555", reason="เปิดซ้ำ"), db_session)
        assert out["status"] == "CANCELLED" and _actions(db_session, claim)[-1] == "CANCEL"

    def test_a_claim_at_the_head_cannot_be_cancelled(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.cancel_claim(claim.form_id, CancelIn(employee_id="55555", reason="x"), db_session)
        assert exc.value.status_code == 409 and "ตีกลับ" in exc.value.detail

    def test_only_the_creator_or_their_dept_can_cancel(self, db_session, claim, monkeypatch, mails):
        # 22/12/2026 คนแผนกเดียวกันยกเลิกแทนได้ (กติกาเดียวกับสิทธิ์แก้) · เจ้าของเงินสดแผนกอื่นไม่ได้
        _line(monkeypatch)
        R.return_claim(claim.form_id, ReturnIn(employee_id="600050", reason="x"), db_session)
        with pytest.raises(HTTPException) as exc:
            R.cancel_claim(claim.form_id, CancelIn(employee_id="12345", reason="x"), db_session)
        assert exc.value.status_code == 403

    def test_a_cancelled_claim_cannot_be_resubmitted(self, db_session, claim, claim_payload, weigh_items,
                                                    monkeypatch, mails):
        _line(monkeypatch)
        R.return_claim(claim.form_id, ReturnIn(employee_id="600050", reason="x"), db_session)
        R.cancel_claim(claim.form_id, CancelIn(employee_id="55555", reason="x"), db_session)
        body = ClaimIn(**{**claim_payload(), "expense_date": "2026-09-25", "items": weigh_items})
        with pytest.raises(HTTPException) as exc:
            R.update_claim(claim.form_id, body, db_session)
        assert exc.value.status_code == 409


class TestHeadQueue:
    def test_queue_lists_only_claims_this_head_may_approve(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        mine = R.list_claims(head_approver="600050", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in mine["items"]] == [claim.form_id]
        assert mine["items"][0]["is_primary"] is True and mine["total"] == 1
        upper = R.list_claims(head_approver="600090", limit=50, offset=0, db=db_session)
        assert upper["items"][0]["is_primary"] is False  # กดแทนได้ แต่ไม่ได้อีเมล
        assert R.list_claims(head_approver="700000", limit=50, offset=0, db=db_session)["items"] == []

    def test_history_lists_what_the_head_already_approved(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        done = R.list_claims(head_approved_by="600050", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in done["items"]] == [claim.form_id]
        assert done["items"][0]["head_approved_by_name"] is None or isinstance(done["items"][0]["head_approved_by_name"], str)


class TestViewerFlags:
    def test_detail_tells_the_head_they_can_approve(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        assert R.get_claim(claim.form_id, employee_id="600050", db=db_session)["can_head_approve"] is True
        assert R.get_claim(claim.form_id, employee_id="700000", db=db_session)["can_head_approve"] is False
        assert "can_head_approve" not in R.get_claim(claim.form_id, db=db_session)

    def test_detail_flag_is_false_once_the_head_step_is_done(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        assert R.get_claim(claim.form_id, employee_id="600050", db=db_session)["can_head_approve"] is False

    def test_owner_list_never_offers_the_head_step(self, db_session, claim, monkeypatch, mails):
        for dept in (30, 99):
            _line(monkeypatch, holder_dept=dept)
            rows = R.list_claims(holder="12345", limit=50, offset=0, db=db_session)["items"]
            assert rows[0]["status"] == "PENDING_HEAD" and not rows[0].get("can_head_approve")


class TestPayeeMonthTotal:
    """ข้อ 13 (7/11/2026): เจ้าเดียวกันจ่ายเกิน 1,000/เดือน ต้องขึ้นเตือนให้หัก ณ ที่จ่าย"""

    def test_sums_claims_of_the_same_payee_in_the_month(self, db_session, fund, weigh_type, claim_payload, weigh_items,
                                                        seq_stub, frozen_bkk):
        a = repo.create_claim(db_session, claim_payload(payee_name="ร้านชั่งดี "), weigh_items, actor="55555")  # 1,640
        repo.create_claim(db_session, claim_payload(payee_name="ร้านชั่งดี"), weigh_items[:1], actor="55555")  # 100
        out = R.payee_month("ร้านชั่งดี", "2026-09", db=db_session)
        assert out["count"] == 2 and out["total"] == 1740.0 and out["threshold"] == 1000.0
        assert R.payee_month("ร้านชั่งดี", "2026-09", exclude_claim_id=a.id, db=db_session)["total"] == 100.0
        assert R.payee_month("ร้านชั่งดี", "2026-10", db=db_session)["total"] == 0.0
        assert R.payee_month("", "2026-09", db=db_session)["count"] == 0

    def test_wht_amount_is_stored_and_net_is_returned(self, db_session, fund, weigh_type, claim_payload, weigh_items,
                                                     seq_stub, frozen_bkk, monkeypatch, mails):
        _line(monkeypatch)
        out = R.create_claim(ClaimIn(**{**claim_payload(), "items": weigh_items, "wht_amount": "49.20", "wht_applicable": True}), db_session)
        assert out["wht_amount"] == 49.2 and out["net_amount"] == 1590.8 and out["wht_applicable"] is True


class TestTeamView:
    """หัวหน้าดูใบของลูกทีมได้ทุกสถานะ ดูอย่างเดียว (ผู้ใช้สั่ง 26/11/2026)"""

    def test_head_sees_the_team_claim_at_every_status(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        team = R.list_claims(team_head="600050", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in team["items"]] == [claim.form_id] and team["total"] == 1
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        _owner_approve(db_session, claim)
        again = R.list_claims(team_head="600050", limit=50, offset=0, db=db_session)
        assert [c["status"] for c in again["items"]] == ["APPROVED"]

    def test_a_higher_head_in_the_line_sees_it_too(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        assert R.list_claims(team_head="600090", limit=50, offset=0, db=db_session)["total"] == 1

    def test_people_outside_the_line_see_nothing(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        for eid in ("700000", "12345", "55555"):  # ระดับไม่ถึง · คนละแผนก · เจ้าตัว
            assert R.list_claims(team_head=eid, limit=50, offset=0, db=db_session)["items"] == []

    def test_status_filter_still_applies(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        assert R.list_claims(team_head="600050", status="CLOSED", limit=50, offset=0, db=db_session)["items"] == []

    def test_detail_flag_lets_the_bff_open_the_claim_for_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        assert R.get_claim(claim.form_id, employee_id="600090", db=db_session)["can_team_view"] is True
        assert R.get_claim(claim.form_id, employee_id="700000", db=db_session)["can_team_view"] is False
        assert "can_team_view" not in R.get_claim(claim.form_id, db=db_session)


class TestDepartmentView:
    """คนแผนกเดียวกันดูใบของกันและกันได้ ดูอย่างเดียว (ผู้ใช้สั่ง 2/12/2026)"""

    def test_a_peer_in_the_same_department_sees_the_claim(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        out = R.list_claims(dept_of="700000", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in out["items"]] == [claim.form_id] and out["total"] == 1

    def test_other_departments_see_nothing(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        for eid in ("12345", "999999"):  # คนละแผนก · ไม่มีในระบบ
            assert R.list_claims(dept_of=eid, limit=50, offset=0, db=db_session)["items"] == []

    def test_the_owner_sees_their_own_claim_in_the_department_tab_too(self, db_session, claim, monkeypatch):
        # ผู้ใช้สั่ง 4/12/2026: แท็บทั้งแผนกต้องเห็นรายการฉันด้วย
        _line(monkeypatch)
        out = R.list_claims(dept_of="55555", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in out["items"]] == [claim.form_id]

    def test_status_filter_still_applies(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        assert R.list_claims(dept_of="700000", status="CLOSED", limit=50, offset=0, db=db_session)["items"] == []

    def test_detail_flag_lets_the_bff_open_the_claim_for_a_peer(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        assert R.get_claim(claim.form_id, employee_id="700000", db=db_session)["can_dept_view"] is True
        assert R.get_claim(claim.form_id, employee_id="12345", db=db_session)["can_dept_view"] is False


class TestApproversForTheLineLink:
    """ผู้เปิดใบส่งลิงก์ขออนุมัติทาง LINE — บอกว่าใบรอใคร (ผู้ใช้สั่ง 2/12/2026)"""

    @pytest.fixture
    def names(self, monkeypatch):
        from services.finance import advance_repo
        monkeypatch.setattr(advance_repo, "people_by_employee_id", lambda db, ids: {
            eid: {"employee_id": eid, "name": f"คน {eid}", "position": "ผจก.", "department": "แผนก"} for eid in ids})

    def test_waiting_head_lists_the_heads_who_get_the_email(self, db_session, claim, monkeypatch, names):
        _line(monkeypatch)
        out = R.claim_approvers(claim.form_id, db_session)
        assert out["step"] == "head"
        assert [a["employee_id"] for a in out["approvers"]] == ["600050"]
        assert out["approvers"][0]["name"] == "คน 600050"

    def test_waiting_holder_lists_the_cash_owner(self, db_session, claim, monkeypatch, mails, names):
        _line(monkeypatch)
        R.head_approve_claim(claim.form_id, HeadApproveIn(employee_id="600050"), db_session)
        out = R.claim_approvers(claim.form_id, db_session)
        assert out["step"] == "holder" and [a["employee_id"] for a in out["approvers"]] == ["12345"]

    def test_unknown_claim_is_404(self, db_session):
        with pytest.raises(HTTPException) as exc:
            R.claim_approvers("PC-NOPE", db_session)
        assert exc.value.status_code == 404


class TestOrgAdmins:
    """ผู้ดูแลทั้งองค์กร (L.ORG_ADMIN_IDS ผู้ใช้สั่ง 9/12/2026) เห็นทุกใบ + ยกเลิกใบที่ยังไม่จ่ายเงินได้"""

    def test_org_admin_sees_every_claim(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        out = R.list_claims(org_of="680103", limit=50, offset=0, db=db_session)
        assert [c["form_id"] for c in out["items"]] == [claim.form_id]

    def test_others_are_refused(self, db_session, claim, monkeypatch):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.list_claims(org_of="55555", limit=50, offset=0, db=db_session)
        assert exc.value.status_code == 403

    def test_org_admin_cancels_a_claim_waiting_for_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        assert R.get_claim(claim.form_id, employee_id="680043", db=db_session)["can_org_cancel"] is True
        out = R.cancel_claim(claim.form_id, CancelIn(employee_id="680043", reason="เปิดผิด"), db_session)
        assert out["status"] == "CANCELLED" and _actions(db_session, claim)[-1] == "CANCEL"

    def test_org_admin_cannot_cancel_a_paid_claim(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        claim.status = "APPROVED"
        db_session.commit()
        assert R.get_claim(claim.form_id, employee_id="680043", db=db_session)["can_org_cancel"] is False
        with pytest.raises(HTTPException) as exc:
            R.cancel_claim(claim.form_id, CancelIn(employee_id="680043", reason="x"), db_session)
        assert exc.value.status_code == 409

    def test_creator_still_cannot_cancel_while_at_the_head(self, db_session, claim, monkeypatch, mails):
        _line(monkeypatch)
        with pytest.raises(HTTPException) as exc:
            R.cancel_claim(claim.form_id, CancelIn(employee_id="55555", reason="x"), db_session)
        assert exc.value.status_code == 409
