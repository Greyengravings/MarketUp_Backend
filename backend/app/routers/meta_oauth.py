import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.core.deps import get_current_user
from app.models import User, Business
from app.meta_models import SocialAccount
from app.publishing_schemas import (
    MetaAuthorizeResponse,
    SocialAccountResponse,
    ConnectedAccountsListResponse,
)
from app.services.meta_oauth_service import meta_oauth_service, MetaOAuthError

router = APIRouter(prefix="/api", tags=["meta-oauth"])
logger = logging.getLogger(__name__)


def _get_business_or_404(db: Session, user: User) -> Business:
    business = db.query(Business).filter(Business.user_id == user.id).first()
    if not business:
        raise HTTPException(status_code=404, detail="Complete business profile onboarding first")
    return business


@router.get("/meta/oauth/authorize", response_model=MetaAuthorizeResponse)
def get_meta_authorize_url(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    auth_url = meta_oauth_service.get_authorization_url(business_id=business.id, user_id=current_user.id)
    return MetaAuthorizeResponse(authorization_url=auth_url)


@router.get("/meta/oauth/callback")
def meta_oauth_callback(
    code: str = Query(..., description="Authorization code from Meta"),
    state: str = Query(..., description="State parameter containing business session details"),
    db: Session = Depends(get_db),
):
    try:
        business_id, user_id = meta_oauth_service.parse_state(state, db)

        # Verify business exists and authenticated user owns the business
        business = db.query(Business).filter(Business.id == business_id).first()
        if not business:
            raise HTTPException(status_code=404, detail="Business not found")

        if business.user_id != user_id:
            raise HTTPException(status_code=403, detail="OAuth authorization state mismatch: User does not own this business")

        # Step 1: Exchange code for short-lived token
        short_token = meta_oauth_service.exchange_code_for_short_token(code)

        # Step 2: Exchange for long-lived user token (60 days)
        long_token, _ = meta_oauth_service.exchange_for_long_lived_user_token(short_token)

        # Step 3: Fetch pages and linked Instagram accounts
        accounts_data = meta_oauth_service.fetch_user_accounts(long_token)

        # Step 4: Process and save connected accounts
        saved_accounts = meta_oauth_service.process_and_save_accounts(
            business_id=business.id,
            accounts_data=accounts_data,
            db=db,
        )

        account_names = ", ".join(a.account_name for a in saved_accounts)
        html_content = f"""
        <html>
            <head><title>Meta Accounts Connected</title></head>
            <body style="font-family: sans-serif; text-align: center; padding: 40px;">
                <h2 style="color: #4CAF50;">Accounts Connected Successfully!</h2>
                <p>Connected accounts for {business.business_name}: <strong>{account_names or 'No new accounts found'}</strong></p>
                <p>You can close this window and return to MarketUp.</p>
            </body>
        </html>
        """
        return HTMLResponse(content=html_content, status_code=200)

    except MetaOAuthError as e:
        logger.error(f"OAuth callback failed: {e}")
        raise HTTPException(status_code=e.status_code, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unexpected error during Meta OAuth callback")
        raise HTTPException(status_code=500, detail="OAuth callback processing failed") from exc


@router.get("/social/accounts", response_model=ConnectedAccountsListResponse)
def list_connected_accounts(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    accounts = db.query(SocialAccount).filter(
        SocialAccount.business_id == business.id,
        SocialAccount.is_active == True,
    ).order_by(SocialAccount.created_at.desc()).all()

    return ConnectedAccountsListResponse(
        accounts=[SocialAccountResponse.model_validate(a) for a in accounts]
    )


@router.delete("/social/accounts/{account_id}", status_code=204)
def disconnect_account(
    account_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    account = db.query(SocialAccount).filter(
        SocialAccount.id == account_id,
        SocialAccount.business_id == business.id,
    ).first()

    if not account:
        raise HTTPException(status_code=404, detail="Social account not found")

    account.is_active = False
    db.commit()
    return None
