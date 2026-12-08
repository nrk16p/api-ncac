"""ค่าทางด่วน / ค่าเดินทางคนขับ กรอกได้หลายแถว (Bew 8/12/2026)
ช่องต่อแถวที่ไม่มีคอลัมน์ (ขึ้นด่าน ลงด่าน เหตุที่ใช้ บริการ เที่ยว) เก็บใน fin_petty_claim_items.extra
ใบเก่าที่เปิดก่อนเปลี่ยน spec เก็บช่องเหล่านี้ไว้ที่หัวใบ (detail) ต้องยังผ่านด่านช่องบังคับได้"""
from datetime import date

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from routes.finance import petty_routes as R
from services.finance import petty_repo as repo
from services.finance import petty_validate as V
from schemas.finance_petty_schema import ApproveIn, ClaimItemIn

pytestmark = pytest.mark.usefixtures("head_approved_claims")

TOLL_SPEC = {
    "item_based": True,
    "item_fields": [
        {"key": "event_date", "label": "วันที่ใช้ทาง", "required": True},
        {"key": "truck", "label": "รถ", "type": "truck", "required": True},
        {"key": "route_from", "label": "ขึ้นด่าน", "required": True},
        {"key": "route_to", "label": "ลงด่าน", "required": True},
        {"key": "reason", "label": "เหตุที่ใช้", "required": True},
        {"key": "ref_no", "label": "เลขที่ใบเสร็จ", "required": False},
        {"key": "rate", "label": "จำนวนเงิน", "required": True},
    ],
    "attachments": [{"key": "transfer", "label": "หลักฐานโอนเงิน", "required": True}],
}
ROUTE = {"route_from": "ดินแดง", "route_to": "บางนา", "reason": "ส่งงานด่วน"}


def _toll_row(day, ref, rate, extra=None, code="161", plate="71-4285"):
    return {"event_date": date(2026, 9, day), "truck_code": code, "truck_plate": plate,
            "ref_no": ref, "qty": 1, "rate": rate, "extra": extra}


@pytest.fixture
def toll_type(db_session, fund):
    row = repo.get_expense_type(db_session, "WEIGH")
    row.spec = TOLL_SPEC
    db_session.commit()
    return row


class TestItemExtraSchema:
    def test_blank_values_are_dropped_and_spaces_collapsed(self):
        item = ClaimItemIn(event_date="2026-09-17", rate=50,
                           extra={"route_from": "  ดินแดง  ", "route_to": "บาง  นา", "reason": "", "leg": None})
        assert item.extra == {"route_from": "ดินแดง", "route_to": "บาง นา"}

    def test_empty_extra_is_none(self):
        assert ClaimItemIn(event_date="2026-09-17", rate=50, extra={"reason": " "}).extra is None
        assert ClaimItemIn(event_date="2026-09-17", rate=50).extra is None

    def test_long_value_is_rejected(self):
        with pytest.raises(ValidationError):
            ClaimItemIn(event_date="2026-09-17", rate=50, extra={"reason": "ก" * 256})

    def test_too_many_keys_is_rejected(self):
        with pytest.raises(ValidationError):
            ClaimItemIn(event_date="2026-09-17", rate=50, extra={f"k{i}": "x" for i in range(21)})


class TestRequiredFieldsInExtra:
    def test_fields_in_extra_count_as_filled(self):
        items = [_toll_row(17, "R1", 50, ROUTE)]
        assert V.missing_item_fields(items, TOLL_SPEC) == []

    def test_missing_route_names_the_row(self):
        items = [_toll_row(17, "R1", 50, ROUTE), _toll_row(18, "R2", 60, {"route_from": "ดินแดง"})]
        missing = V.missing_item_fields(items, TOLL_SPEC)
        assert {(m["key"], m["line_no"]) for m in missing} == {("route_to", 2), ("reason", 2)}

    def test_column_value_wins_over_extra(self):
        assert V._item_value({"ref_no": "A", "extra": {"ref_no": "B"}}, "ref_no") == "A"

    def test_legacy_extra_comes_from_the_header(self):
        detail = {"route_from": "ดินแดง", "route_to": "บางนา", "reason": "ส่งงาน", "payee_name": "x", "leg": "", "dept": "HR"}
        assert V.legacy_item_extra(detail) == {"route_from": "ดินแดง", "route_to": "บางนา", "reason": "ส่งงาน", "dept": "HR"}
        assert V.legacy_item_extra({}) is None
        assert V.legacy_item_extra(None) is None


