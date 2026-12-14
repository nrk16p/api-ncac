"""ขั้นผู้บริหารของเงินสดย่อย — ค่าเดินทางยอดสูง (Bew 14/12/2026, brief menaIT docs/features/2026-12-14-petty-travel-exec-approval.md)

spec ของประเภทตั้ง `exec_approval: {"min_amount": 1000}` → ใบที่ยอดรวมทั้งใบถึงเกณฑ์ ไม่ผ่านหัวหน้าตาม TOA
แต่ผ่าน ผู้จัดการฝ่าย → ผู้บริหารสายงาน แล้วค่อยถึงเจ้าของเงินสด · ไม่ตั้ง key = ทางเดิม (ปิดฟีเจอร์ได้โดยไม่ deploy)

- ผู้จัดการฝ่าย = ระดับ 5–6 ในฝ่าย (division) เดียวกับผู้เปิดใบ คนใดคนหนึ่งกดได้ · ไม่มี = ข้ามขั้น
- ผู้บริหารสายงาน = รอง ผอ. (7) / ผอ.สาย (8) ที่ form_approver_divisions ผูกกับฝ่ายนั้น + ระดับ 9 ที่ดูแลฝ่ายนั้น
  ใครก็ได้ในกลุ่มนี้กดแทนกันได้ · แจ้ง (log) ชั้นต่ำสุดที่มีคน
- ต้องระดับสูงกว่าผู้เปิดใบ · ห้ามอนุมัติใบตัวเอง
- อีเมลถึงคนที่แจ้ง (petty_mail.notify_exec_pending) ยกเว้น NEVER_EMAIL ที่กดได้แต่ไม่รับอีเมล (Bew 14/12/2026)

ไฟล์นี้ไม่แตะฐานข้อมูล — people/mappings มาจาก approval_repo.load_context
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Iterable, Mapping, Optional

from services.finance import approval_logic as rules

STEP_DIV_MGR = "DIV_MGR"
STEP_PATH_EXEC = "PATH_EXEC"
STEPS = (STEP_DIV_MGR, STEP_PATH_EXEC)

DIV_MGR_LEVELS = (5, 6)       # Manager / Senior Manager
PATH_EXEC_LEVELS = (7, 8)     # Deputy C-level (รอง ผอ.สาย) / C-level (ผอ.สาย) — ต้องผูกฝ่ายใน form_approver_divisions
TOP_LEVEL = rules.ORG_WIDE_LEVEL
# ผู้บริหารที่อนุมัติแทนได้แต่ไม่ต้องได้อีเมล (Bew 14/12/2026) — ฝ่ายที่เหลือแต่ท่านเหล่านี้ = ไม่มีใครได้อีเมล
NEVER_EMAIL = frozenset({"563328", "360002"})


def _amount(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def needs_exec(spec: Optional[Mapping], amount) -> bool:
    rule = (spec or {}).get("exec_approval") if isinstance(spec, Mapping) else None
    if not isinstance(rule, Mapping) or rule.get("min_amount") is None:
        return False
    return _amount(amount) >= _amount(rule["min_amount"])


def _usable(person: Mapping, requester: Mapping) -> bool:
    level = person.get("level") or 0
    return (person.get("active", True) and str(person.get("employee_id")) != str(requester.get("employee_id"))
            and str(person.get("employee_id")) not in rules.EXCLUDED_APPROVERS
            and level > (requester.get("level") or 0))


def div_managers(people: Mapping[str, Mapping], requester_id: Optional[str]) -> list:
    """ระดับ 5–6 ในฝ่ายเดียวกับผู้เปิดใบ (เรียงตามรหัส)"""
    requester = people.get(str(requester_id or ""))
    if requester is None or requester.get("division_id") is None:
        return []
    return sorted((p for p in people.values()
                   if p.get("level") in DIV_MGR_LEVELS and p.get("division_id") == requester["division_id"]
                   and _usable(p, requester)), key=lambda p: str(p["employee_id"]))


def path_execs(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]],
               requester_id: Optional[str]) -> tuple[list, list]:
    """(คนที่กดได้, คนที่แจ้ง) ของขั้นผู้บริหารสายงาน
    กดได้ = ระดับ 7–8 ที่ผูกฝ่ายนี้ + ระดับ 9 ที่ดูแลฝ่ายนี้ (ฝ่ายที่ไม่มีระดับ 9 ดูแล = ระดับ 9 ทุกคน)
    แจ้ง = ชั้นต่ำสุดที่มีคน (รอง ผอ. ก่อน ไม่มีค่อย ผอ.สาย แล้วระดับ 9)"""
    requester = people.get(str(requester_id or ""))
    if requester is None:
        return [], []
    division = requester.get("division_id")
    mapped = [p for p in people.values()
              if p.get("level") in PATH_EXEC_LEVELS and division is not None
              and division in (mappings.get(p["employee_id"]) or ()) and _usable(p, requester)]
    top = [p for p in people.values() if p.get("level") == TOP_LEVEL and _usable(p, requester)]
    owners = [p for p in top if division in rules.TOP_LEVEL_DIVISIONS.get(str(p["employee_id"]), frozenset())]
    top = owners or top
    eligible = sorted(mapped + top, key=lambda p: (p.get("level") or 0, str(p["employee_id"])))
    if not eligible:
        return [], []
    lowest = eligible[0].get("level")
    return eligible, [p for p in eligible if p.get("level") == lowest]


def approvers(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: Optional[str],
              step: str) -> tuple[list, list]:
    """(คนที่กดได้, คนที่แจ้ง) ของขั้นนั้น · คนที่แจ้งไม่รวม NEVER_EMAIL"""
    if step == STEP_DIV_MGR:
        eligible = div_managers(people, requester_id)
        notify = eligible
    else:
        eligible, notify = path_execs(people, mappings, requester_id)
    return eligible, [p for p in notify if str(p["employee_id"]) not in NEVER_EMAIL]


def plan(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: Optional[str]) -> list:
    """ขั้นที่ใบนี้ต้องผ่าน — ขั้นที่ไม่มีคนกดได้ถูกข้าม (ว่าง = ไม่มีผู้บริหารเลย ใช้ทางเดิม)"""
    return [step for step in STEPS if approvers(people, mappings, requester_id, step)[0]]


def can_approve(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: Optional[str],
                step: str, employee_id: Optional[str]) -> bool:
    eligible, _ = approvers(people, mappings, requester_id, step)
    return any(str(p["employee_id"]) == str(employee_id) for p in eligible)


def is_notified(people: Mapping[str, Mapping], mappings: Mapping[str, Iterable[int]], requester_id: Optional[str],
                step: str, employee_id: Optional[str]) -> bool:
    _, notify = approvers(people, mappings, requester_id, step)
    return any(str(p["employee_id"]) == str(employee_id) for p in notify)


def next_step(steps: list, current: str) -> Optional[str]:
    """ขั้นถัดไปหลังกดขั้น current ตามลำดับ STEPS — None = ครบแล้ว ไปเจ้าของเงินสด
    current ไม่อยู่ใน steps แล้ว (คนในฝ่ายเปลี่ยนระหว่างรอ / superadmin กดแทน) ก็ยังไม่ข้ามขั้นหลัง"""
    order = STEPS.index(current) if current in STEPS else -1
    return next((step for step in steps if STEPS.index(step) > order), None)
