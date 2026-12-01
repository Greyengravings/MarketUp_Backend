from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from sqlalchemy.orm import Session

from app.core.security import decode_token
from app.core.cognito_auth import cognito_verifier, CognitoAuthError
from app.db import get_db
from app.models import User

bearer_scheme = HTTPBearer()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    token = credentials.credentials
    try:
        header = jwt.get_unverified_header(token)
        alg = header.get("alg")

        if alg == "HS256":
            # Path A: Backend HS256 Token
            payload = decode_token(token)
            if payload.get("type") != "access":
                raise ValueError("wrong token type")
            user_id = payload["sub"]
            user = db.query(User).filter(User.id == user_id).first()

        elif alg == "RS256":
            # Path B: Cognito RS256 Access Token
            payload = cognito_verifier.verify_access_token(token)
            cognito_sub = payload["sub"]
            user = db.query(User).filter(User.cognito_sub == cognito_sub).first()

        else:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Unsupported token algorithm"
            )

    except (JWTError, ValueError, KeyError, CognitoAuthError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token"
        )

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or unlinked")
    return user


def get_current_cognito_sub(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    token = credentials.credentials
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Only RS256 Cognito tokens accepted for linking"
            )
        payload = cognito_verifier.verify_access_token(token)
        return payload["sub"]
    except (JWTError, CognitoAuthError, Exception):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired Cognito access token"
        )
