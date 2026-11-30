from datetime import datetime
from typing import List, Optional, Any
from pydantic import BaseModel, Field


# ---------- Meta OAuth & Accounts ----------
class MetaAuthorizeResponse(BaseModel):
    authorization_url: str


class MetaCallbackQuery(BaseModel):
    code: str
    state: str


class SocialAccountResponse(BaseModel):
    id: str
    business_id: str
    platform: str
    account_id: str
    account_name: str
    profile_picture_url: Optional[str] = None
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class ConnectedAccountsListResponse(BaseModel):
    accounts: List[SocialAccountResponse]


# ---------- Scheduling & Publishing Requests ----------
class PublishNowRequest(BaseModel):
    post_id: str
    target_account_ids: List[str] = Field(min_items=1, description="List of connected SocialAccount IDs to publish to")
    custom_image_url: Optional[str] = Field(default=None, description="Optional public HTTPS image URL for testing Meta publishing")


class SchedulePostRequest(BaseModel):
    post_id: str
    target_account_ids: List[str] = Field(min_items=1, description="List of connected SocialAccount IDs to schedule for")
    scheduled_at: datetime = Field(description="ISO 8601 UTC timestamp for scheduled publication")
    custom_image_url: Optional[str] = Field(default=None, description="Optional public HTTPS image URL for testing Meta publishing")


# ---------- Job Status & History ----------
class PublishingLogResponse(BaseModel):
    id: str
    publish_job_id: str
    status: str
    message: str
    details: Optional[Any] = None
    created_at: datetime

    class Config:
        from_attributes = True


class PublishingJobResponse(BaseModel):
    id: str
    post_id: str
    business_id: str
    social_account_id: str
    platform: str
    account_name: Optional[str] = None
    status: str
    scheduled_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    platform_post_id: Optional[str] = None
    image_url: str
    caption_text: str
    retry_count: int
    max_retries: int
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PostPublishingHistoryResponse(BaseModel):
    post_id: str
    overall_status: str
    jobs: List[PublishingJobResponse]
    logs: List[PublishingLogResponse]
