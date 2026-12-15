"""
ปิดเคส NC ที่ข้อมูลครบแล้วแต่ยังค้าง Pending (เกิดก่อนย้ายการปิดเคสมาไว้ backend — services/nc_case_closing.py)

    python -m scripts.migrations.close_complete_nc_cases           # dry-run แสดงรายการ
    python -m scripts.migrations.close_complete_nc_cases --apply   # เปลี่ยนเป็น Completed จริง
"""
import sys

from database import SessionLocal
from models import CaseReport
from services.nc_case_closing import CLOSED_STATUS, nc_case_is_complete


def main(apply: bool):
    db = SessionLocal()
    try:
        pending = db.query(CaseReport).filter(CaseReport.casestatus == "Pending").all()
        targets = [c for c in pending if nc_case_is_complete(c)]
        for c in targets:
            print(c.document_no)
        print(f"{len(targets)} / {len(pending)} Pending cases are complete")
        if apply and targets:
            for c in targets:
                c.casestatus = CLOSED_STATUS
            db.commit()
            print(f"updated {len(targets)} -> {CLOSED_STATUS}")
    finally:
        db.close()


if __name__ == "__main__":
    main("--apply" in sys.argv)
