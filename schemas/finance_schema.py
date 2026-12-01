from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class _Body(BaseModel):
    @field_validator("*", mode="before")
    @classmethod
    def _blank_to_none(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class AccountCreate(_Body):
    action_by: str
    acc_code: str = Field(max_length=20)
    acc_name: str = Field(max_length=255)
    acc_name_en: Optional[str] = Field(default=None, max_length=255)


class AccountUpdate(_Body):
    action_by: str
    acc_name: Optional[str] = Field(default=None, max_length=255)
    acc_name_en: Optional[str] = Field(default=None, max_length=255)
    is_active: Optional[bool] = None


class PayIn(_Body):
    action_by: str
    acc_code: Optional[str] = None
    payment_doc_no: Optional[str] = Field(default=None, max_length=50)
    purpose: Optional[str] = None
    amount_paid: Decimal = Field(max_digits=12, decimal_places=2)
    transfer_date: date
    clear_due_date: Optional[date] = None
    is_edit: bool = False


class VoucherIn(_Body):
    action_by: str
    voucher_no: Optional[str] = Field(default=None, max_length=50)
    voucher_date: date
    is_edit: bool = False


class ClearItemIn(_Body):
    expense_date: date
    vehicle: Optional[str] = Field(default=None, max_length=50)
    has_receipt: bool = True
    description: str = Field(max_length=255)
    amount_before_vat: Decimal = Field(max_digits=12, decimal_places=2)
    vat_amount: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)
    wht_amount: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)


class ClearIn(_Body):
    action_by: str
    clear_date: date
    # Ignored: the server computes amount_actual = sum of net_amount over items.
    amount_actual: Optional[Decimal] = Field(default=None, max_digits=12, decimal_places=2)
    # ไม่ใส่ min_length: ถ้า Pydantic ดักเอง ผู้ใช้จะเห็นข้อความอังกฤษ
    # ปล่อยให้ check_clear_items เป็นคนบอกด้วยข้อความไทย (UAT 19/10/2026)
    items: list[ClearItemIn]
    clear_doc_no: Optional[str] = Field(default=None, max_length=100)
    settle_date: Optional[date] = None
    remark: Optional[str] = None


class OverdueRemindIn(_Body):
    action_by: str
    form_ids: Optional[List[str]] = None


class SendBackIn(_Body):
    action_by: str
    review_remark: str
    expected_clear_submitted_at: Optional[datetime] = None


class RejectVoucherIn(_Body):
    action_by: str
    remark: str


class ReturnIn(_Body):
    """ตีกลับให้ผู้เบิกแก้ไข (v3 §6). remark is optional here so a blank one reaches check_return's Thai 400."""
    action_by: str
    remark: Optional[str] = Field(default=None, max_length=1000)


class CancelIn(_Body):
    """ตีกลับแบบยกเลิก: same shape as ReturnIn; a blank remark reaches check_cancel's Thai 400."""
    action_by: str
    remark: Optional[str] = Field(default=None, max_length=1000)


class WithdrawIn(_Body):
    """ผู้เบิกดึงใบกลับมาแก้เอง (01/12/2026): เหตุผลไม่บังคับ"""
    action_by: str
    remark: Optional[str] = Field(default=None, max_length=1000)


class ApproverReturnIn(_Body):
    """ผู้อนุมัติตีกลับให้ผู้เบิกแก้ (01/12/2026): remark optional here so a blank one reaches the Thai 400."""
    action_by: str
    remark: Optional[str] = Field(default=None, max_length=1000)


class ResubmitIn(_Body):
    action_by: str


class ConfirmIn(_Body):
    action_by: str
    clear_doc_no: Optional[str] = Field(default=None, max_length=100)
    original_received_date: Optional[date] = None  # ติ๊กรับเอกสารตัวจริงแล้ว + วันที่รับ
    settle_date: Optional[date] = None
    expected_clear_submitted_at: Optional[datetime] = None


class ExtraProofIn(_Body):
    """การเงินแนบหลักฐานโอนเงินเพิ่ม (เบิกเพิ่ม) หลังบัญชีปิดรายการ → ปิดแล้ว (ผู้ใช้สั่ง 17/11/2026)"""
    action_by: str
    settle_date: Optional[date] = None
    file_names: list[str] = Field(default_factory=list, max_length=20)
    remark: Optional[str] = Field(default=None, max_length=500)


class DocNumbersIn(_Body):
    """การเงินแก้เลขเอกสารที่กรอกผิด (26/10/2026): ส่งเฉพาะช่องที่จะแก้ · เหตุผลไม่บังคับ"""
    action_by: str
    voucher_no: Optional[str] = Field(default=None, max_length=50)
    payment_doc_no: Optional[str] = Field(default=None, max_length=50)
    clear_doc_no: Optional[str] = Field(default=None, max_length=100)
    remark: Optional[str] = Field(default=None, max_length=1000)


class UseDateIn(_Body):
    """บัญชีแก้วันที่ใช้เงินตอนรอตั้งเบิก (12/11/2026) · เหตุผลไม่บังคับ"""
    action_by: str
    use_date: date
    remark: Optional[str] = Field(default=None, max_length=1000)


class ClearApproveIn(_Body):
    action_by: str
    remark: Optional[str] = Field(default=None, max_length=500)


class ClearRejectIn(_Body):
    action_by: str
    review_remark: Optional[str] = Field(default=None, max_length=500)  # ว่าง -> 400 ผ่าน check_reject


class PayeeAccountCreate(_Body):
    employee_id: str = Field(max_length=50)
    account_no: str = Field(max_length=20)
    account_name: str = Field(max_length=150)
    action_by: str


class PayeeAccountUpdate(_Body):
    account_no: Optional[str] = Field(default=None, max_length=20)
    account_name: Optional[str] = Field(default=None, max_length=150)
    status: Optional[str] = Field(default=None, max_length=10)
    action_by: str


class PayeeRequestCreate(_Body):
    employee_id: str = Field(max_length=50)
    account_no: str = Field(max_length=20)
    account_name: str = Field(max_length=150)
    remark: Optional[str] = Field(default=None, max_length=500)
    app_origin: Optional[str] = Field(default=None, max_length=200)


class PayeeActionIn(_Body):
    action_by: str


class PayeeRejectIn(_Body):
    action_by: str
    review_remark: Optional[str] = Field(default=None, max_length=500)  # blank -> 400 via check_reject_remark
