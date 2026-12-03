-- เงินสดย่อย 3/12/2026: ค่าเดินทางคนขับ (TRAVEL) เพิ่มช่อง "วิธีจ่าย" และ "ผู้รับเงิน" ให้เลือกเหมือนค่าซ่อม/ค่าใช้จ่ายทั่วไป (ผู้ใช้สั่ง)
-- ต่อท้ายช่อง payee_name ที่หัวใบ · เลือกเงินสด = ไม่บังคับบัญชีผู้รับเงินและสลิปโอน (FE payeeBankRequired / BE petty_validate.paid_in_cash)
-- ไม่เพิ่มกติกาบัตรประชาชน · ประเภทอื่นไม่แตะ · ไม่ต้อง deploy โค้ด (BE/FE อ่านจาก spec) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(f ORDER BY ord, sub)
      FROM (
        SELECT f, ord, 0 AS sub FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        UNION ALL
        SELECT n.f, e.ord, n.sub
        FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord),
             (VALUES
               ('{"key": "payment_method", "label": "วิธีจ่าย", "type": "select", "options": ["โอนเงิน", "เงินสด"], "required": true}'::jsonb, 1),
               ('{"key": "payee_type", "label": "ผู้รับเงิน", "type": "select", "options": ["นิติบุคคล", "บุคคล/ร้านเงินสด"], "required": true}'::jsonb, 2)
             ) AS n(f, sub)
        WHERE e.f->>'key' = 'payee_name'
      ) x)),
    updated_at = now(),
    updated_by = 'migration-2026-12-03'
WHERE t.code = 'TRAVEL'
  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f
                  WHERE f->>'key' IN ('payment_method', 'payee_type'));

COMMIT;

-- ตรวจหลังรัน (อ่านอย่างเดียว):
-- SELECT f->>'key', f->>'label' FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f
--  WHERE code = 'TRAVEL';
