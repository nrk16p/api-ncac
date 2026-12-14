-- เงินสดย่อย 14/12/2026 (feedback บัญชี): ค่าซ่อมฉุกเฉิน (REPAIR) ขอสำเนาบัตรประชาชนหน้างานไม่ได้
-- เพิ่มช่องหัวใบ "เลขบัตรประชาชนผู้รับเงิน" (payee_id_card, type id_card) ต่อจาก "ผู้รับเงิน" บังคับเมื่อผู้รับเงินเป็น บุคคล/ร้านเงินสด
-- ชื่อ-นามสกุล = ช่อง "จ่ายให้" เดิม · ค่าเก็บใน claim.detail.payee_id_card
-- เอากฎบังคับแนบสำเนาบัตร (require_attachment id_card) ออก — ยังแนบได้ถ้ามี (หมวด id_card required=false อยู่แล้ว)
-- ต้อง deploy FE ที่รู้จัก `when` ของหัวใบ + type id_card ก่อนรัน · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{header_fields}', (
      SELECT jsonb_agg(f ORDER BY ord, sub)
      FROM (
        SELECT f, ord, 0 AS sub FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        UNION ALL
        SELECT '{"key": "payee_id_card", "label": "เลขบัตรประชาชนผู้รับเงิน", "type": "id_card",
                 "required": true, "when": {"key": "payee_type", "not_in": ["", "นิติบุคคล"]}}'::jsonb, e.ord, 1
        FROM jsonb_array_elements(t.spec->'header_fields') WITH ORDINALITY AS e(f, ord)
        WHERE e.f->>'key' = 'payee_type'
      ) x)),
    updated_at = now(),
    updated_by = 'migration-2026-12-14f'
WHERE t.code = 'REPAIR'
  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'header_fields') f WHERE f->>'key' = 'payee_id_card');

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{rules}', COALESCE((
      SELECT jsonb_agg(r ORDER BY ord)
      FROM jsonb_array_elements(t.spec->'rules') WITH ORDINALITY AS e(r, ord)
      WHERE COALESCE(r->>'require_attachment', '') <> 'id_card'), '[]'::jsonb)),
    updated_at = now(),
    updated_by = 'migration-2026-12-14f'
WHERE t.code = 'REPAIR'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'rules') r WHERE r->>'require_attachment' = 'id_card');

COMMIT;

-- ตรวจหลังรัน:
-- SELECT f->>'key', f->>'label', f->'when' FROM fin_petty_expense_types, jsonb_array_elements(spec->'header_fields') f WHERE code = 'REPAIR';
-- SELECT r FROM fin_petty_expense_types, jsonb_array_elements(spec->'rules') r WHERE code = 'REPAIR';
