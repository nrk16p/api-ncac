-- เงินสดย่อย 7/12/2026: ค่าทางด่วน (TOLL) เพิ่มช่อง "เหตุที่ใช้" (บังคับ) เหมือนค่าเดินทางคนขับ (TRAVEL) (ผู้ใช้สั่ง)
-- ต่อท้ายช่อง route_to (ลงด่าน) ที่หัวใบ · ใบรวมรอบ/ใบสรุปอ่าน d.reason อยู่แล้ว
-- ประเภทอื่นไม่แตะ · ไม่ต้อง deploy โค้ด (BE/FE อ่านจาก spec) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(f ORDER BY ord, sub)
      FROM (
        SELECT f, ord, 0 AS sub FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        UNION ALL
        SELECT '{"key": "reason", "label": "เหตุที่ใช้", "type": "text", "required": true}'::jsonb, e.ord, 1
        FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        WHERE e.f->>'key' = 'route_to'
      ) x)),
    updated_at = now(),
    updated_by = 'migration-2026-12-07'
WHERE t.code = 'TOLL'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f WHERE f->>'key' = 'route_to')
  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f WHERE f->>'key' = 'reason');

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT f->>'key', f->>'label', f->>'required' FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f
--  WHERE code = 'TOLL';
