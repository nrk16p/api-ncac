-- ทะเบียนรถในใบเงินสดย่อยรับได้ 40 ตัวอักษร (เดิม 20)
-- รถหัวลากเก็บทะเบียนหัว-หางรวมกัน เช่น "สบ.70-6789-สบ.70-5529" ยาว 21 ตัว ใบยางเปิดไม่ได้ (UAT 1/12/2026)
-- ขยาย varchar อย่างเดียว Postgres ไม่เขียนตารางใหม่ ไม่สร้าง index ใหม่ รันได้ทันที
-- รันไฟล์นี้บน prod ก่อน push backend ที่รับ 40 ตัว

ALTER TABLE fin_petty_claim_items ALTER COLUMN truck_plate TYPE varchar(40);

-- ตรวจ: ต้องได้ 40
SELECT character_maximum_length FROM information_schema.columns
WHERE table_name = 'fin_petty_claim_items' AND column_name = 'truck_plate';
