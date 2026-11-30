import json
import io
from typing import Dict, Any
from urllib.error import HTTPError


class MockMetaAPIResponseFactory:
    """
    Factory creating deterministic JSON byte stream responses for Meta Graph API mock tests.
    """

    @staticmethod
    def short_token_response(token: str = "mock_short_token_123") -> bytes:
        return json.dumps({
            "access_token": token,
            "token_type": "bearer",
            "expires_in": 3600
        }).encode("utf-8")

    @staticmethod
    def long_token_response(token: str = "mock_long_lived_token_456") -> bytes:
        return json.dumps({
            "access_token": token,
            "token_type": "bearer",
            "expires_in": 5184000
        }).encode("utf-8")

    @staticmethod
    def user_accounts_response() -> bytes:
        return json.dumps({
            "data": [
                {
                    "id": "page_fb_1001",
                    "name": "MarketUp Demo Page",
                    "access_token": "page_token_abc123",
                    "picture": {"data": {"url": "https://example.com/fb_page.jpg"}},
                    "instagram_business_account": {
                        "id": "ig_user_2002",
                        "username": "marketup_demo",
                        "name": "MarketUp Instagram",
                        "profile_picture_url": "https://example.com/ig_avatar.jpg"
                    }
                }
            ]
        }).encode("utf-8")

    @staticmethod
    def ig_container_creation_response(container_id: str = "container_999111") -> bytes:
        return json.dumps({"id": container_id}).encode("utf-8")

    @staticmethod
    def ig_container_status_response(status_code: str = "FINISHED", status: str = "Media container ready") -> bytes:
        return json.dumps({"status_code": status_code, "status": status, "id": "container_999111"}).encode("utf-8")

    @staticmethod
    def ig_media_publish_response(media_id: str = "ig_media_post_888777") -> bytes:
        return json.dumps({"id": media_id}).encode("utf-8")

    @staticmethod
    def fb_photo_publish_response(post_id: str = "fb_post_555444") -> bytes:
        return json.dumps({"id": post_id, "post_id": post_id}).encode("utf-8")

    @staticmethod
    def meta_error_http(status_code: int = 400, message: str = "OAuth Exception") -> HTTPError:
        body = json.dumps({"error": {"message": message, "type": "OAuthException", "code": 190}}).encode("utf-8")
        return HTTPError(
            url="https://graph.facebook.com/v19.0/oauth",
            code=status_code,
            msg=message,
            hdrs=None,
            fp=io.BytesIO(body)
        )
