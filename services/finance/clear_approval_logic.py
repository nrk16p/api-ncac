"""อนุมัติการเคลียร์เงิน — ผู้เบิกส่งเคลียร์แล้วต้องผ่านหัวหน้าก่อนถึงบัญชี
(ผู้ใช้สั่ง 19/10/2026: "ตอนเคลียร์ ก่อนถึงบัญชี ต้องผ่านการอนุมัติตามขั้น เหมือนตอนขอเบิก")

กติกาที่ตกลงกันไว้
- ขั้นอนุมัติ **อย่างน้อยเท่าตอนขอเบิก** คิดจากยอดในใบขอ ใช้น้อยกว่าหรือใช้ 0 ก็ต้องผ่านชั้นเดิม
  (ผู้ใช้สั่ง 26/10/2026 · เดิม 19/10 ตัดชั้นด้วยยอดที่ใช้จริง)
- ใช้เกินยอดขอจนข้ามชั้น TOA → ขั้นขยับขึ้นตามยอดใช้จริง (ผู้ใช้สั่ง 19/12/2026) ดู clear_amount
  ใช้เฉพาะใบที่ยื่นขอเบิกตั้งแต่ ACTUAL_FROM_DEFAULT (เวลาไทย) ใบเดิมในระบบใช้กติกาเดิม
  ผู้ใช้ไม่อยากตั้ง env (19/12/2026) จึงฝังเวลาเริ่มไว้ในโค้ด · env CLEAR_TOA_ACTUAL_FROM ใช้เลื่อนวันได้ถ้าจำเป็น
- ขั้นตอนเหมือนตอนขอเบิกทุกอย่าง: ไล่ขั้นตาม TOA และขั้นพิเศษแผนกบัญชี
- บัญชีส่งกลับแก้ไข แล้วผู้เบิกแก้ส่งใหม่ → ขึ้นอนุมัติใหม่ **เฉพาะตอนยังไม่เคยผ่าน หรือชั้นเปลี่ยน**

ไม่มี DB ไม่มี FastAPI — รับ dict ล้วน เพื่อให้เทสต์ได้โดยไม่ต้องต่อฐาน
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Mapping, Optional
from zoneinfo import ZoneInfo

from services.finance import approval_logic as rules
from services.finance.advance_logic import AdvanceRuleError, InvalidTransition, NotAllowed

STEP_LEADER = rules.STEP_LEADER

NOT_OWNER = "เฉพาะผู้เบิกเงินเท่านั้นที่ส่งเคลียร์ได้"
NOT_ELIGIBLE = "คุณไม่มีอำนาจอนุมัติการเคลียร์ของคำขอนี้"
ALREADY_APPROVED = "คุณอนุมัติขั้นนี้ไปแล้ว"
NOT_PENDING = "รายการนี้ไม่ได้รออนุมัติการเคลียร์"
REJECT_REMARK_REQUIRED = "กรุณาระบุเหตุผลที่ไม่อนุมัติการเคลียร์"


BKK = ZoneInfo("Asia/Bangkok")


def parse_actual_from(raw: Optional[str]) -> Optional[datetime]:
    """env CLEAR_TOA_ACTUAL_FROM เช่น "2026-12-22T08:00" (เวลาไทย) → naive UTC แบบเดียวกับ created_at ในฐาน
    ว่างหรืออ่านไม่ออก → None = ปิดกติกาใหม่"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=BKK)
    return at.astimezone(timezone.utc).replace(tzinfo=None)


ACTUAL_FROM_DEFAULT = "2026-12-19T11:17"  # เวลาไทยตอนตกลงกติกานี้ ใบที่ยื่นหลังจากนี้ใช้กติกาใหม่


def actual_from(raw: Optional[str]) -> datetime:
    """วันเริ่มกติกาใช้เกินแล้วขยับชั้น — env ถ้าตั้งและอ่านออก ไม่งั้นใช้ค่าในโค้ด (เปิดเสมอหลัง deploy)"""
    return parse_actual_from(raw) or parse_actual_from(ACTUAL_FROM_DEFAULT)


def actual_rule_applies(request_created_at: Optional[datetime], start: Optional[datetime]) -> bool:
    """ใบนี้ใช้กติกาใช้เกินแล้วขยับชั้นไหม — เฉพาะใบที่ยื่นขอเบิกตั้งแต่วันเริ่ม (ผู้ใช้สั่ง 19/12/2026)"""
    if start is None or request_created_at is None:
        return False
    return request_created_at >= start