class TestClaimsWithExtra:
    def test_extra_is_saved_and_returned_per_row(self, db_session, toll_type, claim_payload, seq_stub, frozen_bkk):
        items = [_toll_row(17, "R1", 50, ROUTE), _toll_row(18, "R2", 70, dict(ROUTE, route_to="บางพลี"))]
        claim = repo.create_claim(db_session, claim_payload(), items, actor="55555")
        rows = [R._item_dict(i) for i in repo.claim_items(db_session, claim.id)]
        assert [r["extra"]["route_to"] for r in rows] == ["บางนา", "บางพลี"]
        assert float(claim.amount) == 120

    def test_a_new_multi_row_claim_passes_the_gate(self, db_session, toll_type, claim_payload, seq_stub, frozen_bkk):
        # คนละคัน ไม่ให้ด่านอ่อน "รถคันนี้ใน 7 วัน" ถามเหตุผล
        items = [_toll_row(17, "R1", 50, ROUTE), _toll_row(18, "R2", 70, ROUTE, code="144", plate="71-4286")]
        claim = repo.create_claim(db_session, claim_payload(), items, actor="55555")
        out = R.approve_claim(claim.form_id, ApproveIn(employee_id="12345", attachments={"transfer": 1}), db_session)
        assert out["status"] != "PENDING_APPROVAL"

    def test_a_row_without_its_route_is_stopped_at_the_gate(self, db_session, toll_type, claim_payload,
                                                              seq_stub, frozen_bkk):
        items = [_toll_row(17, "R1", 50, ROUTE), _toll_row(18, "R2", 70)]
        claim = repo.create_claim(db_session, claim_payload(), items, actor="55555")
        with pytest.raises(HTTPException) as exc:
            R.approve_claim(claim.form_id, ApproveIn(employee_id="12345", attachments={"transfer": 1}), db_session)
        rows = {m["line_no"] for m in exc.value.detail["missing"] if m.get("kind") == "item_field"}
        assert rows == {2}

    def test_an_old_header_claim_still_passes_the_new_spec(self, db_session, toll_type, claim_payload,
                                                           seq_stub, frozen_bkk):
        """ใบที่เปิดก่อนเปลี่ยน spec: เส้นทางอยู่ใน detail แถวไม่มี extra — อนุมัติต่อได้ ไม่ต้องให้ผู้เบิกเปิดใหม่"""
        claim = repo.create_claim(db_session, claim_payload(detail=dict(ROUTE)), [_toll_row(17, "R1", 50)],
                                  actor="55555")
        out = R.approve_claim(claim.form_id, ApproveIn(employee_id="12345", attachments={"transfer": 1}), db_session)
        assert out["status"] != "PENDING_APPROVAL"


class TestSoftWithinClaim:
    def _spec(self, within):
        soft = {"keys": ["event_date", "truck"], "days": 7}
        if within is not None:
            soft["within_claim"] = within
        return {"duplicate_check": {"soft": soft}}

    def test_toll_rows_on_one_truck_do_not_warn_each_other(self):
        items = [_toll_row(17, "R1", 50), _toll_row(17, "R2", 60)]
        assert V.split_duplicates(items, [], self._spec(False))["soft"] == []

    def test_other_types_still_compare_rows_in_the_claim(self):
        items = [_toll_row(17, "R1", 50), _toll_row(17, "R2", 60)]
        assert [s["line_no"] for s in V.split_duplicates(items, [], self._spec(None))["soft"]] == [2]
