"""ค้นรถจาก atms.truck_master_monthly

ชื่อฟิลด์จริง (ดูจาก Mongo 2026-10-13): truck_no เช่น "TH1093" · plate เช่น "สบ.71-1325" ·
customer เช่น "Scco S" / "Cpac L" (L = โม่ใหญ่, S = โม่เล็ก) · month_year เป็น "M-YY" ปี พ.ศ. สองหลัก
รถหนึ่งคันมีหลายแถว (เดือนละแถว) — ต้องยุบเหลือแถวล่าสุด
"""
import pytest

from services.finance import petty_master


class _FakeCursor(list):
    def limit(self, _n): return self
    def max_time_ms(self, _n): return self


class _FakeColl:
    def __init__(self, rows): self.rows, self.last_filter, self.last_projection = rows, None, None
    def find(self, flt, proj=None):
        self.last_filter, self.last_projection = flt, proj
        return _FakeCursor(self.rows)


def _patch(monkeypatch, rows):
    coll = _FakeColl(rows)
    monkeypatch.setattr(petty_master, "_collection", lambda: coll)
    return coll


TH1093 = {"truck_no": "TH1093", "plate": "สบ.71-1325", "customer": "Scco S", "month_year": "9-68"}


def test_finds_by_truck_number(monkeypatch):
    _patch(monkeypatch, [TH1093])
    found = petty_master.search_trucks("1093")
    assert found == [{"truck_code": "TH1093", "truck_plate": "สบ.71-1325", "truck_type": "โม่เล็ก"}]


def test_large_mixer_from_customer_suffix_l(monkeypatch):
    _patch(monkeypatch, [{**TH1093, "truck_no": "TH0161", "customer": "Cpac L"}])
    assert petty_master.search_trucks("0161")[0]["truck_type"] == "โม่ใหญ่"


def test_unknown_customer_leaves_type_blank(monkeypatch):
    _patch(monkeypatch, [{**TH1093, "customer": "Trailer"}])
    assert petty_master.search_trucks("1093")[0]["truck_type"] == ""


def test_query_searches_both_real_fields(monkeypatch):
    coll = _patch(monkeypatch, [])
    petty_master.search_trucks("4285")
    pattern = petty_master.search_pattern("4285")
    assert coll.last_filter == {"$or": [{"truck_no": {"$regex": pattern, "$options": "i"}},
                                        {"plate": {"$regex": pattern, "$options": "i"}}]}


class TestAnyPartOfCodeOrPlate:
    """ผู้ใช้สั่ง 30/10: ค้นแบบ autocomplete พิมพ์ส่วนไหนของเบอร์รถหรือทะเบียนก็เจอ
    ทะเบียนจริงมีจุด/ขีด ("สบ.71-1325") คนพิมพ์มักไม่ใส่ — ตัวคั่นต้องไม่ทำให้หาไม่เจอ"""

    import re as _re

    def _hit(self, query, text):
        return self._re.search(petty_master.search_pattern(query), text, self._re.I) is not None

    def test_digits_without_separators_find_a_dashed_plate(self):
        assert self._hit("711325", "สบ.71-1325")

    def test_province_and_number_without_the_dot(self):
        assert self._hit("สบ71", "สบ.71-1325")

    def test_any_middle_part_of_the_code(self):
        assert self._hit("109", "TH1093") and self._hit("th10", "TH1093")

    def test_typed_separators_are_optional_too(self):
        assert self._hit("71 1325", "สบ.71-1325") and self._hit("71-13", "สบ.711325")

    def test_regex_characters_are_taken_literally(self):
        assert not self._hit("7.*", "สบ.71-1325")
        assert petty_master.search_pattern("(1") == "\\(" + petty_master.SEPARATORS + "1"

    def test_closest_matches_come_first(self, monkeypatch):
        _patch(monkeypatch, [
            {**TH1093, "truck_no": "TH2109", "plate": "สบ.70-0001"},   # 109 อยู่กลางเบอร์รถ
            {**TH1093, "truck_no": "TH5555", "plate": "สบ.71-1090"},   # 109 อยู่ในทะเบียน
            {**TH1093, "truck_no": "109", "plate": "สบ.72-2222"},      # เบอร์รถตรงเป๊ะ
            {**TH1093, "truck_no": "TH1093", "plate": "สบ.71-1325"},   # เบอร์รถขึ้นต้น/ลงท้ายด้วยเลขที่พิมพ์
        ])
        codes = [t["truck_code"] for t in petty_master.search_trucks("109")]
        assert codes[0] == "109"
        assert codes.index("TH1093") < codes.index("TH5555")
        assert codes.index("TH2109") < codes.index("TH5555")

    def test_match_rank_is_none_when_nothing_matches(self):
        assert petty_master.match_rank("999", "TH1093", "สบ.71-1325") is None


def test_projection_uses_the_real_field_names(monkeypatch):
    coll = _patch(monkeypatch, [])
    petty_master.search_trucks("1093")
    assert set(coll.last_projection) >= {"truck_no", "plate", "customer", "month_year"}


