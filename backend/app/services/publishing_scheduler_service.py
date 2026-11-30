import logging
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
from sqlalchemy.orm import Session

from app.models import Post, Business, User
from app.meta_models import SocialAccount, PublishJob, PublishingLog, utcnow
from app.services.image_hosting_service import image_hosting_service, validate_public_https_url

logger = logging.getLogger(__name__)


class PublishingSchedulerService:
    """
    Service managing persistent database-backed scheduling and queueing of social media posts.
    Enforces pipeline statuses: APPROVED, SCHEDULED, QUEUED, PUBLISHING, PUBLISHED, FAILED, REQUIRES_RECONCILIATION.
    """

    def format_full_caption(self, post: Post) -> str:
        parts = []
        if post.caption:
            parts.append(post.caption.strip())
        if post.cta:
            parts.append(f"\n{post.cta.strip()}")
        if post.hashtags:
            if isinstance(post.hashtags, list):
                tags = " ".join(t if t.startswith("#") else f"#{t}" for t in post.hashtags)
                parts.append(f"\n\n{tags}")
            elif isinstance(post.hashtags, str):
                parts.append(f"\n\n{post.hashtags}")
        return "\n".join(parts)

    def create_publish_jobs(
        self,
        post_id: str,
        target_account_ids: List[str],
        scheduled_at: Optional[datetime],
        business_id: str,
        db: Session,
        custom_image_url: Optional[str] = None,
    ) -> List[PublishJob]:
        """
        Creates persistent PublishJob database entries for the selected social accounts.
        Supports custom_image_url for testing Meta Graph API publishing with public HTTPS test images.
        """
        post = db.query(Post).filter(Post.id == post_id, Post.business_id == business_id).first()
        if not post:
            raise ValueError("Post not found or access denied")

        if not target_account_ids:
            raise ValueError("At least one target social account must be selected")

        # Verify connected social accounts belong to this business
        accounts = db.query(SocialAccount).filter(
            SocialAccount.id.in_(target_account_ids),
            SocialAccount.business_id == business_id,
            SocialAccount.is_active == True,
        ).all()

        if len(accounts) != len(set(target_account_ids)):
            raise ValueError("One or more selected social accounts were not found or inactive")

        # Extract & rigorously validate image URL using validate_public_https_url
        if custom_image_url:
            public_image_url = validate_public_https_url(custom_image_url)
        else:
            raw_image = getattr(post, "generated_image", None) or getattr(post, "image_prompt", "")
            public_image_url = image_hosting_service.prepare_public_image_url(
                image_source=raw_image,
                filename_prefix=f"post_{post.id[:8]}"
            )

        caption_text = self.format_full_caption(post)
        now = utcnow()

        # Determine initial job status
        if scheduled_at and scheduled_at > now:
            initial_status = "SCHEDULED"
        else:
            initial_status = "QUEUED"
            scheduled_at = now

        created_jobs: List[PublishJob] = []

        for account in accounts:
            job = PublishJob(
                post_id=post.id,
                business_id=business_id,
                social_account_id=account.id,
                platform=account.platform,
                status=initial_status,
                scheduled_at=scheduled_at,
                image_url=public_image_url,
                caption_text=caption_text,
                retry_count=0,
                max_retries=3,
            )
            db.add(job)
            db.flush()

            # Record initial audit log
            log = PublishingLog(
                publish_job_id=job.id,
                status=initial_status,
                message=f"Post pipeline initialized ({initial_status}) for target account {account.account_name} ({account.platform})"
            )
            db.add(log)
            created_jobs.append(job)

        # Update main post status to 'scheduled'
        post.status = "scheduled"
        db.commit()

        logger.info(f"Created {len(created_jobs)} publish jobs for post {post_id} with status {initial_status}")
        return created_jobs

    def claim_next_due_job(self, db: Session) -> Optional[PublishJob]:
        """
        Atomically claims the next due job to prevent duplicate execution across worker instances.
        Recovers stale jobs stuck in PUBLISHING:
        - If container_id is NOT yet created (failure before publish request), safely resets to QUEUED.
        - If container_id IS created or platform is Facebook (ambiguous outcome after/during request),
          marks as REQUIRES_RECONCILIATION to prevent duplicate post creation.
        """
        now = utcnow()
        stale_threshold = now - timedelta(minutes=10)

        # Handle stale jobs stuck in PUBLISHING
        stale_jobs = db.query(PublishJob).filter(
            PublishJob.status == "PUBLISHING",
            PublishJob.updated_at <= stale_threshold
        ).all()

        for sj in stale_jobs:
            if sj.platform.lower() == "instagram" and not sj.container_id:
                # Safe to retry (container never created)
                sj.status = "QUEUED"
                sj.error_message = "Recovered stale job: container creation was never initiated."
            else:
                # Ambiguous outcome (Facebook photo post or IG container already created)
                sj.status = "REQUIRES_RECONCILIATION"
                sj.error_message = "Ambiguous publishing outcome after request transmission. Manual reconciliation required to prevent duplicate posting."
            sj.updated_at = now
        db.commit()

        candidate = db.query(PublishJob).filter(
            PublishJob.status.in_(["SCHEDULED", "QUEUED"]),
            (PublishJob.scheduled_at == None) | (PublishJob.scheduled_at <= now)
        ).order_by(PublishJob.scheduled_at.asc()).first()

        if not candidate:
            return None

        # Atomic state update check
        rows = db.query(PublishJob).filter(
            PublishJob.id == candidate.id,
            PublishJob.status.in_(["SCHEDULED", "QUEUED"])
        ).update(
            {
                PublishJob.status: "PUBLISHING",
                PublishJob.updated_at: now,
            },
            synchronize_session=False
        )
        db.commit()

        if rows > 0:
            db.refresh(candidate)
            log = PublishingLog(
                publish_job_id=candidate.id,
                status="PUBLISHING",
                message=f"Claimed job {candidate.id} for worker execution."
            )
            db.add(log)
            db.commit()
            return candidate

        return None

    def get_due_jobs(self, db: Session, limit: int = 50) -> List[PublishJob]:
        """
        Fetches pending jobs that are due for execution (survives backend restarts).
        """
        now = utcnow()
        return db.query(PublishJob).filter(
            PublishJob.status.in_(["SCHEDULED", "QUEUED"]),
            (PublishJob.scheduled_at == None) | (PublishJob.scheduled_at <= now)
        ).order_by(PublishJob.scheduled_at.asc()).limit(limit).all()

    def transition_job_status(
        self,
        job: PublishJob,
        new_status: str,
        message: str,
        db: Session,
        details: Optional[dict] = None,
        platform_post_id: Optional[str] = None,
        container_id: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> PublishJob:
        """
        Transactionally updates job status and records audit log entry.
        """
        job.status = new_status
        job.updated_at = utcnow()

        if new_status == "PUBLISHED":
            job.published_at = utcnow()
            if platform_post_id:
                job.platform_post_id = platform_post_id

        if container_id:
            job.container_id = container_id

        if error_message:
            job.error_message = error_message

        log = PublishingLog(
            publish_job_id=job.id,
            status=new_status,
            message=message,
            details=details,
        )
        db.add(log)
        db.commit()
        db.refresh(job)
        return job

    def get_post_publishing_history(self, post_id: str, business_id: str, db: Session) -> Tuple[str, List[PublishJob], List[PublishingLog]]:
        """
        Retrieves full job history and overall publishing status for a post.
        """
        jobs = db.query(PublishJob).filter(
            PublishJob.post_id == post_id,
            PublishJob.business_id == business_id
        ).all()

        job_ids = [j.id for j in jobs]
        logs = []
        if job_ids:
            logs = db.query(PublishingLog).filter(
                PublishingLog.publish_job_id.in_(job_ids)
            ).order_by(PublishingLog.created_at.asc()).all()

        if not jobs:
            overall_status = "NOT_SCHEDULED"
        elif any(j.status in ("FAILED", "REQUIRES_RECONCILIATION") for j in jobs):
            overall_status = "REQUIRES_RECONCILIATION" if any(j.status == "REQUIRES_RECONCILIATION" for j in jobs) else "FAILED"
        elif all(j.status == "PUBLISHED" for j in jobs):
            overall_status = "PUBLISHED"
        elif any(j.status == "PUBLISHING" for j in jobs):
            overall_status = "PUBLISHING"
        elif any(j.status == "QUEUED" for j in jobs):
            overall_status = "QUEUED"
        else:
            overall_status = "SCHEDULED"

        return overall_status, jobs, logs


publishing_scheduler_service = PublishingSchedulerService()
