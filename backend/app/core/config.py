
import os
from pydantic_settings import BaseSettings
from pydantic import model_validator


class Settings(BaseSettings):
    app_name: str = "MarketUp API"
    database_url: str = "sqlite:///./marketup.db"
    environment: str = "development"

    # JWT
    jwt_secret_key: str = "CHANGE_ME_IN_PRODUCTION"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30

    # AWS Cognito
    cognito_issuer: str = "https://cognito-idp.ap-southeast-2.amazonaws.com/ap-southeast-2_OF9btlw6d"
    cognito_region: str = "ap-southeast-2"
    cognito_user_pool_id: str = "ap-southeast-2_OF9btlw6d"
    cognito_client_id: str = "3sgl70i5v1fsvlp9qu1aa8it28"
    cognito_domain: str = "https://ap-southeast-2of9btlw6d.auth.ap-southeast-2.amazoncognito.com"
    account_link_secret: str = "CHANGE_ME_ACCOUNT_LINK_SECRET"

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        env = self.environment.lower()
        is_render = os.getenv("RENDER", "").lower() == "true"
        is_production = env == "production" or is_render
        if is_production:
            placeholders = ("CHANGE_ME_IN_PRODUCTION", "CHANGE_ME_ACCOUNT_LINK_SECRET", "in render", "")
            if not self.jwt_secret_key or not self.jwt_secret_key.strip() or self.jwt_secret_key in placeholders:
                raise ValueError("Production security error: jwt_secret_key must be set to a secure secret in production and cannot be missing, empty, or a placeholder value.")
            if not self.account_link_secret or not self.account_link_secret.strip() or self.account_link_secret in placeholders:
                raise ValueError("Production security error: account_link_secret must be set to a secure secret in production and cannot be missing, empty, or a placeholder value.")
        return self

    # AI - Gemini
    api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_image_model: str = "gemini-nano-banana-2.1"

    # AI - Colab SDXL Turbo
    colab_image_api_url: str = ""
    colab_image_api_secret: str = ""

    class Config:
        env_file = ".env"


settings = Settings()
