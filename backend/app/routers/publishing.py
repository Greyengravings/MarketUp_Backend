import json
import asyncio
import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.core.deps import get_current_user
from app.models import User, Business, Post
from app.meta_models import PublishJob, SocialAccount
from app.publishing_schemas import (
    PublishNowRequest,
    SchedulePostRequest,
    PublishingJobResponse,
    PostPublishingHistoryResponse,
    PublishingLogResponse,
)
from app.services.publishing_scheduler_service import publishing_scheduler_service
from app.workers.publishing_worker import publishing_worker

router = APIRouter(prefix="/api/social", tags=["social-publishing"])
logger = logging.getLogger(__name__)


def _get_business_or_404(db: Session, user: User) -> Business:
    business = db.query(Business).filter(Business.user_id == user.id).first()
    if not business:
        raise HTTPException(status_code=404, detail="Complete business profile onboarding first")
    return business


def _build_job_response(job: PublishJob, db: Session) -> PublishingJobResponse:
    account = db.query(SocialAccount).filter(SocialAccount.id == job.social_account_id).first()
    account_name = account.account_name if account else "Unknown Account"

    res = PublishingJobResponse.model_validate(job)
    res.account_name = account_name
    return res


@router.post("/publish-now", response_model=List[PublishingJobResponse], status_code=201)
def publish_now(
    payload: PublishNowRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    try:
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id=payload.post_id,
            target_account_ids=payload.target_account_ids,
            scheduled_at=None,
            business_id=business.id,
            db=db,
            custom_image_url=payload.custom_image_url,
        )

        # Trigger immediate background execution for queued jobs
        publishing_worker.run_pending_jobs()

        # Refresh job state
        refreshed_jobs = [db.query(PublishJob).filter(PublishJob.id == j.id).first() for j in jobs]
        return [_build_job_response(j, db) for j in refreshed_jobs if j is not None]

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as exc:
        logger.exception("Publish now failed")
        raise HTTPException(status_code=500, detail=f"Failed to publish post: {exc}") from exc


@router.post("/schedule", response_model=List[PublishingJobResponse], status_code=201)
def schedule_post(
    payload: SchedulePostRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    try:
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id=payload.post_id,
            target_account_ids=payload.target_account_ids,
            scheduled_at=payload.scheduled_at,
            business_id=business.id,
            db=db,
            custom_image_url=payload.custom_image_url,
        )
        return [_build_job_response(j, db) for j in jobs]

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as exc:
        logger.exception("Scheduling post failed")
        raise HTTPException(status_code=500, detail=f"Failed to schedule post: {exc}") from exc


@router.get("/jobs/{job_id}/status", response_model=PublishingJobResponse)
def get_job_status(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    job = db.query(PublishJob).filter(
        PublishJob.id == job_id,
        PublishJob.business_id == business.id,
    ).first()

    if not job:
        raise HTTPException(status_code=404, detail="Publishing job not found")

    return _build_job_response(job, db)


@router.get("/posts/{post_id}/publishing-history", response_model=PostPublishingHistoryResponse)
def get_post_history(
    post_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    business = _get_business_or_404(db, current_user)
    post = db.query(Post).filter(Post.id == post_id, Post.business_id == business.id).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    overall_status, jobs, logs = publishing_scheduler_service.get_post_publishing_history(
        post_id=post_id,
        business_id=business.id,
        db=db,
    )

    job_responses = [_build_job_response(j, db) for j in jobs]
    log_responses = [PublishingLogResponse.model_validate(l) for l in logs]

    return PostPublishingHistoryResponse(
        post_id=post_id,
        overall_status=overall_status,
        jobs=job_responses,
        logs=log_responses,
    )


@router.get("/jobs/{job_id}/stream-status")
async def stream_job_status(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Server-Sent Events (SSE) streaming endpoint for real-time publishing status updates.
    """
    business = _get_business_or_404(db, current_user)
    job = db.query(PublishJob).filter(
        PublishJob.id == job_id,
        PublishJob.business_id == business.id,
    ).first()

    if not job:
        raise HTTPException(status_code=404, detail="Publishing job not found")

    async def event_generator():
        last_status = None
        for _ in range(60):  # Stream for up to 60 seconds
            db.refresh(job)
            current_status = job.status
            if current_status != last_status:
                last_status = current_status
                data = {
                    "job_id": job.id,
                    "status": job.status,
                    "platform_post_id": job.platform_post_id,
                    "error_message": job.error_message,
                    "updated_at": job.updated_at.isoformat() if job.updated_at else None,
                }
                yield f"data: {json.dumps(data)}\n\n"

                if current_status in ("PUBLISHED", "FAILED"):
                    break
            await asyncio.sleep(1.0)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
