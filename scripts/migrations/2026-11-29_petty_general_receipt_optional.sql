-- เงินสดย่อย 29/11/2026: ค่าใช้จ่ายทั่วไป (GENERAL) ไม่บังคับแนบรูปบิล/ใบเสร็จ (UAT "ไม่บังคับอัพรูปถ่าย" ผู้ใช้สั่ง "ทำเลย")
-- 1) ช่องแนบ receipt เป็นไม่บังคับ (ตอนเปิดใบ)  2) เอากติกา "always require_attachment receipt BEFORE_APPROVE" ออก (ตอนอนุมัติจ่าย)
-- หลักฐานการโอน ใบรับรองแทนใบเสร็จ (กรณีบิลสำเนา) และประเภทอื่นไม่แตะ · บิลตัวจริงยังส่งไปกับใบปะหน้าเหมือนเดิม
-- ไม่ต้อง deploy โค้ด (BE/FE อ่านจาก spec) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(
      jsonb_set(t.spec, '{attachments}', (
        SELECT jsonb_agg(CASE WHEN a->>'key' = 'receipt' THEN jsonb_set(a, '{required}', 'false'::jsonb) ELSE a END ORDER BY ord)
        FROM jsonb_array_elements(t.spec->'attachments') WITH ORDINALITY AS e(a, ord))),
      '{rules}', COALESCE((
        SELECT jsonb_agg(r ORDER BY ord)
        FROM jsonb_array_elements(t.spec->'rules') WITH ORDINALITY AS e(r, ord)
        WHERE NOT (r->>'require_attachment' = 'receipt' AND r->>'when' = 'always')), '[]'::jsonb)),
    updated_at = now(),
    updated_by = 'migration-2026-11-29'
WHERE t.code = 'GENERAL'
  AND (EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'attachments') a
               WHERE a->>'key' = 'receipt' AND (a->>'required')::boolean)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'rules') r
                  WHERE r->>'require_attachment' = 'receipt' AND r->>'when' = 'always'));

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT spec->'attachments', spec->'rules' FROM fin_petty_expense_types WHERE code = 'GENERAL';
