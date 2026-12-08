-- เงินสดย่อย 8/12/2026: ค่าทางด่วน (TOLL) และค่าเดินทางคนขับ (TRAVEL) กรอกได้หลายแถวในใบเดียว แบบค่าใช้จ่ายทั่วไป (Bew อนุมัติ)
-- หัวใบเหลือ: จ่ายให้ + วิธีจ่าย + ผู้รับเงิน · ที่เหลือย้ายไปต่อแถว (item_fields) รวมแผนกผู้ขอของค่าเดินทาง (Bew 8/12/2026)
-- ลำดับช่องต่อแถวตามฟอร์มเดิม (Bew 8/12/2026) · ช่องรถ show = อยู่ตามลำดับ spec ไม่ขึ้นก่อน
-- ค่าเดินทาง: ช่อง "ค่าทางด่วน (ถ้ามี)" อยู่ต่อแถว — FE แตกเป็นแถว "ค่าทางด่วน" ตอนส่งเหมือนเดิม (Bew 8/12/2026)
-- ค่าทางด่วน: ด่านอ่อน "รถคันนี้ใน 7 วัน" ไม่เทียบแถวในใบเดียวกัน (soft.within_claim=false)
-- !! รันหลัง deploy BE (คอลัมน์ extra) และ FE ใหม่ขึ้นแล้วเท่านั้น — รันก่อน หน้าเปิดใบเก่าจะส่งแถวไม่มีเส้นทาง แล้ว BE ตีกลับ
-- spec เดิมเก็บไว้ที่ fin_petty_expense_types_bak_20261208 (ถอยดูท้ายไฟล์) · รันซ้ำได้ (ไม่ทับ backup)

BEGIN;

CREATE TABLE IF NOT EXISTS fin_petty_expense_types_bak_20261208 AS
  SELECT code, spec, now() AS backed_up_at FROM fin_petty_expense_types WHERE code IN ('TOLL', 'TRAVEL');

UPDATE fin_petty_expense_types
SET spec = spec || jsonb_build_object(
      'item_based', true,
      'item_label', 'รายการค่าทางด่วน',
      'header_fields', '[
        {"key": "period_from", "auto": "min(item.event_date)", "type": "date", "label": "ตั้งแต่วันที่", "required": true},
        {"key": "period_to", "auto": "max(item.event_date)", "type": "date", "label": "ถึงวันที่", "required": true},
        {"key": "payee_name", "type": "employee", "label": "ผู้สำรองจ่าย", "required": true},
        {"key": "payment_method", "type": "select", "label": "วิธีจ่าย", "options": ["โอนเงิน", "เงินสด"], "required": true},
        {"key": "payee_type", "type": "select", "label": "ผู้รับเงิน", "options": ["นิติบุคคล", "บุคคล/ร้านเงินสด"], "required": true}
      ]'::jsonb,
      'item_fields', '[
        {"key": "event_date", "type": "date", "label": "วันที่ใช้ทาง", "required": true},
        {"key": "truck", "type": "truck", "label": "รถ", "search": ["code", "plate"], "required": true, "show": true},
        {"key": "driver_role", "type": "select", "label": "ประเภทคนขับ", "default": "พจส.", "options": ["พจส.", "พจร.", "ซีเนียร์", "พจส.สแปร์", "พนักงาน"], "required": true},
        {"key": "driver_name", "type": "text", "label": "ชื่อ พจส./พจร.", "required": true},
        {"key": "route_from", "type": "text", "label": "ขึ้นด่าน", "required": true},
        {"key": "route_to", "type": "text", "label": "ลงด่าน", "required": true},
        {"key": "reason", "type": "text", "label": "เหตุที่ใช้", "required": true},
        {"key": "ref_no", "type": "text", "label": "เลขที่ใบเสร็จ", "required": false},
        {"key": "rate", "type": "money", "label": "จำนวนเงิน", "required": true}
      ]'::jsonb)
    || jsonb_build_object('duplicate_check', jsonb_set(spec->'duplicate_check', '{soft,within_claim}', 'false'::jsonb)),
    updated_at = now(),
    updated_by = 'migration-2026-12-08c'
