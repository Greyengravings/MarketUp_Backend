import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from jose import jwk, jwt

from app.core.config import settings
from app.core.security import create_access_token, hash_password, verify_password
from app.core.cognito_auth import CognitoAuthError, cognito_verifier
from app.db import Base, get_db
from app.models import User, AccountLinkChallenge, AccountLinkAudit
from app.routers.auth import router as auth_router, DUMMY_BCRYPT_HASH

TEST_SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"
engine = create_engine(
    TEST_SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

app = FastAPI()
app.include_router(auth_router)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


class TestCognitoAuth(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)
        cls.client = TestClient(app)

        # Generate real RSA private/public keys for cryptographic tests
        cls.rsa_key_1 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem_private_1 = cls.rsa_key_1.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ).decode('utf-8')
        cls.pem_public_1 = cls.rsa_key_1.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode('utf-8')

        cls.jwk_1 = jwk.construct(cls.pem_public_1, algorithm="RS256").to_dict()
        cls.jwk_1["kid"] = "test-kid-1"

        # Second keypair for invalid signature & rotation tests
        cls.rsa_key_2 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem_private_2 = cls.rsa_key_2.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ).decode('utf-8')
        cls.pem_public_2 = cls.rsa_key_2.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode('utf-8')

        cls.jwk_2 = jwk.construct(cls.pem_public_2, algorithm="RS256").to_dict()
        cls.jwk_2["kid"] = "test-kid-2"

    def setUp(self):
        self.db = TestingSessionLocal()
        self.session_patcher = patch("app.routers.auth.SessionLocal", TestingSessionLocal)
        self.mock_session_local = self.session_patcher.start()

        # Seed test backend user
        self.test_user = User(
            email="testuser@example.com",
            password_hash=hash_password("Password123!"),
            cognito_sub=None,
        )
        self.db.add(self.test_user)
        self.db.commit()
        self.db.refresh(self.test_user)

    def tearDown(self):
        self.session_patcher.stop()
        self.db.query(AccountLinkAudit).delete()
        self.db.query(AccountLinkChallenge).delete()
        self.db.query(User).delete()
        self.db.commit()
        self.db.close()

    def _create_signed_cognito_token(
        self,
        sub="cognito-user-100",
        token_use="access",
        iss=None,
        client_id=None,
        exp_minutes=15,
        key_pem=None,
        kid="test-kid-1"
    ):
        now = int(time.time())
        claims = {
            "sub": sub,
            "token_use": token_use,
            "iss": iss or settings.cognito_issuer,
            "client_id": client_id or settings.cognito_client_id,
            "exp": now + (exp_minutes * 60),
            "iat": now,
        }
        signing_key = key_pem or self.pem_private_1
        return jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": kid})

    # --- CRYPTOGRAPHIC COGNITO VERIFIER TESTS (NO VERIFIER MOCKING) ---

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_valid_access_token(self, mock_jwks):
        """Verify real RS256 token decoding and signature validation without mocking verify_access_token."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}
        token = self._create_signed_cognito_token(sub="crypto-user-1")

        payload = cognito_verifier.verify_access_token(token)
        self.assertEqual(payload["sub"], "crypto-user-1")
        self.assertEqual(payload["client_id"], settings.cognito_client_id)

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_id_token_rejection(self, mock_jwks):
        """Verify rejection of Cognito ID tokens (token_use=id)."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}
        id_token = self._create_signed_cognito_token(token_use="id")

        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(id_token)
        self.assertIn("access token required", str(ctx.exception))

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_invalid_signature(self, mock_jwks):
        """Verify token signed with an untrusted private key fails signature verification."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}  # Public key 1
        tampered_token = self._create_signed_cognito_token(key_pem=self.pem_private_2)  # Signed with private key 2

        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(tampered_token)
        self.assertIn("JWT validation error", str(ctx.exception))

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_wrong_issuer(self, mock_jwks):
        """Verify token with incorrect issuer is rejected."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}
        token = self._create_signed_cognito_token(iss="https://wrong-issuer.com/pool")

        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(token)
        self.assertIn("Invalid token issuer", str(ctx.exception))

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_wrong_client_id(self, mock_jwks):
        """Verify token with wrong client_id is rejected."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}
        token = self._create_signed_cognito_token(client_id="wrong-client-id")

        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(token)
        self.assertIn("Invalid token client_id", str(ctx.exception))

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_expired_token(self, mock_jwks):
        """Verify expired token is rejected."""
        mock_jwks.return_value = {"keys": [self.jwk_1]}
        expired_token = self._create_signed_cognito_token(exp_minutes=-10)

        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(expired_token)
        self.assertIn("Signature has expired", str(ctx.exception))

    def test_real_crypto_unsupported_algorithm(self):
        """Verify unsupported header algorithms (HS256/none) are rejected by verifier."""
        token_hs256 = jwt.encode({"sub": "123"}, "secret", algorithm="HS256")
        with self.assertRaises(CognitoAuthError) as ctx:
            cognito_verifier.verify_access_token(token_hs256)
        self.assertIn("RS256 required", str(ctx.exception))

    @patch.object(cognito_verifier, "_get_jwks")
    def test_real_crypto_jwks_key_rotation(self, mock_jwks):
        """Verify unknown kid triggers force_refresh=True and succeeds if new key is fetched."""
        # Initial call returns key 1, force refresh returns key 2
        mock_jwks.side_effect = [
            {"keys": [self.jwk_1]},  # initial
            {"keys": [self.jwk_1, self.jwk_2]},  # after force refresh
        ]
        token_key_2 = self._create_signed_cognito_token(key_pem=self.pem_private_2, kid="test-kid-2")

        payload = cognito_verifier.verify_access_token(token_key_2)
        self.assertEqual(payload["sub"], "cognito-user-100")
        self.assertEqual(mock_jwks.call_count, 2)

    # --- GENERAL AUTH & LINKING TESTS ---

    def test_dummy_bcrypt_hash_compatibility(self):
        """Verify dummy bcrypt hash executes without exceptions and returns False."""
        result = verify_password("dummy", DUMMY_BCRYPT_HASH)
        self.assertIs(result, False)

    def test_strict_jwt_dispatch_hs256(self):
        """Existing backend HS256 JWT resolves correctly via User.id."""
        hs256_token = create_access_token(self.test_user.id)
        response = self.client.get("/auth/me", headers={"Authorization": f"Bearer {hs256_token}"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.test_user.id)

    @patch("app.core.deps.cognito_verifier.verify_access_token")
    def test_unlinked_cognito_user_access_restriction(self, mock_verify):
        """Unlinked Cognito access token is rejected on normal protected endpoints."""
        mock_verify.return_value = {
            "sub": "unlinked-cognito-sub-999",
            "token_use": "access",
            "client_id": settings.cognito_client_id,
            "iss": settings.cognito_issuer,
        }
        with patch("jose.jwt.get_unverified_header", return_value={"alg": "RS256"}):
            response = self.client.get("/auth/me", headers={"Authorization": "Bearer mock-cognito-token"})
            self.assertEqual(response.status_code, 401)
            self.assertIn("User not found or unlinked", response.json()["detail"])

    @patch("app.routers.auth.cognito_verifier.fetch_user_info")
    @patch("app.core.deps.cognito_verifier.verify_access_token")
    def test_cognito_login_jit_provisioning(self, mock_verify, mock_user_info):
        """Test JIT provisioning for a new Cognito user."""
        mock_verify.return_value = {
            "sub": "new-sub-abc",
            "token_use": "access",
            "client_id": settings.cognito_client_id,
            "iss": settings.cognito_issuer,
        }
        mock_user_info.return_value = {
            "sub": "new-sub-abc",
            "email": "newuser@example.com",
            "email_verified": True,
        }
        with patch("jose.jwt.get_unverified_header", return_value={"alg": "RS256"}):
            response = self.client.post("/auth/cognito-login", headers={"Authorization": "Bearer mock-token"})
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["status"], "provisioned")
            self.assertIn("access_token", data)

    @patch("app.routers.auth.cognito_verifier.fetch_user_info")
    @patch("app.core.deps.cognito_verifier.verify_access_token")
    def test_cognito_login_conflict_unlinked_account(self, mock_verify, mock_user_info):
        """Test HTTP 409 ACCOUNT_LINK_REQUIRED when Cognito email matches an existing unlinked user."""
        mock_verify.return_value = {
            "sub": "another-sub-xyz",
            "token_use": "access",
            "client_id": settings.cognito_client_id,
            "iss": settings.cognito_issuer,
        }
        mock_user_info.return_value = {
            "sub": "another-sub-xyz",
            "email": "testuser@example.com",
            "email_verified": True,
        }
        with patch("jose.jwt.get_unverified_header", return_value={"alg": "RS256"}):
            response = self.client.post("/auth/cognito-login", headers={"Authorization": "Bearer mock-token"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"]["error"], "ACCOUNT_LINK_REQUIRED")

    def test_production_secret_validation_independent_rejections(self):
        """Verify production secret validation independently rejects missing, empty, or placeholder secrets."""
        from app.core.config import Settings
        # 1. Both secrets omitted in production (take default placeholders)
        with self.assertRaises(ValueError):
            Settings(environment="production")

        # 2. jwt_secret_key omitted / empty / placeholder in production while account_link_secret is valid
        with self.assertRaises(ValueError):
            Settings(environment="production", account_link_secret="secure-link-secret")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="", account_link_secret="secure-link-secret")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="   ", account_link_secret="secure-link-secret")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="CHANGE_ME_IN_PRODUCTION", account_link_secret="secure-link-secret")

        # 3. account_link_secret omitted / empty / placeholder in production while jwt_secret_key is valid
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="secure-jwt-secret")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="secure-jwt-secret", account_link_secret="")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="secure-jwt-secret", account_link_secret="   ")
        with self.assertRaises(ValueError):
            Settings(environment="production", jwt_secret_key="secure-jwt-secret", account_link_secret="CHANGE_ME_ACCOUNT_LINK_SECRET")

        # 4. RENDER=true detection works without ENVIRONMENT (both secrets omitted / placeholders)
        with patch.dict("os.environ", {"RENDER": "true"}, clear=True):
            from app.core.config import Settings
            with self.assertRaises(ValueError):
                Settings(_env_file=None)
            with self.assertRaises(ValueError):
                Settings(_env_file=None, jwt_secret_key="secure-jwt-secret")

    def test_local_secret_validation_accepts_placeholders(self):
        """Verify local development accepts placeholder secrets (both passed or omitted)."""
        with patch.dict("os.environ", {"RENDER": ""}):
            from app.core.config import Settings
            s1 = Settings(_env_file=None, environment="development", jwt_secret_key="CHANGE_ME_IN_PRODUCTION", account_link_secret="CHANGE_ME_ACCOUNT_LINK_SECRET")
            self.assertEqual(s1.jwt_secret_key, "CHANGE_ME_IN_PRODUCTION")
            self.assertEqual(s1.account_link_secret, "CHANGE_ME_ACCOUNT_LINK_SECRET")

            s2 = Settings(_env_file=None, environment="development")
            self.assertEqual(s2.jwt_secret_key, "CHANGE_ME_IN_PRODUCTION")

    @patch("app.core.deps.cognito_verifier.verify_access_token")
    def test_successful_account_linking_and_audit(self, mock_verify):
        """Successful challenge generation and verification links cognito_sub and creates audit log."""
        mock_verify.return_value = {
            "sub": "cognito-sub-link-555",
            "token_use": "access",
            "client_id": settings.cognito_client_id,
            "iss": settings.cognito_issuer,
        }
        with patch(
            "jose.jwt.get_unverified_header",
            side_effect=lambda token: {
                "alg": "RS256" if token == "mock-token" else "HS256"
            },
        ):
            # Step 1: Create challenge
            res1 = self.client.post("/auth/link/challenge", headers={"Authorization": "Bearer mock-token"})
            self.assertEqual(res1.status_code, 200)
            challenge_id = res1.json()["challenge_id"]

            # Step 2: Verify challenge with valid password
            res2 = self.client.post(
                "/auth/link/verify",
                json={
                    "challenge_id": challenge_id,
                    "email": "testuser@example.com",
                    "password": "Password123!",
                },
                headers={"Authorization": "Bearer mock-token"},
            )
            self.assertEqual(res2.status_code, 200)

            response_data = res2.json()

            # Verify successful account linking
            self.assertEqual(
                response_data["detail"],
                "Account successfully linked"
            )

            # Verify automatic MarketUp token issuance
            self.assertIn("access_token", response_data)
            self.assertIn("refresh_token", response_data)
            self.assertEqual(response_data["token_type"], "bearer")

            # Verify the returned access token authenticates successfully
            me_response = self.client.get(
                "/auth/me",
                headers={
                    "Authorization": f"Bearer {response_data['access_token']}"
                },
            )

            self.assertEqual(me_response.status_code, 200)
            self.assertEqual(me_response.json()["id"], self.test_user.id)
            self.assertEqual(
                me_response.json()["email"],
                "testuser@example.com"
            )
            self.assertEqual(
                me_response.json()["cognito_sub"],
                "cognito-sub-link-555"
            )

            # Verify in DB
            self.db.expire_all()
            refreshed_user = self.db.query(User).filter(User.id == self.test_user.id).first()
            self.assertEqual(refreshed_user.cognito_sub, "cognito-sub-link-555")

            # Verify audit entry
            audit = self.db.query(AccountLinkAudit).filter(AccountLinkAudit.cognito_sub == "cognito-sub-link-555").first()
            self.assertIsNotNone(audit)
            self.assertEqual(audit.status, "SUCCESS")

    @patch("app.core.deps.cognito_verifier.verify_access_token")
    def test_wrong_password_attempt_persistence_and_invalidation(self, mock_verify):
        """Wrong password increments attempt counter and invalidates on 3 failed attempts."""
        mock_verify.return_value = {
            "sub": "cognito-sub-fail-777",
            "token_use": "access",
            "client_id": settings.cognito_client_id,
            "iss": settings.cognito_issuer,
        }
        with patch("jose.jwt.get_unverified_header", return_value={"alg": "RS256"}):
            res1 = self.client.post("/auth/link/challenge", headers={"Authorization": "Bearer mock-token"})
            challenge_id = res1.json()["challenge_id"]

            # Attempt 1 (wrong password)
            res_fail1 = self.client.post(
                "/auth/link/verify",
                json={"challenge_id": challenge_id, "email": "testuser@example.com", "password": "WrongPassword!"},
                headers={"Authorization": "Bearer mock-token"},
            )
            self.assertEqual(res_fail1.status_code, 400)

            # Attempt 2 (wrong password)
            res_fail2 = self.client.post(
                "/auth/link/verify",
                json={"challenge_id": challenge_id, "email": "testuser@example.com", "password": "WrongPassword!"},
                headers={"Authorization": "Bearer mock-token"},
            )
            self.assertEqual(res_fail2.status_code, 400)

            # Attempt 3 (wrong password) -> Inactivates challenge
            res_fail3 = self.client.post(
                "/auth/link/verify",
                json={"challenge_id": challenge_id, "email": "testuser@example.com", "password": "WrongPassword!"},
                headers={"Authorization": "Bearer mock-token"},
            )
            self.assertEqual(res_fail3.status_code, 400)

            # Attempt 4 (even with correct password) -> Fails because challenge is now invalidated (used=True / attempts>=3)
            res_fail4 = self.client.post(
                "/auth/link/verify",
                json={"challenge_id": challenge_id, "email": "testuser@example.com", "password": "Password123!"},
                headers={"Authorization": "Bearer mock-token"},
            )
            self.assertEqual(res_fail4.status_code, 400)

            # Check user was NOT linked
            self.db.expire_all()
            refreshed_user = self.db.query(User).filter(User.id == self.test_user.id).first()
            self.assertIsNone(refreshed_user.cognito_sub)


if __name__ == "__main__":
    unittest.main()
