import logging
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.db import get_db
from app.models import Business, User
from app.schemas import BusinessCreate, BusinessResponse

router = APIRouter(prefix="/businesses", tags=["businesses"])
logger = logging.getLogger(__name__)


@router.post("", response_model=BusinessResponse, status_code=201)
def create_business(
    payload: BusinessCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    existing = db.query(Business).filter(Business.user_id == current_user.id).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business profile already exists for this user",
        )

    try:
        business = Business(user_id=current_user.id, **payload.model_dump())
        db.add(business)
        db.commit()
        db.refresh(business)
        return business
    except IntegrityError:
        db.rollback()
        existing = db.query(Business).filter(Business.user_id == current_user.id).first()
        if existing:
            return existing
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business profile creation conflict",
        )
    except Exception as e:
        db.rollback()
        logger.exception("Error creating business profile")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to create business profile: {str(e)}",
        )


@router.get("/me", response_model=BusinessResponse)
def get_my_business(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    business = db.query(Business).filter(Business.user_id == current_user.id).first()
    if not business:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Complete business profile onboarding first",
        )
    return business


@router.patch("/me", response_model=BusinessResponse)
@router.put("/me", response_model=BusinessResponse)
def update_my_business(
    payload: BusinessCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = db.query(Business).filter(Business.user_id == current_user.id).first()
    if not business:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No business profile found to update",
        )

    try:
        for key, value in payload.model_dump().items():
            setattr(business, key, value)
        db.commit()
        db.refresh(business)
        return business
    except Exception as e:
        db.rollback()
        logger.exception("Error updating business profile")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to update business profile: {str(e)}",
        )
