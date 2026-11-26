-- เงินสดย่อย 27/11/2026: ค่าทางด่วน (TOLL) และค่าเดินทาง (TRAVEL) เลือก "พนักงาน" ได้ นอกจาก พจส./พจร. (ผู้ใช้สั่ง)
-- เติม "พนักงาน" ใน options ของช่อง driver_role ที่หัวใบ + เปลี่ยนป้ายให้บอกว่ามีพนักงานด้วย
-- ประเภทอื่นไม่แตะ · ต้อง deploy BE ก่อน (BE รับค่า พนักงาน ตั้งแต่ commit นี้) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(
        CASE WHEN f->>'key' = 'driver_role' THEN
          jsonb_set(
            jsonb_set(f, '{options}', CASE WHEN (f->'options') ? 'พนักงาน' THEN f->'options'
                                           ELSE (f->'options') || '["พนักงาน"]'::jsonb END),
            '{label}', to_jsonb(CASE t.code WHEN 'TOLL' THEN 'พจส./พจร./พนักงาน'
                                            ELSE 'ผู้เดินทางเป็น พจส./พจร./พนักงาน (ถ้าใช่)' END))
        ELSE f END ORDER BY ord)
      FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord))),
    updated_at = now(),
    updated_by = 'migration-2026-11-27'
WHERE t.code IN ('TOLL', 'TRAVEL')
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f
              WHERE f->>'key' = 'driver_role' AND NOT (f->'options') ? 'พนักงาน');

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT code, f FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f
--  WHERE code IN ('TOLL','TRAVEL') AND f->>'key' = 'driver_role';
