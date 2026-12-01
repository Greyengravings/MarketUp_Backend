import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from jose import JWTError
from sqlalchemy import case, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_current_cognito_sub, bearer_scheme
from app.core.cognito_auth import cognito_verifier
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.db import get_db, SessionLocal
from app.models import User, AccountLinkChallenge, AccountLinkAudit
from app.schemas import (
    LoginRequest,
    RefreshRequest,
    SignupRequest,
    TokenResponse,
    CognitoLoginResponse,
    AccountLinkChallengeResponse,
    AccountLinkVerifyRequest,
)

router = APIRouter(prefix="/auth", tags=["auth"])

DUMMY_BCRYPT_HASH = "$2b$12$EixZaYVK1fsbw1ZfbX3OXePaWxn96p36WQoeG6Lruj3vjPGga31lW"


def _issue_tokens(user_id: str) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user_id),
        refresh_token=create_refresh_token(user_id),
    )


@router.post("/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.email == payload.email.lower().strip()).first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists")

    user = User(email=payload.email.lower().strip(), password_hash=hash_password(payload.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return _issue_tokens(user.id)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email.lower().strip()).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return _issue_tokens(user.id)


@router.post("/refresh", response_model=TokenResponse)
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)):
    try:
        decoded = decode_token(payload.refresh_token)
        if decoded.get("type") != "refresh":
            raise ValueError("wrong token type")
        user_id = decoded["sub"]
    except (JWTError, ValueError, KeyError):
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return _issue_tokens(user.id)


@router.get("/me")
def me(current_user: User = Depends(get_current_user)):
    return {"id": current_user.id, "email": current_user.email, "status": current_user.status, "cognito_sub": current_user.cognito_sub}


@router.post("/cognito-login", response_model=CognitoLoginResponse)
def cognito_login(
    cognito_sub: str = Depends(get_current_cognito_sub),
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    token = credentials.credentials
    try:
        user_info = cognito_verifier.fetch_user_info(token)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Failed to verify Cognito identity: {e}",
        )

    sub_from_info = user_info.get("sub")
    if not sub_from_info or sub_from_info != cognito_sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Cognito sub mismatch"
        )

    email_verified = user_info.get("email_verified")
    if email_verified not in (True, "true", "True"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cognito email not verified",
        )

    verified_email = user_info.get("email")
    if not verified_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cognito email missing from user info",
        )

    normalized_email = verified_email.lower().strip()

    # 2. Check if user already exists by cognito_sub
    user = db.query(User).filter(User.cognito_sub == cognito_sub).first()
    if user:
        tokens = _issue_tokens(user.id)
        return CognitoLoginResponse(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            status="already_linked",
        )

    # 3. Check if user exists by email (unlinked existing account)
    existing_by_email = db.query(User).filter(User.email == normalized_email).first()
    if existing_by_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "ACCOUNT_LINK_REQUIRED",
                "message": "An account with this email already exists. Please link your account.",
            },
        )

    # 4. JIT Provision new user safely with IntegrityError recovery
    try:
        new_user = User(
            email=normalized_email,
            password_hash=hash_password(secrets.token_urlsafe(64)),
            cognito_sub=cognito_sub,
            status="active",
        )
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        tokens = _issue_tokens(new_user.id)
        return CognitoLoginResponse(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            status="provisioned",
        )
    except IntegrityError:
        db.rollback()
        user = db.query(User).filter(User.cognito_sub == cognito_sub).first()
        if user:
            tokens = _issue_tokens(user.id)
            return CognitoLoginResponse(
                access_token=tokens.access_token,
                refresh_token=tokens.refresh_token,
                status="already_linked",
            )
        raise HTTPException(status_code=400, detail="User provisioning conflict")


@router.post("/link/challenge", response_model=AccountLinkChallengeResponse)
def create_link_challenge(
    cognito_sub: str = Depends(get_current_cognito_sub),
    db: Session = Depends(get_db),
):
    raw_id = secrets.token_urlsafe(32)
    id_hash = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expires_at = now + timedelta(minutes=5)

    challenge = AccountLinkChallenge(
        id_hash=id_hash,
        cognito_sub=cognito_sub,
        expires_at=expires_at,
        attempts=0,
        used=False,
    )
    db.add(challenge)
    db.commit()

    return AccountLinkChallengeResponse(challenge_id=raw_id)


