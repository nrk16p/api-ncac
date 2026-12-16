"""ด่านตรวจของเบิกเงินสดย่อย — ล้วน ไม่ query เอง (repo ส่งข้อมูลที่ต้องใช้มาให้)

สองด่านคนละเรื่องกัน:
  เอกสารไม่ครบ = บล็อก ไม่มีทับ
  ซ้ำ          = เข้ม (บัตรชั่ง+เบอร์รถ+ทะเบียน) บล็อก · อ่อน (วันที่+รถ) เตือน ทับได้พร้อมเหตุผล
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Iterable, Mapping

from services.finance import petty_logic as L

STAGE_APPROVE = "BEFORE_APPROVE"
STAGE_SUBMIT_ACC = "BEFORE_SUBMIT_TO_ACCOUNTING"

# สลิปโอนของเจ้าของเงินสด — ใบที่เลือก "วิธีจ่าย = เงินสด" ไม่มีการโอน จึงไม่บังคับ (ผู้ใช้สั่ง 2/12/2026)
HOLDER_SLIP = "transfer"
CASH_PAYMENT = "เงินสด"

_FIELD_LABELS = {"dd_no": "เลขที่ใบรับสินค้า (DD)", "receipt_no": "เลขที่ใบเสร็จ"}

# spec เรียกรถว่าช่องเดียว แต่ตารางเก็บเป็นเบอร์รถ + ทะเบียน และผู้ใช้สั่งว่าด่านซ้ำต้องใช้ทั้งคู่
# ฉะนั้นช่อง truck ถือว่าครบเมื่อมีทั้งสองค่า
_ITEM_ALIASES = {"truck": ("truck_code", "truck_plate")}


def _item_value(item: Mapping, key: str):
    """ค่าช่องของแถว: คอลัมน์ก่อน แล้วค่อยดูใน extra (ช่องที่ไม่มีคอลัมน์ เช่น ขึ้นด่าน/ลงด่าน)"""
    value = item.get(key)
    if value not in (None, ""):
        return value
    extra = item.get("extra")
    return extra.get(key) if isinstance(extra, Mapping) else None


def _item_filled(item: Mapping, key: str) -> bool:
    return all(str(_item_value(item, k) or "").strip() != "" for k in _ITEM_ALIASES.get(key, (key,)))


# ช่องต่อแถวของค่าทางด่วน/ค่าเดินทางที่ใบเก่า (ก่อน 8/12/2026 ยังกรอกบนหัวใบ) เก็บไว้ใน detail
LEGACY_ITEM_KEYS = ("route_from", "route_to", "reason", "service", "leg", "dept")


def legacy_item_extra(detail: Mapping | None) -> dict | None:
    """ใบเก่าที่แถวไม่มี extra: ยืมเส้นทาง/เหตุผลจากหัวใบ ให้ด่านช่องบังคับของ spec ใหม่ไม่ตีใบเดิมตก"""
    if not isinstance(detail, Mapping):
        return None
    out = {k: detail[k] for k in LEGACY_ITEM_KEYS if str(detail.get(k) or "").strip()}
    return out or None


def _field_value(claim: Mapping, key: str):
    """ค่าช่องหัวใบ: คอลัมน์ของใบก่อน แล้วค่อยดูใน detail (ช่องตาม spec.header_fields)"""
    if key in claim and claim.get(key) not in (None, ""):
        return claim.get(key)
    detail = claim.get("detail") or {}
    return detail.get(key) if isinstance(detail, Mapping) else None


def paid_in_cash(claim: Mapping) -> bool:
    return str(_field_value(claim, "payment_method") or "").strip() == CASH_PAYMENT


def _rule_applies(when: str, claim: Mapping) -> bool:
    """เงื่อนไขที่รองรับ: always · total >= N · total < N · ช่อง == ค่า (ต่อกันด้วย &&)
    เช่น "payment_method == โอนเงิน && payee_type == บุคคล/ร้านเงินสด" (REQUIREMENT §3.3 บัตรประชาชน)
    เงื่อนไขที่อ่านไม่ออก = ไม่บังคับ ดีกว่าบล็อกใบด้วยกฎที่ผิด"""
    if not when or when == "always":
        return True
    amount = Decimal(str(claim.get("amount") or 0))
    try:
        if when.startswith("total >="):
            return amount >= Decimal(when.split(">=")[1].strip())
        if when.startswith("total <"):
            return amount < Decimal(when.split("<")[1].strip())
        if "==" in when:
            for clause in when.split("&&"):
                key, _, wanted = clause.partition("==")
                key, wanted = key.strip(), wanted.strip()
                if not key or not wanted:
                    return False
                if str(_field_value(claim, key) or "").strip() != wanted:
                    return False
            return True
    except Exception:
        return False
    return False


def _dedupe(rows: list[dict]) -> list[dict]:
    seen, out = set(), []
    for row in rows:
        token = (row.get("kind"), row.get("key"), row.get("line_no"))
        if token in seen:
            continue
        seen.add(token)
        out.append(row)
    return out


def field_applies(field: Mapping, item: Mapping) -> bool:
    """spec `when`: ช่องมีเฉพาะแถวที่ค่าช่อง key ไม่อยู่ใน not_in (ประเภทรถ เมื่อผู้ใช้ไม่ใช่พนักงาน 14/12/2026)"""
    when = field.get("when")
    if not when:
        return True
    return str(_item_value(item, when["key"]) or "").strip() not in (when.get("not_in") or [])


def missing_item_fields(items: list[Mapping], spec: Mapping, at_approve: bool = False) -> list[dict]:
    """ช่องบังคับของรายการที่ยังว่าง — ใช้ทั้งตอนเปิดใบ/แก้ใบ และซ้ำอีกครั้งในด่านอนุมัติ
    ช่อง new_claims_only ไม่เช็กที่ด่านอนุมัติ ใบที่เปิดก่อนเพิ่มช่องจึงอนุมัติต่อได้"""
    missing: list[dict] = []
    for field in spec.get("item_fields", []) or []:
        if not field.get("required") or (at_approve and field.get("new_claims_only")):
            continue
        key = field["key"]
        for index, item in enumerate(items, start=1):
            if field_applies(field, item) and not _item_filled(item, key):
                missing.append({"kind": "item_field", "key": key, "line_no": index,
                                "label": f"{field.get('label', key)} (แถวที่ {index})"})
    return missing


def future_dated_rows(items: list[Mapping], today: date) -> list[dict]:
    """แถวที่วันที่เป็นอนาคต — ใบชั่ง/ใบเสร็จของวันพรุ่งนี้ไม่มีจริง รับไว้ก็ไปพังด่านซ้ำกับใบสรุปรายเดือน"""
    out: list[dict] = []
    for index, item in enumerate(items, start=1):
        raw = item.get("event_date")
        if isinstance(raw, str):
            try:
                raw = date.fromisoformat(raw[:10])
            except ValueError:
                continue
        if isinstance(raw, date) and raw > today:
            out.append({"kind": "item_field", "key": "event_date", "line_no": index,
                        "label": f"วันที่เป็นอนาคต (แถวที่ {index})"})
    return out


def validate_claim(claim: Mapping, items: list[Mapping], spec: Mapping, stage: str,
                   attachments: Mapping[str, int]) -> dict:
    """คืน {"missing": [...], "warnings": [...]} — missing ไม่ว่าง = ห้ามผ่านด่านนี้"""
    missing: list[dict] = []
    labels = {a["key"]: a.get("label", a["key"]) for a in spec.get("attachments", []) or []}
    skip = {HOLDER_SLIP} if paid_in_cash(claim) else set()

    if stage == STAGE_APPROVE:
        # ไฟล์แนบที่ spec บอกว่าบังคับ
        for att in spec.get("attachments", []) or []:
            if att.get("required") and att["key"] not in skip and not attachments.get(att["key"]):
                missing.append({"kind": "attachment", "key": att["key"],
                                "label": att.get("label", att["key"])})
        # ช่องบังคับของรายการ
        missing.extend(missing_item_fields(items, spec, at_approve=True))

    # กฎเฉพาะของประเภท
    for rule in spec.get("rules", []) or []:
        if rule.get("at") != stage or not _rule_applies(rule.get("when", "always"), claim):
            continue
        field = rule.get("require_field")
        if field and not str(claim.get(field) or "").strip():
            missing.append({"kind": "field", "key": field, "label": _FIELD_LABELS.get(field, field)})
        att = rule.get("require_attachment")
        if att and att not in skip and not attachments.get(att):
            missing.append({"kind": "attachment", "key": att, "label": labels.get(att, att)})

    return {"missing": _dedupe(missing), "warnings": []}


def soft_keys_of(spec: Mapping) -> list[str]:
    """คีย์ด่านอ่อนตาม spec (ไม่นับ event_date ที่เป็นเงื่อนไขช่วงวัน) — ไม่ตั้งไว้ = เทียบด้วยรถ"""
    keys = ((spec.get("duplicate_check") or {}).get("soft") or {}).get("keys") or ["event_date", "truck"]
    return [k for k in keys if k != "event_date"] or ["truck"]


def _soft_key(item: Mapping, keys: list[str]) -> tuple | None:
    """คีย์เทียบด่านอ่อนของแถว · ทุกส่วนว่าง = ไม่มีคีย์ (รายการไม่มีรถ/ไม่มีคนขับ ห้ามจับคู่กันเองว่า 'ว่างเท่ากับว่าง')"""
    parts: list[str] = []
    for key in keys:
        if key == "truck":
            parts += [L.normalize_code(item.get("truck_code")), L.normalize_plate(item.get("truck_plate"))]
        elif key == "driver":
            parts.append(" ".join(str(item.get("driver_name") or "").split()).lower())
        else:
            parts.append(str(item.get(key) or "").strip().lower())
    return tuple(parts) if any(parts) else None


def _soft_message(keys: list[str], days: int) -> str:
    who = "คนขับคนนี้" if keys == ["driver"] else "รถคันนี้"
    return f"{who}มีรายการใน {days} วันที่ผ่านมา"


_SAME_ROW_FIELDS = ("event_date", "ref_no", "truck_code", "truck_plate", "tire_position", "remark",
                    "qty", "rate", "amount", "driver_name", "driver_role", "extra")


def _same_row_key(item: Mapping) -> tuple:
    def norm(value):
        if isinstance(value, str):
            return " ".join(value.split()).lower()
        if isinstance(value, Mapping):
            return repr(sorted(value.items()))
        if value is not None and not isinstance(value, (date, bool)):
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
        return value
    return tuple(norm(item.get(field)) for field in _SAME_ROW_FIELDS)


def split_duplicates(items: Iterable[Mapping], prior: Iterable[Mapping], spec: Mapping) -> dict:
    """เทียบรายการในใบนี้กับใบอื่น *และกับกันเอง* — ของจริงมีรถซ้ำในใบเดียวมาแล้ว"""
    cfg = spec.get("duplicate_check") or {}
    soft_days = int((cfg.get("soft") or {}).get("days", 7))
    keys = soft_keys_of(spec)
    # ด่านอ่อนเทียบแถวในใบเดียวกันด้วยไหม · ค่าทางด่วนหลายด่านในใบเดียวคือรถคันเดิมวันเดิม ตั้ง within_claim=false (8/12/2026)
    soft_within = (cfg.get("soft") or {}).get("within_claim", keys != ["driver"])
    hard_keys = (cfg.get("hard") or {}).get("keys")
    by_payee = L.hard_keys_by_payee(hard_keys)
    hard: list[dict] = []
    soft: list[dict] = []
    others = list(prior)
    pool = list(others)
    seen_rows: dict[tuple, int] = {}

    for index, item in enumerate(items, start=1):
        key = L.hard_dup_key(item, hard_keys)
        matched_hard = None
        if key is not None:
            # เลขบิลเทียบกับใบอื่นเท่านั้น — บิลใบเดียวมีหลายรายการ (ปะยาง + ยางใน) กรอกหลายแถวในใบเดียวได้ (16/12/2026)
            matched_hard = next((o for o in others if L.hard_dup_key(o, hard_keys) == key), None)
            if matched_hard is None and not by_payee:
                # ในใบเดียวกัน บล็อกเฉพาะแถวที่เหมือนกันทุกช่อง (กรอกเบิ้ล)
                row_key = _same_row_key(item)
                if row_key in seen_rows:
                    hard.append({"line_no": index, "form_id": None, "ref_no": item.get("ref_no"),
                                 "truck_code": item.get("truck_code"),
                                 "event_date": str(item.get("event_date") or ""),
                                 "payee_name": None, "amount": None,
                                 "message": f"แถวนี้ซ้ำกับแถวที่ {seen_rows[row_key]} ในใบนี้ทุกช่อง"})
                    pool.append(dict(item, form_id=item.get("form_id")))
                    continue
                seen_rows[row_key] = index
        if matched_hard is not None:
            if by_payee:
                message = "เลขที่บิลนี้ของผู้รับเงินรายนี้เบิกไปแล้ว"
            elif item.get("truck_code") or item.get("truck_plate"):
                message = "เลขอ้างอิงนี้ของรถคันนี้เบิกไปแล้ว"
            else:
                message = "เลขอ้างอิงนี้เบิกไปแล้ว"
            hard.append({"line_no": index, "form_id": matched_hard.get("form_id"),
                         "ref_no": item.get("ref_no"), "truck_code": item.get("truck_code"),
                         "event_date": str(matched_hard.get("event_date") or ""),
                         "payee_name": matched_hard.get("payee_name"), "amount": matched_hard.get("amount"),
                         "message": message})
        elif (mine := _soft_key(item, keys)) is not None:
            # ด่านอ่อนที่เทียบด้วยคน (ค่าเดินทาง) ดูเฉพาะใบอื่น — ค่าโดยสารกับค่าทางด่วนในใบเดียวคือคนเดียววันเดียว
            soft_pool = pool if soft_within else others
            for pos, other in enumerate(soft_pool):
                if _soft_key(other, keys) != mine:
                    continue
                if pos >= len(others) and key is not None and L.hard_dup_key(other, hard_keys) == key:
                    continue  # แถวบิลเดียวกันในใบนี้ = งานเดียวกัน ไม่ใช่รถคันเดิมเบิกซ้ำ
                here, there = item.get("event_date"), other.get("event_date")
                if here and there and abs((here - there).days) <= soft_days:
                    soft.append({"line_no": index, "form_id": other.get("form_id"),
                                 "event_date": str(there), "truck_code": item.get("truck_code"),
                                 "payee_name": other.get("payee_name"), "amount": other.get("amount"),
                                 "message": _soft_message(keys, soft_days)})
                    break
        pool.append(dict(item, form_id=item.get("form_id")))

    return {"hard": hard, "soft": soft}


PJR = "พจร."


def needs_debt_doc(items: list[Mapping], detail: Mapping | None) -> bool:
    """มี พจร. อยู่ในใบ (แถวใดแถวหนึ่ง หรือหัวใบของใบเดี่ยว) → ต้องมีเลขที่ใบรับสภาพหนี้ (ทุกประเภท)
    ใส่หลังโอนเงินได้ บังคับตอนส่งเคลียร์ ไม่ใช่ตอนอนุมัติ (ผู้ใช้สั่ง 29/10/2026)"""
    if any((item.get("driver_role") or "") == PJR for item in items):
        return True
    return isinstance(detail, Mapping) and (detail.get("driver_role") or "") == PJR
