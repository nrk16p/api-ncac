"""หัวหน้าที่อนุมัติเคลียร์ของเงินสดย่อย — ตามสายงานของเจ้าของเงินสด (flow v2 29/10/2026)

ใช้ engine ของ Advance ทั้งชุด (approval_logic) โดยให้เจ้าของเงินสดเป็น "ผู้ขอ":
แผนกเดียวกันก่อน ไม่มีใครในแผนกค่อยขยายทั้งฝ่าย · ผู้ดูแลฝ่ายกับระดับ 9 กดได้ · เจ้าตัวกดเองไม่ได้
ฟังก์ชันในไฟล์นี้ไม่แตะฐานข้อมูล — people/mappings มาจาก approval_repo.load_context
"""
from __future__ import annotations

from typing import Iterable, Mapping, Optional

from services.finance import approval_logic as rules


def can_clear(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], holder_id: str,
              required: int, approver_id: str) -> bool:
    holder = people.get(holder_id)
    approver = people.get(approver_id)
    if holder is None or approver is None:
        return False
    return rules.may_approve(list(people.values()), approver, holder, required, mappings)


def clear_notify(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], holder_id: str,
                 required: int) -> list:
    """คนที่ควรได้อีเมล: ชั้นต่ำสุดที่กดได้ สาขาเดียวกับเจ้าของเงินสดก่อน (กติกาเดียวกับ Advance)"""
    holder = people.get(holder_id)
    if holder is None:
        return []
    eligible = rules.eligible_approvers(list(people.values()), holder, required, mappings)
    return rules.notify_approvers(eligible, required, requester=holder)


# ---- ผู้อนุมัติเคลียร์ที่กำหนดรายกองทุน (ผู้ใช้สั่ง 26/11/2026) ----
# กองที่อยู่ในรายการนี้ไม่ดูสายงานของเจ้าของเงินสด: กดอนุมัติเคลียร์ได้เฉพาะคนในรายการ (กับ superadmin ที่ route)
# notify = คนที่ได้อีเมลและเห็นในแถบ "รอฉันอนุมัติ" · เจ้าของเงินสดกดรอบของตัวเองไม่ได้เสมอ
# key = (branch_code, division_code) ของ fin_petty_funds
CLEAR_APPROVER_OVERRIDES: dict = {
    # บัญชี ลาดกระบัง (03-A04 ฟาง 610055) → นุ่น พุทธชาติ 690261 คนเดียว — แยกตามศูนย์ (ผู้ใช้สั่ง 29/11/2026
    # "นุ่นกับพี่ปู อนุมัติแยกตามศูนย์" · เดิม 26/11 ให้พี่ปู 600181 กดได้ด้วย)
    ("03", "A04"): {"approvers": ("690261",), "notify": ("690261",)},
}


def clear_override(fund) -> Optional[Mapping]:
    if fund is None:
        return None
    return CLEAR_APPROVER_OVERRIDES.get((str(fund.branch_code), str(fund.division_code)))


def can_clear_fund(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], fund,
                   required: int, approver_id: str) -> bool:
    """can_clear ที่รู้จักผู้อนุมัติเคลียร์รายกองทุน · กองที่ไม่อยู่ในรายการ = ตามสายงานเหมือนเดิม"""
    rule = clear_override(fund)
    if rule is None:
        return can_clear(people, mappings, fund.holder_employee_id, required, approver_id)
    from services.finance import petty_logic as L
    eid = str(approver_id or "")
    return eid in rule["approvers"] and eid != str(fund.holder_employee_id) and not L.is_co_holder(
        fund.branch_code, fund.division_code, eid)


def clear_notify_fund(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], fund,
                      required: int) -> list:
    rule = clear_override(fund)
    if rule is None:
        return clear_notify(people, mappings, fund.holder_employee_id, required)
    return [people.get(eid) or {"employee_id": eid} for eid in rule["notify"]
            if eid != str(fund.holder_employee_id)]


