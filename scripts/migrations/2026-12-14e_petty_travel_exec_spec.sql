-- เงินสดย่อย 14/12/2026 (Bew): เปิดขั้นผู้บริหารให้ค่าเดินทาง (TRAVEL) ยอดรวมทั้งใบ ≥ 1,000
-- รันหลัง deploy BE (2026-12-14d + petty_exec) และ FE แล้วเท่านั้น · รันซ้ำได้
-- ปิด: UPDATE fin_petty_expense_types SET spec = spec - 'exec_approval' WHERE code = 'TRAVEL';

BEGIN;
UPDATE fin_petty_expense_types
SET spec = spec || '{"exec_approval": {"min_amount": 1000}}'::jsonb,
    updated_at = now(),
    updated_by = 'migration-2026-12-14e'
WHERE code = 'TRAVEL';
COMMIT;
