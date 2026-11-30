import io
import json
import hmac
import hashlib
import urllib.parse
import unittest
from unittest.mock import patch
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.meta_config import meta_settings

# Configure valid test key and app secret for tests
meta_settings.token_encryption_key = Fernet.generate_key().decode()
meta_settings.meta_app_secret = "test_meta_secret_key_123"

from app.db import Base
from app.models import User, Business
from app.meta_models import SocialAccount, utcnow
from app.core.token_encryption import encrypt_token, decrypt_token
from app.services.meta_oauth_service import meta_oauth_service, MetaOAuthError
from tests.mocks.mock_meta_api import MockMetaAPIResponseFactory


class MetaOAuthTests(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

        # Create test user and business
        self.user1 = User(id="user-123", email="test1@marketup.com", password_hash="hashed")
        self.business1 = Business(id="biz-123", user_id=self.user1.id, business_name="MarketUp Cafe 1", sector="Food")

        self.user2 = User(id="user-456", email="test2@marketup.com", password_hash="hashed")
        self.business2 = Business(id="biz-456", user_id=self.user2.id, business_name="MarketUp Cafe 2", sector="Retail")

        self.db.add_all([self.user1, self.business1, self.user2, self.business2])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_token_encryption_and_decryption(self):
        token = "EAABwz123456789SecretToken"
        encrypted = encrypt_token(token)
        self.assertNotEqual(token, encrypted)
        decrypted = decrypt_token(encrypted)
        self.assertEqual(token, decrypted)

    def test_generate_and_parse_oauth_state_with_persistent_nonce(self):
        state = meta_oauth_service.generate_state(business_id="biz-123", user_id="user-123")
        self.assertTrue(len(state) > 0)

        # Parse state using primary db session
        parsed_biz, parsed_user = meta_oauth_service.parse_state(state, self.db)
        self.assertEqual(parsed_biz, "biz-123")
        self.assertEqual(parsed_user, "user-123")

        # Test replay attack prevention: reusing same state parameter on a separate DB session must fail
        db_session_2 = self.Session()
        try:
            with self.assertRaises(MetaOAuthError) as raised:
                meta_oauth_service.parse_state(state, db_session_2)
            self.assertIn("consumed", str(raised.exception).lower())
        finally:
            db_session_2.close()

    def test_expired_state_rejection(self):
        # Craft an expired state (timestamp 20 minutes in the past)
        expired_timestamp = int(utcnow().timestamp()) - 1200
        nonce = "expired_nonce_123"
        msg = f"biz-123:user-123:{expired_timestamp}:{nonce}"
        sig = hmac.new(meta_settings.meta_app_secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        payload = {"b": "biz-123", "u": "user-123", "t": expired_timestamp, "n": nonce, "s": sig}
        expired_state = urllib.parse.quote(json.dumps(payload))

        with self.assertRaises(MetaOAuthError) as raised:
            meta_oauth_service.parse_state(expired_state, self.db)
        self.assertIn("expired", str(raised.exception).lower())

    def test_cross_user_business_ownership_mismatch_rejected(self):
        from app.routers.meta_oauth import meta_oauth_callback
        from fastapi import HTTPException

        # User 1 attempting to connect User 2's business (biz-456)
        state_u1_b2 = meta_oauth_service.generate_state(business_id="biz-456", user_id="user-123")

        initial_count = self.db.query(SocialAccount).count()
        self.assertEqual(initial_count, 0)

        with self.assertRaises(HTTPException) as ctx:
            meta_oauth_callback(code="dummy_code", state=state_u1_b2, db=self.db)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("does not own this business", ctx.exception.detail)

        # Assert database state: NO SocialAccount records were created or modified
        final_count = self.db.query(SocialAccount).count()
        self.assertEqual(final_count, 0)

        # User 2 attempting to connect User 1's business (biz-123)
        state_u2_b1 = meta_oauth_service.generate_state(business_id="biz-123", user_id="user-456")
        with self.assertRaises(HTTPException) as ctx2:
            meta_oauth_callback(code="dummy_code", state=state_u2_b1, db=self.db)

        self.assertEqual(ctx2.exception.status_code, 403)
        self.assertEqual(self.db.query(SocialAccount).count(), 0)

    def test_authorization_url_contains_required_scopes_and_version(self):
        url = meta_oauth_service.get_authorization_url(business_id="biz-123", user_id="user-123")
        self.assertIn(f"https://www.facebook.com/{meta_settings.meta_api_version}/dialog/oauth", url)
        self.assertIn("instagram_content_publish", url)
        self.assertIn("pages_manage_posts", url)

    def test_oauth_token_exchange_and_account_discovery(self):
        short_resp = io.BytesIO(MockMetaAPIResponseFactory.short_token_response("short_123"))
        long_resp = io.BytesIO(MockMetaAPIResponseFactory.long_token_response("long_456"))
        accounts_resp = io.BytesIO(MockMetaAPIResponseFactory.user_accounts_response())

        with patch("urllib.request.urlopen", side_effect=[short_resp, long_resp, accounts_resp]):
            short_t = meta_oauth_service.exchange_code_for_short_token("auth_code_xyz")
            self.assertEqual(short_t, "short_123")

            long_t, _ = meta_oauth_service.exchange_for_long_lived_user_token(short_t)
            self.assertEqual(long_t, "long_456")

            accounts_data = meta_oauth_service.fetch_user_accounts(long_t)
            self.assertEqual(len(accounts_data), 1)

            saved = meta_oauth_service.process_and_save_accounts("biz-123", accounts_data, self.db)
            self.assertEqual(len(saved), 2)  # 1 FB Page + 1 IG Business Account

            fb_acc = next(a for a in saved if a.platform == "facebook")
            ig_acc = next(a for a in saved if a.platform == "instagram")

            self.assertEqual(fb_acc.account_name, "MarketUp Demo Page")
            self.assertEqual(ig_acc.account_name, "@marketup_demo")
            self.assertEqual(decrypt_token(ig_acc.encrypted_access_token), "page_token_abc123")


if __name__ == "__main__":
    unittest.main()