def clear_amount(requested, actual):
    """ยอดที่ใช้คิดชั้นอนุมัติเคลียร์ = ยอดที่มากกว่าระหว่างยอดขอกับยอดใช้จริง (ผู้ใช้สั่ง 19/12/2026)
    ใช้น้อยกว่ายอดขอ ชั้นเท่าเดิม · ใช้เกินจนข้ามชั้น ขยับขึ้นตาม TOA · ยังไม่มียอดใช้จริง ใช้ยอดขอ"""
    req = Decimal(str(requested))
    if actual is None:
        return req
    return max(req, Decimal(str(actual)))


def plan(tiers, people: Mapping[str, Mapping], mappings, requester_employee_id: str, amount) -> dict:
    """สายอนุมัติของการเคลียร์ — amount มาจาก clear_amount (ยอดขอ หรือยอดใช้จริงถ้าเกิน)"""
    return rules.evaluate(tiers, people, mappings, requester_employee_id, amount)


def clause_for(tiers, amount) -> str:
    return rules.pick_tier(tiers, amount)["clause"]


def needs_approval(plan_info: Mapping) -> bool:
    """ตอนนี้มีขั้น 1 เสมอ แต่เก็บไว้เป็นประตูเดียวเผื่อกติกาเปลี่ยน"""
    return bool(plan_info.get("steps"))


def needs_reapproval(approved_clause: Optional[str], new_clause: str, tiers=None) -> bool:
    """แก้แล้วส่งใหม่: ขึ้นอนุมัติใหม่เฉพาะตอนข้ามชั้น (ผู้ใช้เลือก 19/10/2026)
    ส่ง tiers มา → อนุมัติใหม่เฉพาะตอนชั้น**ขยับขึ้น** ลดยอดลงชั้นต่ำกว่าไม่ต้องกดซ้ำ (ผู้ใช้สั่ง 19/12/2026)
    หาข้อไม่เจอในตาราง → อนุมัติใหม่ไว้ก่อน"""
    if approved_clause is None:
        return True
    if approved_clause == new_clause:
        return False
    if tiers is None:
        return True
    order = {t["clause"]: t["sort_order"] for t in tiers}
    if approved_clause not in order or new_clause not in order:
        return True
    return order[new_clause] > order[approved_clause]


def step_spec(plan_info: Mapping, step: int) -> Mapping:
    for spec in plan_info.get("steps") or ():
        if spec["step"] == step:
            return spec
    raise InvalidTransition(NOT_PENDING)


def next_step(plan_info: Mapping, step: int) -> Optional[int]:
    """ขั้นถัดไป หรือ None ถ้าขั้นนี้คือขั้นสุดท้าย"""
    steps = [s["step"] for s in plan_info.get("steps") or ()]
    later = [s for s in steps if s > step]
    return min(later) if later else None


def check_submit(status, *, is_owner: bool) -> None:
    if not is_owner:
        raise NotAllowed(NOT_OWNER)


def can_approve(plan_info: Mapping, people: Mapping[str, Mapping], mappings,
                requester_employee_id: str, approver_employee_id: str, step: int,
                already: tuple = ()) -> bool:
    """`already` = users.id ของคนที่อนุมัติขั้นก่อนหน้าในรอบนี้ — ห้ามคนเดิมกดสองขั้น"""
    spec = step_spec(plan_info, step)
    requester = people.get(requester_employee_id) or {}
    if rules.superadmin_may_approve(approver_employee_id, requester_employee_id, requester):
        return True
    approver = people.get(approver_employee_id)
    if approver is None:
        return False
    return rules.may_approve(people.values(), approver, requester, spec["required_level"], mappings, already,
                             spec.get("approver"), spec.get("stand_in_level"))


def check_approve(status_pending: bool, eligible: bool) -> None:
    if not status_pending:
        raise InvalidTransition(NOT_PENDING)
    if not eligible:
        raise NotAllowed(NOT_ELIGIBLE)


def check_reject(status_pending: bool, eligible: bool, remark) -> str:
    check_approve(status_pending, eligible)
    text = (remark or "").strip()
    if not text:
        raise AdvanceRuleError(REJECT_REMARK_REQUIRED)
    return text


HISTORY_ACTIONS = ("APPROVED", "REJECTED")


def latest_per_form(rows) -> list:
    """rows: log ของผู้อนุมัติคนหนึ่ง เรียงใหม่สุดก่อน (created_at desc, id asc) → เก็บแถวแรกของแต่ละใบ
    = การกดล่าสุดของคนนั้น · ขั้นที่ข้ามให้ถูกบันทึกเวลาเดียวกันหลังขั้นที่กดจริง จึงได้ขั้นที่กดจริงเสมอ"""
    seen, kept = set(), []
    for row in rows:
        if row.form_id in seen:
            continue
        seen.add(row.form_id)
        kept.append(row)
    return kept
