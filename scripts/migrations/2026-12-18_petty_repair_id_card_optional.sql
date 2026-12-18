-- เงินสดย่อย 18/12/2026: ค่าซ่อมฉุกเฉิน (REPAIR) หัวข้อ "จ่ายให้" — ปลด required ช่อง "เลขบัตรประชาชนผู้รับเงิน" (payee_id_card)
-- ยังกรอกได้ และถ้ากรอกยังตรวจหลักสุดท้ายเหมือนเดิม (FE thaiIdError) · ไม่ต้อง deploy โค้ด · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(CASE WHEN f->>'key' = 'payee_id_card' THEN f || '{"required": false}'::jsonb ELSE f END ORDER BY ord)
      FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord))),
    updated_at = now(),
    updated_by = 'migration-2026-12-18'
WHERE t.code = 'REPAIR'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f
              WHERE f->>'key' = 'payee_id_card' AND (f->>'required')::boolean);

COMMIT;

-- ตรวจหลังรัน:
-- SELECT f->>'key', f->>'required' FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f WHERE code = 'REPAIR';
