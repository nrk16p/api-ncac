-- เงินสดย่อย 14/12/2026: ค่าเดินทาง ประเภทรถ ตัวเลือก "Side curtain" → "รถตู้ผ้าใบ" (Bew สั่ง) · แถวที่เลือกไปแล้วเปลี่ยนตาม · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types t
SET spec = jsonb_set(t.spec, '{item_fields}', (
      SELECT jsonb_agg(CASE WHEN f->>'key' = 'truck_class'
                            THEN jsonb_set(f, '{options}', (SELECT jsonb_agg(CASE WHEN o = 'Side curtain' THEN 'รถตู้ผ้าใบ' ELSE o END ORDER BY n)
                                                            FROM jsonb_array_elements_text(f->'options') WITH ORDINALITY AS x(o, n)))
                            ELSE f END ORDER BY ord)
      FROM jsonb_array_elements(t.spec->'item_fields') WITH ORDINALITY AS e(f, ord))),
    updated_at = now(),
    updated_by = 'migration-2026-12-14c'
WHERE t.code = 'TRAVEL';

UPDATE fin_petty_claim_items
SET extra = jsonb_set(extra, '{truck_class}', '"รถตู้ผ้าใบ"')
WHERE extra->>'truck_class' = 'Side curtain';

COMMIT;
