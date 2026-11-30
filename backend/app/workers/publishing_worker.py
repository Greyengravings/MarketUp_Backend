import time
import threading
import logging
from typing import Optional
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import Post
from app.meta_models import PublishJob, SocialAccount
from app.core.token_encryption import decrypt_token
from app.services.meta_publishing_service import meta_publishing_service, MetaPublishingError
from app.services.publishing_scheduler_service import publishing_scheduler_service

logger = logging.getLogger(__name__)


class PublishingWorker:
    """
    Background worker service that polls the persistent database queue for scheduled/queued jobs
    and executes official Meta Graph API publishing workflows.
    Uses atomic job claiming to prevent duplicate execution across worker instances.
    """

    def process_claimed_job(self, job: PublishJob, db: Session) -> bool:
        """
        Executes publishing logic for a job that has been atomically claimed (status=PUBLISHING).
        """
        account = db.query(SocialAccount).filter(SocialAccount.id == job.social_account_id).first()
        if not account or not account.is_active:
            publishing_scheduler_service.transition_job_status(
                job=job,
                new_status="FAILED",
                message="Target social account is missing or inactive",
                error_message="Connected account is inactive or disconnected",
                db=db,
            )
            return False

        try:
            access_token = decrypt_token(account.encrypted_access_token)
        except Exception as decrypt_err:
            publishing_scheduler_service.transition_job_status(
                job=job,
                new_status="FAILED",
                message=f"Social account access token decryption failed: {decrypt_err}",
                error_message="Authentication token decryption failure",
                db=db,
            )
            return False

        if not access_token:
            publishing_scheduler_service.transition_job_status(
                job=job,
                new_status="FAILED",
                message="Social account access token is empty",
                error_message="Invalid account authentication token",
                db=db,
            )
            return False

        try:
            platform_post_id = None
            container_id = None

            if job.platform.lower() == "instagram":
                platform_post_id, container_id = meta_publishing_service.execute_instagram_publish_workflow(
                    ig_user_id=account.account_id,
                    access_token=access_token,
                    image_url=job.image_url,
                    caption=job.caption_text,
                    existing_container_id=job.container_id,
                )
            elif job.platform.lower() == "facebook":
                platform_post_id = meta_publishing_service.execute_facebook_page_publish(
                    page_id=account.account_id,
                    access_token=access_token,
                    image_url=job.image_url,
                    caption=job.caption_text,
                )
            else:
                raise MetaPublishingError(f"Unsupported publishing platform: {job.platform}")

            # Transition status to PUBLISHED
            publishing_scheduler_service.transition_job_status(
                job=job,
                new_status="PUBLISHED",
                message=f"Successfully published to {account.platform}. Platform Post ID: {platform_post_id}",
                platform_post_id=platform_post_id,
                container_id=container_id,
                db=db,
            )

            # Update main post status if all sibling jobs are published
            sibling_jobs = db.query(PublishJob).filter(PublishJob.post_id == job.post_id).all()
            if all(j.status == "PUBLISHED" for j in sibling_jobs):
                post = db.query(Post).filter(Post.id == job.post_id).first()
                if post:
                    post.status = "published"
                    db.commit()

            return True

        except Exception as err:
            logger.error(f"Publishing worker execution error for job {job.id}: {err}")
            job.retry_count += 1
            db.commit()

            if job.retry_count < job.max_retries:
                publishing_scheduler_service.transition_job_status(
                    job=job,
                    new_status="QUEUED",
                    message=f"Publishing attempt #{job.retry_count} failed ({err}). Retrying...",
                    error_message=str(err),
                    db=db,
                )
            else:
                publishing_scheduler_service.transition_job_status(
                    job=job,
                    new_status="FAILED",
                    message=f"Publishing permanently failed after {job.max_retries} attempts. Error: {err}",
                    error_message=str(err),
                    db=db,
                )
            return False

    def process_single_job(self, job_id: str, db: Session) -> bool:
        """
        Manually trigger execution of a specific job by ID.
        """
        job = db.query(PublishJob).filter(PublishJob.id == job_id).first()
        if not job or job.status not in ("SCHEDULED", "QUEUED"):
            return False

        # Atomically set status to PUBLISHING
        job.status = "PUBLISHING"
        db.commit()
        return self.process_claimed_job(job, db)

    def run_pending_jobs(self) -> int:
        """
        Polls persistent database queue using atomic job claiming.
        """
        db = SessionLocal()
        processed_count = 0
        try:
            while True:
                claimed_job = publishing_scheduler_service.claim_next_due_job(db)
                if not claimed_job:
                    break
                if self.process_claimed_job(claimed_job, db):
                    processed_count += 1
        except Exception as e:
            logger.error(f"Error running worker queue poll: {e}")
        finally:
            db.close()
        return processed_count

    def start_worker_thread(self, poll_interval_sec: int = 10) -> threading.Thread:
        def loop():
            logger.info("MarketUp persistent publishing worker thread started.")
            while True:
                try:
                    self.run_pending_jobs()
                except Exception as e:
                    logger.error(f"Worker loop iteration exception: {e}")
                time.sleep(poll_interval_sec)

        thread = threading.Thread(target=loop, daemon=True, name="PublishingWorkerThread")
        thread.start()
        return thread


publishing_worker = PublishingWorker()