WHERE code = 'TOLL';

UPDATE fin_petty_expense_types
SET spec = spec || jsonb_build_object(
      'item_based', true,
      'item_label', 'รายการค่าเดินทาง',
      'header_fields', '[
        {"key": "period_from", "auto": "min(item.event_date)", "type": "date", "label": "ตั้งแต่วันที่", "required": true},
        {"key": "period_to", "auto": "max(item.event_date)", "type": "date", "label": "ถึงวันที่", "required": true},
        {"key": "payee_name", "type": "employee", "label": "ผู้เดินทาง (สำรองจ่าย)", "required": true},
        {"key": "payment_method", "type": "select", "label": "วิธีจ่าย", "options": ["โอนเงิน", "เงินสด"], "required": true},
        {"key": "payee_type", "type": "select", "label": "ผู้รับเงิน", "options": ["นิติบุคคล", "บุคคล/ร้านเงินสด"], "required": true}
      ]'::jsonb,
      'item_fields', '[
        {"key": "event_date", "type": "date", "label": "วันที่เดินทาง", "required": true},
        {"key": "driver_role", "type": "select", "label": "ประเภทผู้ใช้", "options": ["พจส.", "พจร.", "ซีเนียร์", "พจส.สแปร์", "พนักงาน"], "required": false},
        {"key": "dept", "type": "select", "label": "แผนกผู้ขอ", "options": ["จัดส่ง", "ยานยนต์", "จป.", "HR", "บัญชี", "จัดซื้อ", "เชื้อเพลิง"], "required": true},
        {"key": "service", "type": "select", "label": "บริการ", "options": ["Grab", "Taxi", "รถตู้", "วินมอเตอร์ไซค์", "รถเมล์", "ค่าเชื้อเพลิง+สึกหรอ"], "required": true},
        {"key": "leg", "type": "select", "label": "เที่ยว", "options": ["ขาไป", "ขากลับ", "ขาไป-ขากลับ"], "required": true},
        {"key": "route_from", "type": "text", "label": "จาก", "required": true},
        {"key": "route_to", "type": "text", "label": "ไป", "required": true},
        {"key": "reason", "type": "text", "label": "เหตุที่ใช้", "required": true},
        {"key": "ref_no", "type": "text", "label": "Trip Code / รหัสการเดินทาง", "required": false},
        {"key": "truck", "type": "truck", "label": "รถที่เกี่ยวข้อง", "search": ["code", "plate"], "required": false, "show": true},
        {"key": "receipt_no", "type": "text", "label": "เลขที่ใบเสร็จ", "required": false},
        {"key": "rate", "type": "money", "label": "จำนวนเงิน", "required": true},
        {"key": "toll_amount", "type": "money", "label": "ค่าทางด่วน (ถ้ามี รวมในใบเดียว)", "required": false}
      ]'::jsonb),
    updated_at = now(),
    updated_by = 'migration-2026-12-08c'
WHERE code = 'TRAVEL';

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT code, spec->>'item_based', jsonb_array_length(spec->'item_fields'), jsonb_array_length(spec->'header_fields')
--   FROM fin_petty_expense_types WHERE code IN ('TOLL', 'TRAVEL');

-- ถอย (กลับเป็นกรอกหัวใบ 1 ใบ = 1 เที่ยว) — ใบที่เปิดแบบหลายแถวไปแล้วยังอ่าน/พิมพ์ได้ เพราะ FE อ่าน item.extra เสมอ:
-- BEGIN;
-- UPDATE fin_petty_expense_types t SET spec = b.spec, updated_at = now(), updated_by = 'migration-2026-12-08c-down'
--   FROM fin_petty_expense_types_bak_20261208 b WHERE b.code = t.code;
-- COMMIT;
