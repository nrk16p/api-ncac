from datetime import date
from types import SimpleNamespace as NS

from services.nc_case_closing import auto_close_nc_case, nc_case_is_complete


def _case(**overrides):
    inv = NS(
        root_cause="ปูนเหลว",
        root_cause_analysis="น้ำล้างกรวยปนคอนกรีต",
        corrective_actions=[NS(plan_date=date(2026, 12, 1), action_completed_date=date(2026, 12, 2))],
        claim_type="บริษัทรับผิดชอบ",
        insurance_claim=None,
        product_resellable=None,
        remaining_damage_cost=None,
        driver_cost=None,
        company_cost=4830,
    )
    case = NS(actual_price=4830, casestatus="Pending", investigation=inv)
    for key, value in overrides.items():
        target = case if key in ("actual_price", "casestatus", "investigation") else inv
        setattr(target, key, value)
    return case


class FakeDb:
    def refresh(self, _):
        pass


def test_complete_case_passes():
    assert nc_case_is_complete(_case())


def test_only_one_claim_value_needed():
    # เดิม backend ต้องการครบทั้ง 5 ช่อง → เคสค้าง Pending
    assert nc_case_is_complete(_case(company_cost=None, driver_cost=100))


def test_missing_parts_fail():
    assert not nc_case_is_complete(_case(actual_price=0))
    assert not nc_case_is_complete(_case(root_cause=""))
    assert not nc_case_is_complete(_case(root_cause_analysis=None))
    assert not nc_case_is_complete(_case(claim_type=" "))
    assert not nc_case_is_complete(_case(company_cost=0))
    assert not nc_case_is_complete(_case(corrective_actions=[NS(plan_date=date(2026, 12, 1), action_completed_date=None)]))
    assert not nc_case_is_complete(_case(investigation=None))


def test_no_corrective_actions_passes_like_frontend():
    assert nc_case_is_complete(_case(corrective_actions=[]))


def test_auto_close_sets_completed_and_skips_closed_or_voided():
    case = _case()
    assert auto_close_nc_case(FakeDb(), case)
    assert case.casestatus == "Completed"

    for status in ("Voided", "Completed Investigate", "Completed"):
        case = _case(casestatus=status)
        assert not auto_close_nc_case(FakeDb(), case)
        assert case.casestatus == status
