import time
import json
import urllib.request
from typing import Dict, Any, Optional
from jose import jwt, JWTError
from fastapi import HTTPException, status
from app.core.config import settings

class CognitoAuthError(Exception):
    def __init__(self, detail: str):
        self.detail = detail
        super().__init__(detail)


class CognitoVerifier:
    def __init__(self):
        self._jwks_cache: Optional[Dict[str, Any]] = None
        self._cache_timestamp: float = 0.0
        self._cache_ttl: float = 86400.0  # 24 hours

    def _get_jwks(self, force_refresh: bool = False) -> Dict[str, Any]:
        current_time = time.time()
        if not self._jwks_cache or force_refresh or (current_time - self._cache_timestamp > self._cache_ttl):
            jwks_url = f"https://cognito-idp.{settings.cognito_region}.amazonaws.com/{settings.cognito_user_pool_id}/.well-known/jwks.json"
            try:
                with urllib.request.urlopen(jwks_url, timeout=10) as response:
                    self._jwks_cache = json.loads(response.read().decode())
                    self._cache_timestamp = current_time
            except Exception as e:
                if not self._jwks_cache:
                    raise CognitoAuthError(f"Unable to fetch Cognito JWKS: {e}") from e
        return self._jwks_cache

    def verify_access_token(self, token: str) -> Dict[str, Any]:
        try:
            # 1. Inspect unverified header for RS256 algorithm
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256":
                raise CognitoAuthError("Invalid token algorithm (RS256 required)")

            kid = header.get("kid")
            if not kid:
                raise CognitoAuthError("Missing kid in token header")

            # 2. Inspect unverified claims before full cryptographic verification
            claims = jwt.get_unverified_claims(token)

            # Enforce token_use == access (reject ID tokens)
            if claims.get("token_use") != "access":
                raise CognitoAuthError("Invalid token use (access token required)")

            # Enforce exact issuer
            expected_iss = settings.cognito_issuer
            if claims.get("iss") != expected_iss:
                raise CognitoAuthError("Invalid token issuer")

            # Enforce client_id (Cognito access tokens use client_id claim)
            client_id = claims.get("client_id")
            if client_id != settings.cognito_client_id:
                raise CognitoAuthError("Invalid token client_id")

            # 3. Retrieve public key from JWKS
            jwks = self._get_jwks(force_refresh=False)
            rsa_key = None
            for key in jwks.get("keys", []):
                if key.get("kid") == kid:
                    rsa_key = key
                    break

            if not rsa_key:
                # Key rotation check: force refresh JWKS once if kid not found
                jwks = self._get_jwks(force_refresh=True)
                for key in jwks.get("keys", []):
                    if key.get("kid") == kid:
                        rsa_key = key
                        break

            if not rsa_key:
                raise CognitoAuthError("Public signing key not found in JWKS")

            # 4. Perform cryptographic verification using RS256 public key
            payload = jwt.decode(
                token,
                rsa_key,
                algorithms=["RS256"],
                options={
                    "verify_signature": True,
                    "verify_aud": False,  # Cognito access tokens use client_id instead of aud
                    "verify_iss": True,
                    "verify_exp": True,
                },
                issuer=expected_iss,
            )

            # Double check client_id in verified payload
            if payload.get("client_id") != settings.cognito_client_id:
                raise CognitoAuthError("Invalid verified token client_id")

            return payload

        except JWTError as e:
            raise CognitoAuthError(f"JWT validation error: {e}") from e
        except CognitoAuthError:
            raise
        except Exception as e:
            raise CognitoAuthError(f"Unexpected token verification failure: {e}") from e

    def fetch_user_info(self, access_token: str) -> Dict[str, Any]:
        user_info_url = f"{settings.cognito_domain.rstrip('/')}/oauth2/userInfo"
        req = urllib.request.Request(
            user_info_url,
            headers={"Authorization": f"Bearer {access_token}"},
            method="GET"
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
                return data
        except Exception as e:
            raise CognitoAuthError(f"Failed to fetch user info from Cognito: {e}") from e


cognito_verifier = CognitoVerifier()
