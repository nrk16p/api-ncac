"""ศูนย์และแผนกของผู้เบิก (ผู้ใช้สั่ง 29/10/2026)

หน้าเปิดใบเลือกจาก dropdown 43 รหัส (1400 … 3B07) · ใบสำคัญจ่ายพิมพ์รหัสนี้ในช่อง "รหัสค่าใช้จ่ายของผู้เบิก (บัญชี)"
BE เก็บรหัสในคอลัมน์ cost_center และรับเฉพาะรหัสในรายการ · ใบเก่า/ช่องทางอื่นที่ไม่ส่งมา = ว่าง
"""
from datetime import date

import pytest
from pydantic import ValidationError

from models.finance_petty_model import FinPettyExpenseType
from routes.finance import petty_routes as R
from schemas.finance_petty_schema import ClaimIn
from services.finance import petty_cost_centers as CC
from services.finance import petty_repo as repo

SPEC = {
    "item_based": True,
    "item_fields": [
        {"key": "event_date", "label": "วันที่", "type": "date", "required": True},
        {"key": "qty", "label": "จำนวน", "type": "number", "required": True},
        {"key": "rate", "label": "ราคา", "type": "money", "required": True},
    ],
}
ROW = {"event_date": date(2026, 10, 20), "truck_code": "161", "truck_plate": "71-4285", "ref_no": "B-1",
       "qty": 1, "rate": 150}


@pytest.fixture
def weigh(db_session, fund):
    db_session.add(FinPettyExpenseType(code="CCTEST", name_th="ประเภททดสอบ", spec=SPEC))
    db_session.commit()


def _payload(claim_payload, **over):
    return ClaimIn(**claim_payload(expense_type="CCTEST", items=[ROW], **over))


class TestTheList:
    def test_has_all_43_codes_from_the_user(self):
        assert len(CC.COST_CENTERS) == 43
        assert CC.COST_CENTERS["1400"] == "สกท - ขาย"
        assert CC.COST_CENTERS["2B02"] == "สสบ - ยานยนต์"
        assert CC.COST_CENTERS["3B07"] == "ศลบ. - Business Development"


class TestSchema:
    def test_known_code_passes(self, claim_payload):
        assert _payload(claim_payload, cost_center="3B02").cost_center == "3B02"

    def test_spaces_are_trimmed(self, claim_payload):
        assert _payload(claim_payload, cost_center=" 3B02 ").cost_center == "3B02"

    def test_unknown_code_is_rejected(self, claim_payload):
        with pytest.raises(ValidationError, match="ศูนย์และแผนก"):
            _payload(claim_payload, cost_center="9Z99")

    def test_missing_is_allowed_for_old_clients(self, claim_payload):
        assert _payload(claim_payload).cost_center is None

    def test_blank_counts_as_missing(self, claim_payload):
        assert _payload(claim_payload, cost_center="  ").cost_center is None


class TestStoredAndReturned:
    def test_create_keeps_the_code(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        out = R.create_claim(_payload(claim_payload, cost_center="3B02"), db=db_session)
        assert out["cost_center"] == "3B02"
        assert R.get_claim(out["form_id"], db=db_session)["cost_center"] == "3B02"

    def test_list_returns_it(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        out = R.create_claim(_payload(claim_payload, cost_center="3B02"), db=db_session)
        rows = {c["form_id"]: c for c in R.list_claims(limit=50, offset=0, db=db_session)["items"]}
        assert rows[out["form_id"]]["cost_center"] == "3B02"

    def test_a_department_of_another_branch_cannot_use_this_fund(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        """วงเงินล็อกตามแผนก+สาขา (ผู้ใช้สั่ง 7/11/2026): ศูนย์ 2A04 (สระบุรี) เบิกจากวงเงินลาดกระบัง B02 ไม่ได้"""
        from fastapi import HTTPException
        import pytest
        with pytest.raises(HTTPException) as exc:
            R.create_claim(_payload(claim_payload, cost_center="2A04"), db=db_session)
        assert exc.value.status_code == 422 and "วงเงิน" in str(exc.value.detail)

    def test_confirmed_override_may_use_another_fund(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        """ผู้เบิกกดยืนยันเลือกวงเงินอื่นเอง (Bew 2/12/2026) → ผ่านด่านล็อก และจดไว้ใน detail ให้บัญชีเห็น"""
        out = R.create_claim(_payload(claim_payload, cost_center="2A04", fund_override=True), db=db_session)
        assert out["cost_center"] == "2A04"
        assert R.get_claim(out["form_id"], db=db_session)["detail"]["fund_override"] is True

    def test_a_department_without_its_own_fund_falls_back_to_accounting(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        """แผนก 3B04 ไม่มีวงเงิน → ต้องใช้วงเงินบัญชี A04 สาขา 03 ไม่ใช่วง B02"""
        from fastapi import HTTPException
        from models.finance_petty_model import FinPettyFund
        import pytest
        acc = FinPettyFund(branch_code="03", division_code="A04", holder_employee_id="77777")
        db_session.add(acc); db_session.commit()
        with pytest.raises(HTTPException) as exc:
            R.create_claim(_payload(claim_payload, cost_center="3B04"), db=db_session)
        assert "03/A04" in str(exc.value.detail)
        out = R.create_claim(_payload(claim_payload, cost_center="3B04", fund_id=acc.id), db=db_session)
        assert out["fund_id"] == acc.id

    def test_superadmin_670108_may_pick_any_fund(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        """ผู้ใช้สั่ง 16/11/2026 "ยกเว้นฉันที่เป็น superadmin" — 670108 เปิดใบศูนย์ 2A04 บนวงเงิน B02 ได้ (คนอื่นโดนล็อก)"""
        out = R.create_claim(_payload(claim_payload, cost_center="2A04", created_by="670108"), db=db_session)
        assert out["cost_center"] == "2A04"

    def test_edit_can_change_it(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        out = R.create_claim(_payload(claim_payload, cost_center="3B02"), db=db_session)
        edited = R.update_claim(out["form_id"], _payload(claim_payload, cost_center="3B04"), db=db_session)
        assert edited["cost_center"] == "3B04"

    def test_edit_without_it_keeps_the_old_code(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        """FE เก่าที่ยังไม่รู้จักช่องนี้ ส่งแก้ใบมา ต้องไม่ล้างรหัสทิ้ง"""
        out = R.create_claim(_payload(claim_payload, cost_center="3B02"), db=db_session)
        edited = R.update_claim(out["form_id"], _payload(claim_payload), db=db_session)
        assert edited["cost_center"] == "3B02"

    def test_old_claims_come_back_empty(self, db_session, weigh, claim_payload, seq_stub, frozen_bkk):
        claim = repo.create_claim(db_session, claim_payload(expense_type="CCTEST"), [ROW], actor="55555")
        assert R.get_claim(claim.form_id, db=db_session)["cost_center"] is None
