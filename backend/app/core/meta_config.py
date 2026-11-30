import os
from pydantic_settings import BaseSettings


class MetaSettings(BaseSettings):
    """
    Configuration settings for Meta Graph API integration, OAuth, and token security.
    """
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_redirect_uri: str = "http://localhost:8000/api/meta/oauth/callback"
    meta_api_version: str = "v27.0"  # Latest official Meta Graph API version
    meta_graph_base_url: str = "https://graph.facebook.com"

    # Fernet key for encrypting social access tokens at rest (32 url-safe base64-encoded bytes).
    token_encryption_key: str = ""

    # Explicit development-only configuration flag for local image URL testing.
    # Defaults to False. Production environments must keep this False to reject localhost/private IPs.
    allow_local_image_dev: bool = False

    # Public Base URL for hosting images accessed by Meta Graph API servers
    media_public_base_url: str = "http://localhost:8000"
    media_storage_dir: str = "./hosted_media"

    class Config:
        env_file = ".env"
        extra = "ignore"


meta_settings = MetaSettings()
