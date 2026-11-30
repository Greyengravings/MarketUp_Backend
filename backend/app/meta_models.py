import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, DateTime, ForeignKey, Text, JSON, Boolean, Integer
from sqlalchemy.orm import relationship

from app.db import Base


def gen_uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class OAuthNonce(Base):
    __tablename__ = "oauth_nonces"

    nonce = Column(String, primary_key=True)
    business_id = Column(String, nullable=False, index=True)
    user_id = Column(String, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow)


class SocialAccount(Base):
    __tablename__ = "social_accounts"

    id = Column(String, primary_key=True, default=gen_uuid)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    platform = Column(String, nullable=False)  # "instagram" or "facebook"
    account_id = Column(String, nullable=False)  # Meta Page ID or IG Business Account ID
    account_name = Column(String, nullable=False)
    profile_picture_url = Column(String, nullable=True)
    encrypted_access_token = Column(Text, nullable=False)
    token_expires_at = Column(DateTime, nullable=True)
    meta_page_id = Column(String, nullable=True)  # Associated FB Page ID for IG accounts
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    publish_jobs = relationship("PublishJob", back_populates="social_account", cascade="all, delete-orphan")


class PublishJob(Base):
    __tablename__ = "publish_jobs"

    id = Column(String, primary_key=True, default=gen_uuid)
    post_id = Column(String, ForeignKey("posts.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    social_account_id = Column(String, ForeignKey("social_accounts.id"), nullable=False, index=True)
    platform = Column(String, nullable=False)  # "instagram" or "facebook"

    # Pipeline statuses: APPROVED, SCHEDULED, QUEUED, PUBLISHING, PUBLISHED, FAILED, REQUIRES_RECONCILIATION
    status = Column(String, nullable=False, default="APPROVED", index=True)

    scheduled_at = Column(DateTime, nullable=True, index=True)
    published_at = Column(DateTime, nullable=True)
    platform_post_id = Column(String, nullable=True)  # IG Media ID or FB Post ID
    container_id = Column(String, nullable=True)  # IG Container / Creation ID
    image_url = Column(Text, nullable=False)  # Public HTTPS URL serving the post image
    caption_text = Column(Text, nullable=False)  # Formatted text with caption, CTA & hashtags

    retry_count = Column(Integer, default=0)
    max_retries = Column(Integer, default=3)
    error_message = Column(Text, nullable=True)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    social_account = relationship("SocialAccount", back_populates="publish_jobs")
    logs = relationship("PublishingLog", back_populates="publish_job", cascade="all, delete-orphan")


class PublishingLog(Base):
    __tablename__ = "publishing_logs"

    id = Column(String, primary_key=True, default=gen_uuid)
    publish_job_id = Column(String, ForeignKey("publish_jobs.id"), nullable=False, index=True)
    status = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    publish_job = relationship("PublishJob", back_populates="logs")
