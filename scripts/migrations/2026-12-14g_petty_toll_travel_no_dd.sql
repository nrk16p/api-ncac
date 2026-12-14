-- เงินสดย่อย 14/12/2026: ค่าทางด่วน (TOLL) + ค่าเดินทาง (TRAVEL) ไม่ต้องมี DD (Bew สั่ง)
-- เอากติกา "BEFORE_SUBMIT_TO_ACCOUNTING total >= 500 require dd_no" และใบพิมพ์ 'DD' ออกจาก spec สองประเภทนี้
-- ประเภทอื่นไม่แตะ · BE อ่านกติกาจาก spec · FE /new ซ่อนช่อง DD ตาม spec · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types
SET spec = jsonb_set(
      jsonb_set(spec, '{rules}',
        COALESCE((
          SELECT jsonb_agg(r)
          FROM jsonb_array_elements(spec->'rules') AS r
          WHERE NOT (r->>'require_field' = 'dd_no')
        ), '[]'::jsonb)),
      '{prints}',
      COALESCE((
        SELECT jsonb_agg(p)
        FROM jsonb_array_elements(spec->'prints') AS p
        WHERE p #>> '{}' <> 'DD'
      ), '[]'::jsonb)),
    updated_at = now(),
    updated_by = 'migration-2026-12-14g'
WHERE code IN ('TOLL', 'TRAVEL')
  AND (spec->'prints' ? 'DD'
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(spec->'rules') AS r WHERE r->>'require_field' = 'dd_no'));

COMMIT;

-- ตรวจหลังรัน: SELECT code, spec->'rules', spec->'prints' FROM fin_petty_expense_types WHERE code IN ('TOLL','TRAVEL');
