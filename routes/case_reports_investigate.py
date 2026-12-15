from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from database import get_db
import models, schemas
from services.nc_case_closing import auto_close_nc_case

router = APIRouter(
    prefix="/case-report-investigate",
    tags=["Case Report Investigate"]
)

def _auto_close(db: Session, document_no: str):
    # FE ส่ง casestatus มาด้วยแต่ schema ไม่รับ — ตัดสินปิดเคสที่ backend แทน (services/nc_case_closing.py)
    case_report = db.query(models.CaseReport).filter_by(document_no=document_no).first()
    if auto_close_nc_case(db, case_report):
        db.commit()


# ======================================================
# CREATE OR UPDATE INVESTIGATION
# ======================================================
@router.post("/{document_no}", response_model=schemas.CaseReportInvestigateOut)
def create_or_update_investigation(
    document_no: str,
    payload: schemas.CaseReportInvestigateCreate,
    db: Session = Depends(get_db)
):

    record = db.query(models.CaseReportInvestigate).filter_by(
        document_no=document_no
    ).first()

    # ======================================================
    # UPDATE IF EXISTS
    # ======================================================
    if record:

        # Update parent fields
        for key, value in payload.dict(
            exclude={"corrective_actions"},
            exclude_unset=True
        ).items():
            setattr(record, key, value)

        # Replace child rows
        db.query(models.CaseReportCorrectiveAction).filter_by(
            investigate_id=record.investigate_id
        ).delete()

        for item in payload.corrective_actions:
            db.add(
                models.CaseReportCorrectiveAction(
                    investigate_id=record.investigate_id,
                    **item.dict(exclude_unset=True)
                )
            )

        db.commit()
        db.refresh(record)

        _auto_close(db, document_no)

        return record

    # ======================================================
    # CREATE NEW INVESTIGATION
    # ======================================================
    new_record = models.CaseReportInvestigate(
        document_no=document_no,
        **payload.dict(exclude={"corrective_actions"})
    )
    db.add(new_record)
    db.commit()
    db.refresh(new_record)

    # Add child rows
    for item in payload.corrective_actions:
        db.add(
            models.CaseReportCorrectiveAction(
                investigate_id=new_record.investigate_id,
                **item.dict(exclude_unset=True)
            )
        )

    db.commit()
    db.refresh(new_record)

    _auto_close(db, document_no)

    return new_record


# ======================================================
# READ ALL INVESTIGATIONS
# ======================================================
@router.get("/", response_model=list[schemas.CaseReportInvestigateOut])
def get_all_investigations(db: Session = Depends(get_db)):
    records = db.query(models.CaseReportInvestigate).all()

    # Auto-load parent CaseReport
    for r in records:
        r.case_report

    return records


# ======================================================
# READ ONE BY DOCUMENT NO (WITH CASE REPORT)
# ======================================================
@router.get("/{document_no}", response_model=schemas.CaseReportInvestigateOut)
def get_investigation(document_no: str, db: Session = Depends(get_db)):
    record = db.query(models.CaseReportInvestigate).filter_by(
        document_no=document_no
    ).first()

    if not record:
        raise HTTPException(status_code=404, detail="Investigation not found")

    # ensure parent CaseReport loads
    record.case_report

    return record


# ======================================================
# UPDATE ONLY (PUT)
# ======================================================
@router.put("/{document_no}", response_model=schemas.CaseReportInvestigateOut)
def update_investigation(
    document_no: str,
    payload: schemas.CaseReportInvestigateUpdate,
    db: Session = Depends(get_db)
):

    record = db.query(models.CaseReportInvestigate).filter_by(
        document_no=document_no
    ).first()

    if not record:
        raise HTTPException(status_code=404, detail="Investigation not found")

    # update parent fields
    for key, value in payload.dict(
        exclude={"corrective_actions"},
        exclude_unset=True
    ).items():
        setattr(record, key, value)

    # update children (replace)
    if payload.corrective_actions is not None:
        db.query(models.CaseReportCorrectiveAction).filter_by(
            investigate_id=record.investigate_id
        ).delete()

        for item in payload.corrective_actions:
            db.add(
                models.CaseReportCorrectiveAction(
                    investigate_id=record.investigate_id,
                    **item.dict(exclude_unset=True)
                )
            )

    db.commit()
    db.refresh(record)

    _auto_close(db, document_no)

    return record
