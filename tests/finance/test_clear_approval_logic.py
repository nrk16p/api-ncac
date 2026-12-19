"""อนุมัติการเคลียร์ — ตรรกะล้วน (ผู้ใช้สั่ง 19/10/2026) · ตั้งแต่ 26/10/2026 route ส่งยอดในใบขอเข้ามา
ใช้น้อยกว่ายอดขอ ขั้นเท่าเดิม · ตั้งแต่ 19/12/2026 ใช้เกินจนข้ามชั้น ขั้นขยับขึ้นตาม TOA (ดู test_flow_e2e_sqlite)"""
import os
from decimal import Decimal

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")

from services.finance import clear_approval_logic as cl  # noqa: E402
from services.finance.advance_logic import InvalidTransition, NotAllowed  # noqa: E402

TIERS = [
    {"clause": "6.7", "amount_max": Decimal("2000"), "min_level": 2, "approver_label": "Asst. Sup", "sort_order": 1},
    {"clause": "6.6", "amount_max": Decimal("5000"), "min_level": 3, "approver_label": "Sup", "sort_order": 2},
    {"clause": "6.5", "amount_max": Decimal("20000"), "min_level": 5, "approver_label": "MGR", "sort_order": 3},
    {"clause": "6.4", "amount_max": Decimal("100000"), "min_level": 8, "approver_label": "CL", "sort_order": 4},
]
AE = "580285"    # คุณเอ๋ ระดับ 2 ฝ่ายบัญชี
PU = "600181"    # คุณปู ระดับ 3
BANK = "690604"  # คุณแบงค์ ระดับ 5
PONG = "660057"  # คุณป้อง ระดับ 8 ฝ่ายบริหาร (ผูกฝ่ายบัญชีไว้)
PEOPLE = {
    AE:   {"employee_id": AE, "id": 1, "level": 2, "department_id": 6, "division_id": 6, "active": True},
    PU:   {"employee_id": PU, "id": 2, "level": 3, "department_id": 6, "division_id": 6, "active": True},
    BANK: {"employee_id": BANK, "id": 3, "level": 5, "department_id": 6, "division_id": 6, "active": True},
    PONG: {"employee_id": PONG, "id": 4, "level": 8, "department_id": 1, "division_id": 1, "active": True},
}
MAPS = {PONG: {6}}


def plan(amount, who=AE):
    return cl.plan(TIERS, PEOPLE, MAPS, who, amount)


def test_ยอด_18000_เข้าข้อ_6_5_ไล่ระดับ_3_แล้ว_5():
    p = plan(Decimal("18000"))
    assert p["clause"] == "6.5"
    assert [s["required_level"] for s in p["steps"]] == [3, 5]


def test_ยอดเล็กเข้าข้อ_6_7_ขั้นเดียว():
    assert plan(Decimal("1800"))["clause"] == "6.7"
    assert [s["required_level"] for s in plan(Decimal("1800"))["steps"]] == [3]


def test_ยอด_30000_เข้าข้อ_6_4_สามขั้น():
    p = plan(Decimal("30000"))
    assert p["clause"] == "6.4"
    assert [s["required_level"] for s in p["steps"]] == [3, 5, 8]


def test_ระดับถึง_TOA_อนุมัติได้_ผู้เบิกอนุมัติเองไม่ได้():
    p = plan(Decimal("18000"))
    assert cl.can_approve(p, PEOPLE, MAPS, AE, BANK, step=1)
    assert not cl.can_approve(p, PEOPLE, MAPS, AE, AE, step=1)


def test_หัวหน้ากดขั้นแรกได้_ขั้นถัดไปต้องระดับถึง():
    p = plan(Decimal("18000"))          # ระดับ 3 → 5
    assert cl.can_approve(p, PEOPLE, MAPS, AE, PU, step=1)
    assert not cl.can_approve(p, PEOPLE, MAPS, AE, PU, step=2)
    assert cl.can_approve(p, PEOPLE, MAPS, AE, BANK, step=2)
    p = plan(Decimal("30000"))          # ระดับ 3 → 5 → 8
    assert cl.can_approve(p, PEOPLE, MAPS, AE, BANK, step=2)
    assert not cl.can_approve(p, PEOPLE, MAPS, AE, BANK, step=3)
    assert cl.can_approve(p, PEOPLE, MAPS, AE, PONG, step=3)