def clear_named(fund) -> tuple:
    """employee_id ของผู้อนุมัติเคลียร์ที่กำหนดไว้ (ว่าง = ตามสายงาน) — FE ใช้บอกว่ารอใคร"""
    rule = clear_override(fund)
    return tuple(rule["approvers"]) if rule else ()


# ---- หัวหน้าอนุมัติใบก่อนโอน (flow v3 → v3.2 TOA 7/11/2026) ----
# ระดับที่ต้องอนุมัติเอาจากตาราง TOA เดียวกับ Advance (fin_approval_tiers ตามยอด) และต้องสูงกว่าผู้ขอเบิก
# ถ้า TOA ให้อำนาจเจ้าของเงินสดอนุมัติใบนี้ได้เอง → ไม่มีขั้นหัวหน้า ใบไปรอเจ้าของเงินสดทีเดียว
# (ผู้ใช้สั่ง 7/11/2026 "ถ้า TOA ถูก ไม่ต้องผ่านหัวหน้าอนุมัติ" — ยกเลิกกติกา "คนอนุมัติ ≠ คนโอน" ของ 30/10)
# ถ้ายอดเกินอำนาจเจ้าของเงินสด หรือเขาไม่ได้อยู่ในสายงานของผู้ขอเบิก → รอหัวหน้าระดับตาม TOA เหมือนเดิม

def toa_required_level(tiers: Iterable[Mapping], requester_level: Optional[int], amount) -> int:
    """ระดับที่ TOA ต้องการสำหรับยอดนี้ สูงกว่าผู้ขอเบิกอย่างน้อยหนึ่งระดับ (สูตร Advance)
    ไม่มีตาราง TOA (เครื่องทดสอบ/ยอดผิด) → ถอยไปสูตรเดิมของ flow v3"""
    from services.finance import petty_logic as L  # petty_logic ไม่ import ไฟล์นี้ แต่กันวนไว้ก่อน
    tiers = list(tiers or ())
    if not tiers:
        return L.head_required_level(requester_level)
    try:
        tier = rules.pick_tier(tiers, amount)
    except rules.AdvanceRuleError:
        return L.head_required_level(requester_level)
    return min(max(int(tier["min_level"]), (requester_level or 0) + 1), L.TOP_LEVEL)


def holder_covers(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], tiers: Iterable[Mapping],
                  requester_id: Optional[str], holder_id: Optional[str], amount) -> bool:
    """TOA ให้เจ้าของเงินสดอนุมัติใบนี้เองได้ไหม (ระดับถึง + อยู่ในสายงานของผู้ขอเบิก) → ข้ามขั้นหัวหน้า
    เจ้าของเงินสดเปิดใบเอง = ไม่ครอบ (ห้ามอนุมัติใบตัวเอง) → ไปหาหัวหน้าของเขาตามปกติ"""
    requester = people.get(requester_id) if requester_id else None
    holder = people.get(holder_id) if holder_id else None
    if requester is None or holder is None:
        return False
    required = toa_required_level(tiers, requester.get("level"), amount)
    return rules.may_approve(list(people.values()), holder, requester, required, mappings)


def head_rule(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: str,
              holder_id: Optional[str], tiers: Iterable[Mapping] = (), amount=None) -> tuple[int, tuple]:
    """(ระดับที่ต้องอนุมัติขั้นหัวหน้า, users.id ที่ห้ามกด) — ไม่กันเจ้าของเงินสดแล้ว (TOA ตัดสินแทน)"""
    requester = people.get(requester_id) or {}
    return toa_required_level(tiers, requester.get("level"), amount), ()


