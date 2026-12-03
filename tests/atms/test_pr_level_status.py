"""สถานะรายระดับของ PR จากหน้า list ATMS — แยกใบที่ถูกตีกลับออกจากใบที่ยังรออนุมัติ

แถวทดสอบจำลองจากหน้าจริง 3/12/2026: LBPR26090276 (ตีกลับครบ 3 ระดับ) · LBPR26110628 (ระดับ 1 อนุมัติ
ระดับ 2 ตีกลับ ระดับ 3–4 รอ) · LBPR26120040 (รอทุกระดับ)
"""
import sys
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "atms_procurement"))
import pipeline_atms_procurement as P  # noqa: E402

OK = '<img src="/img/check-square.svg">'
NO = '<img src="/img/x-square-fill.svg">'


def td(html):
    return BeautifulSoup(f"<table><tr><td>{html}</td></tr></table>", "html.parser").td


def test_level_status_reads_icon_and_text():
    assert P.level_status(td(f"sutiwat.c 22/11/2026 12:18 {OK}")) == "approved"
    assert P.level_status(td(f"athiwat.l 15/09/2026 13:59 {NO}")) == "rejected"
    assert P.level_status(td("รอการอนุมัติ")) == "waiting"
    assert P.level_status(td("")) == "none"


def test_pr_status():
    assert P.pr_status(True, ["approved", "approved", "none", "none"]) == "approved"
    assert P.pr_status(False, ["rejected", "rejected", "rejected", "none"]) == "rejected"
    assert P.pr_status(False, ["approved", "rejected", "waiting", "waiting"]) == "rejected"
    assert P.pr_status(False, ["waiting", "waiting", "waiting", "none"]) == "pending"
    assert P.pr_status(None, ["approved", "waiting", "none", "none"]) == "pending"


def test_pr_window_is_three_months_back(monkeypatch):
    monkeypatch.delenv("ATMS_PR_MONTHS", raising=False)
    assert P.pr_from_date(datetime(2026, 12, 3)) == "01/09/2026"
    assert P.pr_from_date(datetime(2027, 2, 10)) == "01/11/2026"
    monkeypatch.setenv("ATMS_PR_MONTHS", "2")
    assert P.pr_from_date(datetime(2026, 12, 3)) == "01/10/2026"


class FakeCol:
    def __init__(self):
        self.ops = []

    def create_index(self, *a, **k):
        pass

    def bulk_write(self, ops, ordered=False):
        self.ops.extend(ops)

        class R:
            upserted_count = len(ops)
            modified_count = 0
        return R()


def test_scrape_list_stores_level_and_pr_status(monkeypatch):
    head = "".join(f"<th>{h}</th>" for h in ["ใบขอสั่งซื้อ (PR)", "is approved", "ผู้อนุมัติระดับที่ 1", "ผู้อนุมัติระดับที่ 2",
                                            "ผู้อนุมัติระดับที่ 3", "ผู้อนุมัติระดับที่ 4", ""])
    rows = [
        ("LBPR26090276", NO, f"athiwat.l 15/09/2026 13:59 {NO}", f"athiwat.l 15/09/2026 13:59 {NO}", f"athiwat.l 15/09/2026 13:59 {NO}", ""),
        ("LBPR26110628", NO, f"sutiwat.c 22/11/2026 12:18 {OK}", f"sutiwat.c 22/11/2026 12:18 {NO}", "รอการอนุมัติ", "รอการอนุมัติ"),
        ("LBPR26120040", NO, "รอการอนุมัติ", "รอการอนุมัติ", "รอการอนุมัติ", ""),
        ("LBPR26110001", OK, f"a 01/11/2026 {OK}", f"b 01/11/2026 {OK}", "", ""),
    ]
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "<td>แสดง</td></tr>" for r in rows)
    html = f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    monkeypatch.setattr(P, "soup_of", lambda s, url, params=None: BeautifulSoup(html if not (params or {}).get("page") else "", "html.parser"))
    monkeypatch.setattr(P, "ensure_index", lambda col, key: None)
    col = FakeCol()
    P._scrape_list(None, "u", {}, P.PR_KEY, {"purchase_requests": col}, "purchase_requests", approval=True)
    got = {op._filter[P.PR_KEY]: op._doc["$set"] for op in col.ops}
    assert got["LBPR26090276"]["pr_status"] == "rejected"
    assert got["LBPR26090276"]["level_status"] == ["rejected", "rejected", "rejected", "none"]
    assert got["LBPR26110628"]["pr_status"] == "rejected"
    assert got["LBPR26120040"]["pr_status"] == "pending"
    assert got["LBPR26110001"]["pr_status"] == "approved"