def test_ระดับสูงกว่าอนุมัติแทนได้():
    assert cl.can_approve(plan(Decimal("1800")), PEOPLE, MAPS, AE, BANK, step=1)


def test_ยอดที่ต้องสูงกว่าหัวหน้ามีขั้น_2_ยอดเล็กจบขั้นเดียว():
    assert cl.next_step(plan(Decimal("18000")), 1) == 2
    assert cl.next_step(plan(Decimal("18000")), 2) is None
    assert cl.next_step(plan(Decimal("1800")), 1) is None


def test_ส่งเคลียร์ได้เฉพาะผู้เบิก():
    cl.check_submit("AWAITING_CLEARING", is_owner=True)
    with pytest.raises(NotAllowed):
        cl.check_submit("AWAITING_CLEARING", is_owner=False)


def test_อนุมัติได้เฉพาะตอนรออนุมัติเคลียร์():
    with pytest.raises(InvalidTransition):
        cl.check_approve(status_pending=False, eligible=True)
    with pytest.raises(NotAllowed):
        cl.check_approve(status_pending=True, eligible=False)
    cl.check_approve(status_pending=True, eligible=True)


def test_ไม่อนุมัติต้องมีเหตุผล():
    assert cl.check_reject(True, True, "  ใบเสร็จไม่ครบ ") == "ใบเสร็จไม่ครบ"
    with pytest.raises(Exception):
        cl.check_reject(True, True, "   ")


def test_แก้แล้วส่งใหม่_ขึ้นอนุมัติใหม่เฉพาะตอนข้ามชั้น():
    """ผู้ใช้เลือก 19/10/2026: แก้เล็กน้อยไม่กวนหัวหน้า แก้จนข้ามชั้นถึงขึ้นใหม่"""
    assert cl.needs_reapproval("6.5", "6.5") is False
    assert cl.needs_reapproval("6.5", "6.4") is True
    assert cl.needs_reapproval(None, "6.5") is True   # ยังไม่เคยอนุมัติ


def test_clause_for_ตรงกับ_plan():
    for amount in ("1800", "18000", "30000"):
        assert cl.clause_for(TIERS, Decimal(amount)) == plan(Decimal(amount))["clause"]


def test_latest_per_form_keeps_first_row_of_each_form():
    from types import SimpleNamespace as R
    rows = [R(form_id="A", step=3, action="APPROVED"), R(form_id="A", step=1, action="REJECTED"),
            R(form_id="B", step=1, action="APPROVED"), R(form_id="A", step=2, action="APPROVED")]
    assert [(r.form_id, r.step) for r in cl.latest_per_form(rows)] == [("A", 3), ("B", 1)]


# ---- ยอดที่ใช้คิดชั้นเคลียร์ (ผู้ใช้สั่ง 19/12/2026) ----
# ใช้น้อยกว่ายอดขอ ชั้นเท่าเดิม · ใช้เกินจนข้ามชั้น ขยับขึ้นตาม TOA

def test_ใช้น้อยกว่ายอดขอ_คิดจากยอดขอ():
    assert cl.clear_amount(Decimal("4000"), Decimal("1500")) == Decimal("4000")
    assert cl.clear_amount(Decimal("4000"), Decimal("0")) == Decimal("4000")


def test_ยังไม่มียอดใช้จริง_คิดจากยอดขอ():
    assert cl.clear_amount(Decimal("4000"), None) == Decimal("4000")


def test_ใช้เกินยอดขอ_คิดจากยอดใช้จริง():
    assert cl.clear_amount(Decimal("4000"), Decimal("6000")) == Decimal("6000")
    assert cl.clear_amount(4000.0, Decimal("6000.50")) == Decimal("6000.50")