# ---- หัวหน้าที่กำหนดตามแผนก+สาขาของผู้ขอเบิก (ผู้ใช้สั่ง 27/11/2026 จากตาราง UAT) ----
# แผนกที่อยู่ในรายการนี้ ขั้นหัวหน้าไม่ดูชั้นต่ำสุดตามสายงาน: กดได้และได้อีเมลเฉพาะคนที่กำหนด (กับ superadmin ที่ route)
# ผู้ขอเบิกเป็นคนที่กำหนดเอง = ใช้สายงานปกติ (ห้ามอนุมัติใบตัวเอง) · การข้ามขั้นหัวหน้าตาม TOA ของเจ้าของเงินสดไม่เปลี่ยน
# key = (department_id, site_id) ของผู้ขอเบิก
HEAD_OVERRIDES: dict = {
    (22, 2): ("610136",),  # Recruitment - Mass ลาดกระบัง → พี่เล็ก ศักดิ์ดาเดช แสงดิษฐ
    (7, 1): ("690309",),   # Compensation & Benefits สนญ. → กวินทัศน์ เมธาวัชร์ทวีพร (ผู้ใช้สั่ง 29/11/2026)
}


def named_heads(people: Mapping[str, Mapping], requester_id: Optional[str]) -> tuple:
    """คนที่กำหนดให้เป็นหัวหน้าของผู้ขอเบิกคนนี้ (ว่าง = ตามสายงาน)"""
    requester = people.get(requester_id) if requester_id else None
    if requester is None:
        return ()
    try:
        key = (int(requester.get("department_id")), int(requester.get("site_id")))
    except (TypeError, ValueError):
        return ()
    heads = tuple(h for h in HEAD_OVERRIDES.get(key, ()) if h != str(requester_id))
    return heads


def can_head(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: str,
             holder_id: Optional[str], approver_id: str, tiers: Iterable[Mapping] = (), amount=None) -> bool:
    requester = people.get(requester_id)
    approver = people.get(approver_id)
    if requester is None or approver is None:
        return False
    named = named_heads(people, requester_id)
    if named:
        return str(approver_id) in named
    required, excluded = head_rule(people, mappings, requester_id, holder_id, tiers, amount)
    return rules.may_approve(list(people.values()), approver, requester, required, mappings, excluded)


def head_notify(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: str,
                holder_id: Optional[str], tiers: Iterable[Mapping] = (), amount=None) -> list:
    """คนที่ได้อีเมลขั้นหัวหน้า: ชั้นต่ำสุดที่กดได้ สาขาเดียวกับผู้ขอเบิกก่อน"""
    requester = people.get(requester_id)
    if requester is None:
        return []
    named = named_heads(people, requester_id)
    if named:
        return [people.get(eid) or {"employee_id": eid} for eid in named]
    required, excluded = head_rule(people, mappings, requester_id, holder_id, tiers, amount)
    eligible = rules.eligible_approvers(list(people.values()), requester, required, mappings, excluded)
    return rules.notify_approvers(eligible, required, requester=requester)


# ---- หัวหน้าดูใบของลูกทีม (ผู้ใช้สั่ง 26/11/2026) ----
# "ลูกทีม" = ผู้ขอเบิกที่คนนี้เป็นหัวหน้าตามสายงานได้ ที่ระดับหัวหน้าขั้นต่ำ (สูตร flow v3: ≥ Supervisor และสูงกว่าผู้ขอเบิก)
# ดูได้อย่างเดียว ไม่แตะสิทธิ์กดอนุมัติ — ขั้นหัวหน้ายังตัดสินด้วย TOA ตามยอดเหมือนเดิม

def is_team_head(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: Optional[str],
                 viewer_id: Optional[str]) -> bool:
    if not requester_id or not viewer_id or str(requester_id) == str(viewer_id):
        return False
    requester = people.get(requester_id)
    viewer = people.get(viewer_id)
    if requester is None or viewer is None:
        return False
    from services.finance import petty_logic as L
    required = L.head_required_level(requester.get("level"))
    return rules.may_approve(list(people.values()), viewer, requester, required, mappings)
