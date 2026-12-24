"""คำนวณชั้น TOA ของการเคลียร์ใหม่ทีละใบ — สำหรับใบที่อนุมัติเคลียร์ครบไปก่อนกติกาใช้เกินแล้วขยับชั้น
ใช้กับทุกใบ (24/12/2026) แล้วยอดใช้จริงข้ามชั้น เช่น ADV-2612-042 ขอ 93,600 (6.4) ใช้จริง 100,306 (6.3)

ไม่รีเซ็ตรอบ: ขั้นที่อนุมัติไปแล้วยังนับ ใบกลับไปรออนุมัติเคลียร์ที่ขั้นแรกที่ยังขาด
ถ้าคนที่กดไปแล้วมีระดับถึงขั้นที่ขาดอยู่แล้ว ไม่เขียนอะไร (เท่ากับผ่านไปแล้ว)

    python -m scripts.finance.reclear_tier ADV-2612-042              # dry-run ดูอย่างเดียว
    python -m scripts.finance.reclear_tier ADV-2612-042 --execute    # เขียนจริง
    python -m scripts.finance.reclear_tier ADV-2612-042 --execute --send-mail   # + อีเมลรอท่านอนุมัติการเคลียร์
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from fastapi import BackgroundTasks

from models.finance_model import FinAdvance, FinAdvanceLog, FinClearApprovalLog
from routes.finance import advance_routes as r
from services.finance import advance_logic as logic
from services.finance import clear_approval_logic as clr

REMARK = "คำนวณชั้น TOA ของการเคลียร์ใหม่ตามยอดใช้จริง (ผู้ใช้สั่ง 24/12/2026)"


def retier(db, form_id: str, execute: bool = False, background_tasks=None) -> dict:
    """คืน dict บอกผล · execute=False ไม่เขียนอะไร"""
    sub = r.repo.get_advance_submission(db, form_id)
    if sub is None:
        return {"result": "not_found"}
    q = db.query(FinAdvance).filter(FinAdvance.submission_id == sub.id)
    adv = (q.with_for_update() if execute else q).first()
    if adv is None:
        return {"result": "not_paid"}
    out = {"form_id": form_id, "fin_status": adv.fin_status, "amount_actual": str(adv.amount_actual),
           "approved_clause": adv.clear_approved_clause}
    if adv.fin_status != logic.FIN_CLEARING_SUBMITTED:
        return {**out, "result": "skip_not_waiting_for_accounting"}

    info, ctx = r._clear_plan(db, sub)
    out.update(new_clause=info["clause"], steps=[(s["step"], s["required_level"]) for s in info["steps"]])
    if not clr.needs_reapproval(adv.clear_approved_clause, info["clause"], ctx.tiers):
        return {**out, "result": "no_change"}

    done = r._clear_round_steps(db, form_id)
    remaining = [s for s in info["steps"] if s["step"] not in done]
    out["done_steps"] = sorted(done)
    if not remaining:
        return {**out, "result": "no_change"}
    first = remaining[0]

    # คนที่กดในรอบนี้ ระดับถึงขั้นที่ขาดแล้ว = ถ้าตอนนั้นสายยาวเท่านี้ ก็ข้ามขั้นนี้ไปแล้ว
    rows = (db.query(FinClearApprovalLog).filter(FinClearApprovalLog.form_id == form_id)
            .order_by(FinClearApprovalLog.id).all())
    start = max((i + 1 for i, x in enumerate(rows) if x.action == "SUBMITTED"), default=0)
    clickers = {x.action_by for x in rows[start:] if x.action == "APPROVED" and x.action_by}
    levels = {eid: (ctx.people.get(eid) or {}).get("level") for eid in clickers}
    out["approver_levels"] = levels
    if any(lv is not None and lv >= first["required_level"] for lv in levels.values()):
        return {**out, "result": "already_covered"}

    out.update(result="would_reopen" if not execute else "reopened", pending_step=first["step"],
               pending_level=first["required_level"])
    try:
        out["notify"] = r._clear_approver_emails(db, sub, info, ctx, first["step"])
    except Exception as exc:  # noqa: BLE001
        out["notify"] = f"หาอีเมลไม่ได้: {exc}"
    if not execute:
        db.rollback()
        return out

    before = {"fin_status": adv.fin_status, "clear_approval_level": adv.clear_approval_level,
              "clause": adv.clear_approved_clause}
    adv.fin_status = logic.FIN_CLEAR_PENDING
    adv.clear_approval_level = first["step"]
    db.add(FinAdvanceLog(advance_id=adv.id, action="CLEAR_RETIER", remark=REMARK, action_by="system",
                         changes={"fin_status": [before["fin_status"], logic.FIN_CLEAR_PENDING],
                                  "clear_approval_level": [before["clear_approval_level"], first["step"]],
                                  "clause": [before["clause"], info["clause"]]}))
    db.commit()
    if background_tasks is not None:
        r._queue_clear_pending(background_tasks, db, sub, info, ctx, first["step"],
                               amount_paid=adv.amount_paid, amount_actual=adv.amount_actual,
                               settle_amount=adv.settle_amount)
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("form_id")
    p.add_argument("--execute", action="store_true", help="เขียนจริง (ไม่ใส่ = dry-run)")
    p.add_argument("--send-mail", action="store_true", help="ส่งอีเมลรอท่านอนุมัติการเคลียร์ให้ขั้นที่เปิดใหม่")
    a = p.parse_args(argv)
    from database import SessionLocal

    db = SessionLocal()
    bt = BackgroundTasks() if (a.execute and a.send_mail) else None
    try:
        out = retier(db, a.form_id, execute=a.execute, background_tasks=bt)
        for k, v in out.items():
            print(f"{k}: {v}")
        if bt is not None:
            asyncio.run(bt())
            print("mail: queued and sent (ถ้าเปิดสวิตช์อีเมลไว้)")
        if not a.execute:
            print("\n(dry-run — ยังไม่ได้เขียน ใส่ --execute เพื่อเขียนจริง)")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
