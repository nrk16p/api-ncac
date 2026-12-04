-- เงินสดย่อย 4/12/2026 (ผู้ใช้สั่ง): ช่อง พจส./พจร. → "ประเภทคนขับ" เพิ่ม ซีเนียร์ / พจส.สแปร์
--   ทุกประเภทที่มีช่อง driver_role (หัวใบหรือแถว) · ตัวเลือกเดิมคงไว้ (เช่น พนักงาน ถ้ามี)
--   ค่าเดินทาง (TRAVEL) ช่อง "เที่ยว" เพิ่ม "ขาไป-ขากลับ"
-- ต้อง deploy BE ก่อน (BE รับ ซีเนียร์ / พจส.สแปร์ ตั้งแต่ commit นี้) · รันซ้ำได้

BEGIN;

CREATE OR REPLACE FUNCTION pg_temp.petty_driver_types(fields jsonb, travel boolean) RETURNS jsonb AS $fn$
  SELECT jsonb_agg(
    CASE
      WHEN f->>'key' = 'driver_role' THEN
        jsonb_set(
          jsonb_set(f, '{options}', (
            SELECT jsonb_agg(o ORDER BY rank)
            FROM (SELECT o, MIN(CASE o #>> '{}' WHEN 'พจส.' THEN 1 WHEN 'พจร.' THEN 2 WHEN 'ซีเนียร์' THEN 3
                                                WHEN 'พจส.สแปร์' THEN 4 ELSE 10 + i END) AS rank
                  FROM jsonb_array_elements((f->'options') || '["ซีเนียร์", "พจส.สแปร์"]'::jsonb)
                       WITH ORDINALITY AS x(o, i)
                  GROUP BY o) opts)),
          '{label}', to_jsonb(CASE WHEN travel THEN 'ประเภทคนขับ (ถ้าผู้เดินทางเป็นคนขับ)' ELSE 'ประเภทคนขับ' END))
      WHEN travel AND f->>'key' = 'leg' AND NOT (f->'options') ? 'ขาไป-ขากลับ' THEN
        jsonb_set(f, '{options}', (f->'options') || '["ขาไป-ขากลับ"]'::jsonb)
      ELSE f END ORDER BY ord)
  FROM jsonb_array_elements(fields) WITH ORDINALITY AS e(f, ord)
$fn$ LANGUAGE sql;

UPDATE fin_petty_expense_types t
SET spec = t.spec
      || CASE WHEN jsonb_typeof(t.spec->'header_fields') = 'array'
              THEN jsonb_build_object('header_fields', pg_temp.petty_driver_types(t.spec->'header_fields', t.code = 'TRAVEL'))
              ELSE '{}'::jsonb END
      || CASE WHEN jsonb_typeof(t.spec->'item_fields') = 'array'
              THEN jsonb_build_object('item_fields', pg_temp.petty_driver_types(t.spec->'item_fields', t.code = 'TRAVEL'))
              ELSE '{}'::jsonb END,
    updated_at = now(),
    updated_by = 'migration-2026-12-04'
WHERE EXISTS (SELECT 1
              FROM jsonb_array_elements(COALESCE(t.spec->'header_fields', '[]') || COALESCE(t.spec->'item_fields', '[]')) f
              WHERE f->>'key' = 'driver_role' OR (t.code = 'TRAVEL' AND f->>'key' = 'leg'));

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT code, f FROM fin_petty_expense_types,
--   jsonb_array_elements(COALESCE(spec->'header_fields', '[]') || COALESCE(spec->'item_fields', '[]')) f
--  WHERE f->>'key' IN ('driver_role', 'leg');