def test_ใช้เกินจนข้ามชั้น_สายอนุมัติยาวขึ้น():
    p = plan(cl.clear_amount(Decimal("4000"), Decimal("6000")))
    assert p["clause"] == "6.5"
    assert [s["required_level"] for s in p["steps"]] == [3, 5]


def test_ใช้เกินแต่ไม่ข้ามชั้น_สายเท่าเดิม():
    p = plan(cl.clear_amount(Decimal("3000"), Decimal("3600")))
    assert p["clause"] == "6.6"
    assert [s["required_level"] for s in p["steps"]] == [3]


# ---- ใช้เฉพาะใบที่ยื่นหลังวันเริ่ม (ผู้ใช้สั่ง 19/12/2026 "ไม่นับของเดิม คิดเฉพาะของใหม่หลัง deploy") ----
from datetime import datetime  # noqa: E402


def test_วันเริ่มเวลาไทย_แปลงเป็น_UTC_แบบในฐาน():
    assert cl.parse_actual_from("2026-12-22T08:00") == datetime(2026, 12, 22, 1, 0)
    assert cl.parse_actual_from("2026-12-22T08:00+07:00") == datetime(2026, 12, 22, 1, 0)


def test_ไม่ตั้งวันเริ่มหรืออ่านไม่ออก_ปิดกติกาใหม่():
    assert cl.parse_actual_from(None) is None
    assert cl.parse_actual_from("  ") is None
    assert cl.parse_actual_from("พรุ่งนี้") is None
    assert not cl.actual_rule_applies(datetime(2027, 1, 1), None)


def test_ใบที่ยื่นก่อนวันเริ่มใช้กติกาเดิม_ตั้งแต่วันเริ่มใช้กติกาใหม่():
    start = datetime(2026, 12, 22, 1, 0)
    assert not cl.actual_rule_applies(datetime(2026, 12, 22, 0, 59), start)
    assert cl.actual_rule_applies(datetime(2026, 12, 22, 1, 0), start)
    assert not cl.actual_rule_applies(None, start)


# ---- อนุมัติซ้ำเฉพาะตอนชั้นขยับขึ้น (ผู้ใช้สั่ง 19/12/2026) ----

def test_ชั้นขยับขึ้น_ต้องอนุมัติใหม่():
    assert cl.needs_reapproval("6.6", "6.5", TIERS) is True
    assert cl.needs_reapproval("6.6", "6.4", TIERS) is True


def test_ชั้นเท่าเดิมหรือลดลง_ไม่ต้องอนุมัติซ้ำ():
    assert cl.needs_reapproval("6.5", "6.5", TIERS) is False
    assert cl.needs_reapproval("6.5", "6.6", TIERS) is False
    assert cl.needs_reapproval("6.4", "6.7", TIERS) is False


def test_ยังไม่เคยผ่าน_หรือหาข้อไม่เจอในตาราง_อนุมัติใหม่ไว้ก่อน():
    assert cl.needs_reapproval(None, "6.6", TIERS) is True
    assert cl.needs_reapproval("9.9", "6.6", TIERS) is True
    assert cl.needs_reapproval("6.6", "9.9", TIERS) is True


def test_ไม่ตั้ง_env_ใช้วันเริ่มในโค้ด_กติกาเปิดเลย():
    """ผู้ใช้ไม่อยากตั้ง env (19/12/2026): ไม่ตั้งหรือพิมพ์ผิด → ใช้ ACTUAL_FROM_DEFAULT"""
    default = cl.parse_actual_from(cl.ACTUAL_FROM_DEFAULT)
    assert default == datetime(2026, 12, 19, 4, 17)
    assert cl.actual_from(None) == default
    assert cl.actual_from("22/12/2026") == default
    assert cl.actual_from("2027-01-01T08:00") == datetime(2027, 1, 1, 1, 0)
