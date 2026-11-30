"""ดึงใบ DD ใบเดียวจาก ATMS → atms.deposit_header + deposit_items (~10-20 วินาที)

ใช้กับหน้า /ap-tracking ของ mena-wms: ผู้ใช้ค้นเลข DD แล้วไม่เจอ → กด "ดึงใบนี้จาก ATMS"
ไม่ต้องรอรอบ light (~12 นาที, ทุก 4 ชม.) และไม่ยิง ATMS หลายพันครั้งเพื่อใบเดียว

  POST /pipeline/run/atms_dd_one  {"dd_code": "LBDD26111468"}  → env DD_CODE
  รันในเครื่อง:  DD_CODE=LBDD26111468 python3 scripts/atms_procurement/pipeline_atms_dd_one.py

ผลลง atms.procurement_runs (pipeline "atms_dd_one", dd_code, found, deposit_id, items)
หน้าเว็บอ่านแถวนี้เพื่อบอกผู้ใช้ว่า "ดึงแล้ว" หรือ "ATMS ก็ไม่มีใบนี้"

ทำไม found=False เกิดได้: ช่องค้นเลขที่ของ ATMS เป็นแบบ "ขึ้นต้นด้วย" และแสดงเฉพาะใบที่ยังอยู่
ใบที่ถูกลบหรือยังไม่ได้บันทึกรับจึงไม่ขึ้น (เคสจริง LBDD26111468 27/11/2026: ค้น LBDD2611146
ได้ …1460-1467 กับ …1469 แต่ไม่มี …1468) · เราเทียบเลขแบบตรงตัว ไม่เอาใบที่แค่ขึ้นต้นเหมือนกัน
"""
import os
import re
import sys
from datetime import datetime

from pymongo import MongoClient, UpdateOne

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pipeline_atms_procurement import (  # noqa: E402
    BASE, DEPOSIT_COLS, MONGO_URI, data_table, ensure_index, get_session, log,
    scrape_deposit_items, soup_of,
)

DD_RX = re.compile(r"^[A-Z]{2}DD\d{8}$")


def find_deposit(session, code):
    """หาหัวใบจากหน้า /inv/deposit/index ด้วยเลขที่ · คืน dict แบบเดียวกับ scrape_deposit หรือ None"""
    params = {"code": code, "purchase_order": "", "supplier": "", "supplier_ref_no": "",
              "user": "", "from_created_at": "", "to_created_at": "",
              "from_received_at": "", "to_received_at": "", "inventory_id": "",
              "submit": "ค้นหา", "order_by": "gm.code desc"}
    soup = soup_of(session, f"{BASE}/inv/deposit/index", params)
    table = soup.find("table", class_="defaultTable") or data_table(soup)
    if not table:
        return None
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all(["th", "td"])
        texts = [c.get_text(" ", strip=True) for c in cells]
        if len(texts) < len(DEPOSIT_COLS):
            continue
        row = dict(zip(DEPOSIT_COLS, texts))
        if row["deposit_code"] != code:
            continue
        dep = wid = poid = None
        for a in tr.find_all("a", href=True):
            m = re.search(r"/deposit/view/id/(\d+)", a["href"])
            dep = int(m.group(1)) if m else dep
            m = re.search(r"/withdraw/view/id/(\d+)", a["href"])
            wid = int(m.group(1)) if m else wid
            m = re.search(r"/purchase\.order/view/id/(\d+)", a["href"])
            poid = int(m.group(1)) if m else poid
        if dep:
            return {"deposit_id": dep, "withdraw_id": wid, "purchase_order_id": poid, **row}
    return None


def main():
    code = (os.getenv("DD_CODE") or "").strip().upper()
    if not DD_RX.match(code):
        log("DD_CODE ไม่ถูกรูปแบบ:", repr(code)); sys.exit(2)
    if not MONGO_URI:
        log("MONGODB_URI not set"); sys.exit(1)

    started = datetime.utcnow()
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10_000)
    db = client["atms"]
    result, err = {"found": False}, None
    try:
        s = get_session()
        row = find_deposit(s, code)
        if row:
            col = db["deposit_header"]
            ensure_index(col, "deposit_id", unique=True, background=True)
            # $set ไม่ใช่ replace — เหตุผลเดียวกับ scrape_deposit (ฟิลด์ยอดสุทธิมาจากหน้า detail)
            col.bulk_write([UpdateOne({"deposit_id": row["deposit_id"]}, {"$set": row}, upsert=True)])
            # force = ดึงรายการใหม่เสมอ ผู้ใช้กดเพราะอยากได้ข้อมูลล่าสุด
            items = scrape_deposit_items(s, [row["deposit_id"]], db, workers=1, force_ids={row["deposit_id"]})
            result = {"found": True, "deposit_id": row["deposit_id"], "items": items,
                      "received_at": row.get("received_at"), "supplier": row.get("supplier")}
        log(code, "found" if result["found"] else "ไม่พบใน ATMS", result)
    except Exception as e:
        err = str(e)
        log("ERROR:", err)

    finished = datetime.utcnow()
    db["procurement_runs"].insert_one({
        "pipeline": "atms_dd_one", "dd_code": code, "created_at": finished,
        "started_at": started, "finished_at": finished, **result,
        "ok": err is None, "error": err,
        "duration_sec": round((finished - started).total_seconds(), 1),
    })
    client.close()
    if err:
        sys.exit(1)


if __name__ == "__main__":
    main()
