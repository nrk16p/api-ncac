-- เงินสดย่อย 8/12/2026: ค่าเดินทางคนขับ (TRAVEL) เพิ่มช่อง "เลขที่ใบเสร็จ" (ไม่บังคับ) เหมือนค่าทางด่วน (TOLL) (ผู้ใช้สั่ง)
-- วางก่อนช่อง rate (จำนวนเงิน) ที่หัวใบ · หน้าเปิดใบส่ง header.receipt_no → claim.receipt_no อยู่แล้ว
-- ประเภทอื่นไม่แตะ · ไม่ต้อง deploy โค้ด (BE/FE อ่านจาก spec) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(f ORDER BY ord, sub)
      FROM (
        SELECT f, ord, 1 AS sub FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        UNION ALL
        SELECT '{"key": "receipt_no", "label": "เลขที่ใบเสร็จ", "type": "text", "required": false}'::jsonb, e.ord, 0
        FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        WHERE e.f->>'key' = 'rate'
      ) x)),
    updated_at = now(),
    updated_by = 'migration-2026-12-08'
WHERE t.code = 'TRAVEL'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f WHERE f->>'key' = 'rate')
  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f WHERE f->>'key' = 'receipt_no');

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT f->>'key', f->>'label', f->>'required' FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f
--  WHERE code = 'TRAVEL';