@router.post("/link/verify")
def verify_and_link_account(
    payload: AccountLinkVerifyRequest,
    req: Request,
    cognito_sub: str = Depends(get_current_cognito_sub),
    db: Session = Depends(get_db),
):
    id_hash = hashlib.sha256(payload.challenge_id.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    client_ip = req.client.host if req.client else None

    # Step 1: Pre-check challenge
    challenge = db.query(AccountLinkChallenge).filter(
        AccountLinkChallenge.id_hash == id_hash,
        AccountLinkChallenge.cognito_sub == cognito_sub,
        AccountLinkChallenge.used == False,
        AccountLinkChallenge.expires_at > now,
        AccountLinkChallenge.attempts < 3,
    ).first()

    if not challenge:
        # Log failure audit in independent session
        log_db = SessionLocal()
        try:
            log_db.add(AccountLinkAudit(user_id=None, cognito_sub=cognito_sub, status="FAILED_INVALID_CHALLENGE", ip_address=client_ip))
            log_db.commit()
        finally:
            log_db.close()
        raise HTTPException(status_code=400, detail="Authentication failed or challenge expired")

    # Step 2: User lookup & Password verification
    normalized_email = payload.email.lower().strip()
    user = db.query(User).filter(User.email == normalized_email).first()

    if user:
        is_pw_valid = verify_password(payload.password, user.password_hash)
    else:
        # Timing attack mitigation with precomputed bcrypt hash
        verify_password("dummy", DUMMY_BCRYPT_HASH)
        is_pw_valid = False

    if not is_pw_valid:
        # Guaranteed attempt counter increment in an independent session
        attempt_db = SessionLocal()
        try:
            attempt_db.execute(
                update(AccountLinkChallenge)
                .where(
                    AccountLinkChallenge.id_hash == id_hash,
                    AccountLinkChallenge.cognito_sub == cognito_sub,
                    AccountLinkChallenge.used == False,
                    AccountLinkChallenge.expires_at > now,
                    AccountLinkChallenge.attempts < 3,
                )
                .values(
                    attempts=AccountLinkChallenge.attempts + 1,
                    used=case((AccountLinkChallenge.attempts + 1 >= 3, True), else_=False),
                )
            )
            attempt_db.commit()
        finally:
            attempt_db.close()

        # Log failure audit in an independent session
        log_db = SessionLocal()
        try:
            log_db.add(AccountLinkAudit(user_id=user.id if user else None, cognito_sub=cognito_sub, status="FAILED_PASSWORD", ip_address=client_ip))
            log_db.commit()
        finally:
            log_db.close()

        raise HTTPException(status_code=400, detail="Authentication failed or challenge expired")

    # Step 3: Check if already linked or duplicate
    existing_linked = db.query(User).filter(User.cognito_sub == cognito_sub).first()
    if user.cognito_sub is not None or existing_linked is not None:
        log_db = SessionLocal()
        try:
            log_db.add(AccountLinkAudit(user_id=user.id, cognito_sub=cognito_sub, status="FAILED_ALREADY_LINKED", ip_address=client_ip))
            log_db.commit()
        finally:
            log_db.close()
        raise HTTPException(status_code=400, detail="Account already linked or unable to link")

    # Step 4: Atomic success execution
    try:
        challenge_stmt = (
            update(AccountLinkChallenge)
            .where(
                AccountLinkChallenge.id_hash == id_hash,
                AccountLinkChallenge.cognito_sub == cognito_sub,
                AccountLinkChallenge.used == False,
                AccountLinkChallenge.expires_at > now,
                AccountLinkChallenge.attempts < 3,
            )
            .values(used=True)
        )
        res_challenge = db.execute(challenge_stmt)

        user_stmt = (
            update(User)
            .where(
                User.id == user.id,
                User.cognito_sub == None,
            )
            .values(cognito_sub=cognito_sub)
        )
        res_user = db.execute(user_stmt)

        if res_challenge.rowcount != 1 or res_user.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail="Authentication failed or challenge expired",
            )

        db.add(
            AccountLinkAudit(
                user_id=user.id,
                cognito_sub=cognito_sub,
                status="SUCCESS",
                ip_address=client_ip,
            )
        )

        # Commit the account link before issuing tokens.
        db.commit()

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Authentication failed or challenge expired",
        )

    # Step 5: Automatically authenticate the linked MarketUp account.
    tokens = _issue_tokens(user.id)

    return {
        "detail": "Account successfully linked",
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
    }
