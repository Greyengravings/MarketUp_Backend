
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "MarketUp API"
    database_url: str = "sqlite:///./marketup.db"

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
    account_link_secret: str = "CHANGE_ME_ACCOUNT_LINK_SECRET"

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
