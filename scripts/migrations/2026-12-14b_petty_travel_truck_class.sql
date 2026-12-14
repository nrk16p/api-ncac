-- เงินสดย่อย 14/12/2026: ค่าเดินทาง (TRAVEL) รายการค่าเดินทาง เพิ่มช่อง "ประเภทรถ" ก่อน "รถที่เกี่ยวข้อง" (Bew สั่ง)
-- มี/บังคับเฉพาะแถวที่ ประเภทผู้ใช้ (driver_role) ไม่ใช่พนักงาน (`when`) · ค่าเก็บใน item.extra.truck_class
-- new_claims_only = ด่านอนุมัติไม่ตีใบที่เปิดก่อนวันนี้ · ต้อง deploy BE ที่รู้จัก when/new_claims_only ก่อนรัน · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{item_fields}', (
      SELECT jsonb_agg(f ORDER BY ord, sub)
      FROM (
        SELECT f, ord, 1 AS sub FROM jsonb_array_elements(t.spec->'item_fields') WITH ORDINALITY AS e(f, ord)
        UNION ALL
        SELECT '{"key": "truck_class", "label": "ประเภทรถ", "type": "select",
                 "options": ["Mixer L", "Mixer S", "Trailer", "Side curtain", "รถอาหารสัตว์", "รถตู้เย็น"],
                 "required": true, "new_claims_only": true,
                 "when": {"key": "driver_role", "not_in": ["", "พนักงาน"]}}'::jsonb, e.ord, 0
        FROM jsonb_array_elements(t.spec->'item_fields') WITH ORDINALITY AS e(f, ord)
        WHERE e.f->>'key' = 'truck'
      ) x)),
    updated_at = now(),
    updated_by = 'migration-2026-12-14b'
WHERE t.code = 'TRAVEL'
  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(t.spec->'item_fields') f WHERE f->>'key' = 'truck_class');

COMMIT;

-- ตรวจหลังรัน: SELECT f->>'key', f->>'label' FROM fin_petty_expense_types, jsonb_array_elements(spec->'item_fields') f WHERE code = 'TRAVEL';
