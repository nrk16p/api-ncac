"""วงเงินผูกแผนกผู้เบิก (ผู้ใช้สั่ง 30/12/2026): ศลบ ยานยนต์ แยก 2 วงตาม org
ควบคุมสภาพยานยนต์ (25) → วงสุเมธ · แผนกอื่นของฝ่าย (บริการยานยนต์ 26 ฯลฯ) → วงที่ไม่ผูกแผนก (ปริยากร)"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.finance import petty_logic as L

CC, VS, ENG = 25, 26, 3


class F:
    def __init__(self, id, branch, division, dept=None, active=True):
        self.id, self.branch_code, self.division_code = id, branch, division
        self.claimer_department_id, self.is_active = dept, active


class TestLockedFundByDepartment:
    funds = [F(30, "03", "B02", dept=CC), F(31, "03", "B02"), F(12, "03", "A04"), F(5, "02", "B02")]

    def test_claimer_department_gets_its_own_fund(self):
        assert L.locked_fund(self.funds, "3B02", "TIRE", CC).id == 30

    def test_other_departments_of_the_division_get_the_general_fund(self):
        assert L.locked_fund(self.funds, "3B02", "TIRE", VS).id == 31
        assert L.locked_fund(self.funds, "3B02", "TIRE", ENG).id == 31
        assert L.locked_fund(self.funds, "3B02", "TIRE", None).id == 31

    def test_order_of_the_list_does_not_matter(self):
        assert L.locked_fund(list(reversed(self.funds)), "3B02", "TIRE", CC).id == 30
        assert L.locked_fund(list(reversed(self.funds)), "3B02", "TIRE", VS).id == 31

    def test_fund_tied_to_another_department_is_not_used(self):
        only_cc = [F(30, "03", "B02", dept=CC), F(12, "03", "A04")]
        assert L.locked_fund(only_cc, "3B02", "TOLL", VS).id == 12  # ไม่มีวงทั่วไป → วงบัญชีสาขาเดียวกัน
        assert L.locked_fund(only_cc, "3B02", "TIRE", VS) is None  # ค่ายาง = B02 เท่านั้น บัญชีมาแทนไม่ได้

    def test_closed_department_fund_falls_back(self):
        funds = [F(30, "03", "B02", dept=CC, active=False), F(31, "03", "B02")]
        assert L.locked_fund(funds, "3B02", "TIRE", CC).id == 31

    def test_other_branches_unchanged(self):
        assert L.locked_fund(self.funds, "2B02", "TIRE", CC).id == 5


def _user(db, employee_id, first, last, department_id=None):
    from models.user_model import User
    db.add(User(username=f"u{employee_id}", password_hash="x", email=f"{employee_id}@test.local",
                employee_id=employee_id, firstname=first, lastname=last, department_id=department_id))
    db.commit()


def _department(db, department_id, name):
    from models.user_model import Department
    db.add(Department(department_id=department_id, department_name_th=name, department_name_en=name, division_id=20))
    db.commit()


@pytest.fixture
def lkb_funds(db_session):
    from services.finance import petty_repo as repo
    _department(db_session, CC, "แผนกควบคุมสภาพยานยนต์")
    _user(db_session, "690410", "สุเมธ", "ชัยวิชา", CC)
    _user(db_session, "690692", "ปริยากร", "เสลาฤทธิ์", VS)
    cc = repo.create_fund(db_session, {"branch_code": "03", "division_code": "B02", "holder_employee_id": "690410",
                                       "fund_limit": 25000, "claimer_department_id": CC}, "670108")
    rest = repo.create_fund(db_session, {"branch_code": "03", "division_code": "B02", "holder_employee_id": "690692",
                                         "fund_limit": 25000}, "670108")
    return {"cc": cc, "rest": rest}


class TestFundRoutes:
    def test_fund_list_carries_claimer_department(self, db_session, lkb_funds):
        from routes.finance import petty_routes as R
        body = {f["id"]: f for f in R.list_funds(holder=None, active=True, db=db_session)}
        assert body[lkb_funds["cc"].id]["claimer_department_id"] == CC
        assert body[lkb_funds["cc"].id]["claimer_department_name"] == "แผนกควบคุมสภาพยานยนต์"
        assert body[lkb_funds["rest"].id]["claimer_department_id"] is None
        assert body[lkb_funds["rest"].id]["claimer_department_name"] is None

    def test_update_can_clear_the_department(self, db_session, lkb_funds):
        from routes.finance import petty_routes as R
        from schemas.finance_petty_schema import FundUpdate
        out = R.update_fund(lkb_funds["cc"].id, FundUpdate(claimer_department_id=None), db=db_session)
        assert out["claimer_department_id"] is None
        # ไม่ส่งช่องนี้ = ไม่แตะ
        out = R.update_fund(lkb_funds["rest"].id, FundUpdate(fund_limit=30000), db=db_session)
        assert out["claimer_department_id"] is None and out["fund_limit"] == 30000


class TestRequireLockedFund:
    @staticmethod
    def payload(created_by):
        return SimpleNamespace(cost_center="3B02", created_by=created_by, fund_override=False, expense_type="TIRE")

    def test_condition_control_claimer_must_use_the_cc_fund(self, db_session, lkb_funds):
        from routes.finance import petty_routes as R
        _user(db_session, "690532", "นนทกร", "พรหมสวัสดิ์", CC)
        R._require_locked_fund(db_session, self.payload("690532"), lkb_funds["cc"])
        with pytest.raises(HTTPException) as err:
            R._require_locked_fund(db_session, self.payload("690532"), lkb_funds["rest"])
        assert err.value.status_code == 422
        assert "ของ สุเมธ ชัยวิชา" in err.value.detail and "ไม่ใช่วงเงิน 03/B02 ของ ปริยากร เสลาฤทธิ์" in err.value.detail

    def test_vehicle_services_claimer_uses_the_general_fund(self, db_session, lkb_funds):
        from routes.finance import petty_routes as R
        _user(db_session, "650520", "จีราภรณ์", "พลอยประเสริฐ", VS)
        R._require_locked_fund(db_session, self.payload("650520"), lkb_funds["rest"])
        with pytest.raises(HTTPException):
            R._require_locked_fund(db_session, self.payload("650520"), lkb_funds["cc"])

    def test_override_still_lets_the_claimer_pick(self, db_session, lkb_funds):
        from routes.finance import petty_routes as R
        p = self.payload("650520")
        p.fund_override = True
        R._require_locked_fund(db_session, p, lkb_funds["cc"])