def test_one_row_per_truck_and_the_newest_month_wins(monkeypatch):
    # เดือน "12-67" ต้องแพ้ "1-68" แม้เรียงตัวอักษรจะกลับกัน
    _patch(monkeypatch, [{**TH1093, "month_year": "12-67", "plate": "เก่า"},
                         {**TH1093, "month_year": "1-68", "plate": "ใหม่"},
                         {**TH1093, "month_year": "9-67", "plate": "เก่ากว่า"}])
    found = petty_master.search_trucks("1093")
    assert len(found) == 1 and found[0]["truck_plate"] == "ใหม่"


def test_short_query_does_not_hit_mongo(monkeypatch):
    coll = _patch(monkeypatch, [TH1093])
    assert petty_master.search_trucks("1") == [] and coll.last_filter is None


def test_mongo_failure_returns_empty(monkeypatch):
    def boom(): raise RuntimeError("down")
    monkeypatch.setattr(petty_master, "_collection", boom)
    assert petty_master.search_trucks("1093") == []


def test_truck_by_code_matches_exactly(monkeypatch):
    _patch(monkeypatch, [TH1093, {**TH1093, "truck_no": "TH10930"}])
    assert petty_master.truck_by_code("TH1093")["truck_plate"] == "สบ.71-1325"


def test_fleet_freshness_guard_16_11_2026():
    """ฟลีทเก่ากว่า 7 วันจากวันทำรายการ = ไม่รู้ (กันใช้ข้อมูลค้างตอน pipeline ไม่อัปเดต)"""
    from datetime import datetime
    from services.finance.petty_master import is_fresh
    assert is_fresh(datetime(2026, 11, 13), "2026-11-13")
    assert is_fresh(datetime(2026, 11, 6), "2026-11-13")
    assert not is_fresh(datetime(2026, 11, 5), "2026-11-13")
    assert not is_fresh(None, "2026-11-13")
    assert is_fresh("2026-11-10", "2026-11-13")


def test_driver_role_from_daily_status_25_11_2026():
    from services.finance.petty_master import driver_role
    assert driver_role("พจส") == "พจส."
    assert driver_role("พจส.สแปร์") == "พจส.สแปร์"  # 4/12/2026 เป็นตัวเลือกของประเภทคนขับแล้ว
    assert driver_role("พจน") == "พจร."  # พจน = รถร่วมนอก นับเป็น พจร.
    assert driver_role("พจร") == "พจร."
    assert driver_role("สนง") == ""
    assert driver_role(None) == ""


class TestVehiclemasterFallback:
    """4/12/2026: สบ.73-3511 (T-0272 หางใหม่) หาไม่เจอ — truck_master_monthly ค้างที่ 2026-05
    ต้องเติมรถจาก atms.vehiclemaster (ฟิลด์ภาษาไทย, ค่าว่างเป็น "nan")"""

    VM = {"เลขรถ": "T-0272", "ทะเบียน": "สบ.73-3511", "โปรเจค": "Trailer ตู้คอนเทนเนอร์"}

    def _patch_vm(self, monkeypatch, rows):
        coll = _FakeColl(rows)
        monkeypatch.setattr(petty_master, "_vm_collection", lambda: coll)
        return coll

    def test_truck_missing_from_monthly_master_is_found(self, monkeypatch):
        _patch(monkeypatch, [])
        self._patch_vm(monkeypatch, [self.VM])
        assert petty_master.search_trucks("733511") == [
            {"truck_code": "T-0272", "truck_plate": "สบ.73-3511", "truck_type": ""}]

    def test_monthly_master_row_wins_for_the_same_code(self, monkeypatch):
        _patch(monkeypatch, [TH1093])
        self._patch_vm(monkeypatch, [{"เลขรถ": "TH1093", "ทะเบียน": "อื่น", "โปรเจค": "x"}])
        assert petty_master.search_trucks("1093") == [
            {"truck_code": "TH1093", "truck_plate": "สบ.71-1325", "truck_type": "โม่เล็ก"}]

    def test_rows_without_a_truck_code_are_skipped(self, monkeypatch):
        _patch(monkeypatch, [])
        self._patch_vm(monkeypatch, [{"เลขรถ": "nan", "ทะเบียน": "สบ.70-4515", "โปรเจค": "nan"}])
        assert petty_master.search_trucks("704515") == []

    def test_office_car_without_code_uses_its_plate(self, monkeypatch):
        _patch(monkeypatch, [])
        self._patch_vm(monkeypatch, [{"เลขรถ": "nan", "ทะเบียน": "บร 8750", "โปรเจค": "รถสำนักงาน"}])
        assert petty_master.search_trucks("8750") == [
            {"truck_code": "บร 8750", "truck_plate": "บร 8750", "truck_type": ""}]

    def test_searches_thai_fields_with_same_pattern(self, monkeypatch):
        _patch(monkeypatch, [])
        vm = self._patch_vm(monkeypatch, [])
        petty_master.search_trucks("3511")
        pattern = {"$regex": petty_master.search_pattern("3511"), "$options": "i"}
        assert vm.last_filter == {"$or": [{"เลขรถ": pattern}, {"ทะเบียน": pattern}]}

    def test_vehiclemaster_failure_keeps_monthly_results(self, monkeypatch):
        _patch(monkeypatch, [TH1093])
        def boom(): raise RuntimeError("down")
        monkeypatch.setattr(petty_master, "_vm_collection", boom)
        assert [t["truck_code"] for t in petty_master.search_trucks("1093")] == ["TH1093"]
