import io
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.meta_config import meta_settings

# Configure valid test key and app secret for tests
meta_settings.token_encryption_key = Fernet.generate_key().decode()
meta_settings.meta_app_secret = "test_meta_secret_key_123"

from app.db import Base
from app.models import User, Business, Post
from app.meta_models import SocialAccount, PublishJob, PublishingLog, utcnow
from app.core.token_encryption import encrypt_token
from app.services.publishing_scheduler_service import publishing_scheduler_service
from app.workers.publishing_worker import publishing_worker
from tests.mocks.mock_meta_api import MockMetaAPIResponseFactory


class PublishingSchedulerAndWorkerTests(unittest.TestCase):

    def setUp(self):
        # Enable local dev image hosting explicitly for unit tests
        meta_settings.allow_local_image_dev = True

        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

        # Create user & business
        self.user = User(id="u1", email="user@test.com", password_hash="hash")
        self.business = Business(id="b1", user_id="u1", business_name="Test Bakery", sector="Food")

        # Create Post
        self.post = Post(
            id="post-100",
            business_id="b1",
            caption="Fresh croissants available!",
            hashtags=["#Bakery", "#Coffee"],
            cta="Order now",
            image_prompt="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
            status="approved",
            ai_model_used="gemini-2.5-flash",
        )

        # Create Social Account
        self.social_acc = SocialAccount(
            id="sa-1",
            business_id="b1",
            platform="instagram",
            account_id="ig_12345",
            account_name="@testbakery",
            encrypted_access_token=encrypt_token("valid_page_access_token"),
            is_active=True,
        )

        self.db.add_all([self.user, self.business, self.post, self.social_acc])
        self.db.commit()

    def tearDown(self):
        meta_settings.allow_local_image_dev = False
        self.db.close()
        self.engine.dispose()

    def test_schedule_creation_sets_pipeline_status(self):
        future_time = utcnow() + timedelta(hours=2)
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=future_time,
            business_id="b1",
            db=self.db,
        )

        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.status, "SCHEDULED")
        self.assertEqual(job.platform, "instagram")
        self.assertIn("Fresh croissants available!", job.caption_text)
        self.assertIn("#Bakery", job.caption_text)
        self.assertEqual(self.post.status, "scheduled")

    def test_due_jobs_persisted_and_queried(self):
        past_time = utcnow() - timedelta(minutes=10)
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=past_time,
            business_id="b1",
            db=self.db,
        )
        self.assertEqual(jobs[0].status, "QUEUED")

        due_jobs = publishing_scheduler_service.get_due_jobs(self.db)
        self.assertEqual(len(due_jobs), 1)
        self.assertEqual(due_jobs[0].id, jobs[0].id)

    def test_custom_https_image_url_validation(self):
        # Valid HTTPS public image URL
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=None,
            business_id="b1",
            db=self.db,
            custom_image_url="https://picsum.photos/800/800",
        )
        self.assertEqual(jobs[0].image_url, "https://picsum.photos/800/800")

        # Insecure HTTP URL must be rejected
        with self.assertRaises(ValueError) as ctx:
            publishing_scheduler_service.create_publish_jobs(
                post_id="post-100",
                target_account_ids=["sa-1"],
                scheduled_at=None,
                business_id="b1",
                db=self.db,
                custom_image_url="http://insecure-image.com/pic.jpg",
            )
        self.assertIn("https:// scheme", str(ctx.exception))

    def test_concurrent_workers_claiming_same_job(self):
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=None,
            business_id="b1",
            db=self.db,
        )
        job_id = jobs[0].id

        db_session_worker_1 = self.Session()
        db_session_worker_2 = self.Session()

        try:
            claimed_by_w1 = publishing_scheduler_service.claim_next_due_job(db_session_worker_1)
            claimed_by_w2 = publishing_scheduler_service.claim_next_due_job(db_session_worker_2)

            self.assertIsNotNone(claimed_by_w1)
            self.assertEqual(claimed_by_w1.id, job_id)
            self.assertIsNone(claimed_by_w2)  # Second worker gets None because job is now PUBLISHING
        finally:
            db_session_worker_1.close()
            db_session_worker_2.close()

    def test_stale_job_without_container_recovers_to_queued(self):
        stale_job = PublishJob(
            id="stale-job-1",
            post_id="post-100",
            business_id="b1",
            social_account_id="sa-1",
            platform="instagram",
            status="PUBLISHING",
            container_id=None,  # No container created yet -> safe to retry
            image_url="https://picsum.photos/800/800",
            caption_text="Test",
            updated_at=utcnow() - timedelta(minutes=15),
        )
        self.db.add(stale_job)
        self.db.commit()

        claimed = publishing_scheduler_service.claim_next_due_job(self.db)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.id, "stale-job-1")
        self.assertEqual(claimed.status, "PUBLISHING")

    def test_stale_job_with_container_requires_reconciliation(self):
        stale_job = PublishJob(
            id="stale-job-2",
            post_id="post-100",
            business_id="b1",
            social_account_id="sa-1",
            platform="instagram",
            status="PUBLISHING",
            container_id="cont_already_created_999",  # Container was created -> ambiguous outcome, requires reconciliation
            image_url="https://picsum.photos/800/800",
            caption_text="Test",
            updated_at=utcnow() - timedelta(minutes=15),
        )
        self.db.add(stale_job)
        self.db.commit()

        # claim_next_due_job should transition stale job with container to REQUIRES_RECONCILIATION
        publishing_scheduler_service.claim_next_due_job(self.db)
        refreshed = self.db.query(PublishJob).get("stale-job-2")
        self.assertEqual(refreshed.status, "REQUIRES_RECONCILIATION")

    def test_instagram_worker_resumes_persisted_container_id_on_restart(self):
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=None,
            business_id="b1",
            db=self.db,
            custom_image_url="https://picsum.photos/800/800",
        )
        job = jobs[0]
        job_id = job.id

        # Simulate worker interruption after container ID was persisted in DB
        job.container_id = "pre_persisted_container_456"
        job.status = "QUEUED"
        self.db.commit()

        status_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_status_response("FINISHED"))
        pub_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_media_publish_response("m_resumed_789"))

        with patch("urllib.request.urlopen", side_effect=[status_resp, pub_resp]) as urlopen_mock:
            success = publishing_worker.process_single_job(job_id, self.db)

        self.assertTrue(success)
        refreshed = self.db.query(PublishJob).get(job_id)
        self.assertEqual(refreshed.status, "PUBLISHED")
        self.assertEqual(refreshed.platform_post_id, "m_resumed_789")
        self.assertEqual(refreshed.container_id, "pre_persisted_container_456")

        # Verify create_instagram_container endpoint was NOT requested because container_id was pre-persisted
        called_urls = [str(call.args[0]) if hasattr(call.args[0], '__str__') else "" for call in urlopen_mock.call_args_list]
        for url in called_urls:
            self.assertNotIn("/media", url)

    def test_worker_processes_job_to_published(self):
        jobs = publishing_scheduler_service.create_publish_jobs(
            post_id="post-100",
            target_account_ids=["sa-1"],
            scheduled_at=None,
            business_id="b1",
            db=self.db,
        )
        job_id = jobs[0].id

        cont_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_creation_response("c1"))
        status_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_status_response("FINISHED"))
        pub_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_media_publish_response("m100"))

        with patch("urllib.request.urlopen", side_effect=[cont_resp, status_resp, pub_resp]):
            success = publishing_worker.process_single_job(job_id, self.db)

        self.assertTrue(success)
        refreshed_job = self.db.query(PublishJob).filter(PublishJob.id == job_id).first()
        self.assertEqual(refreshed_job.status, "PUBLISHED")
        self.assertEqual(refreshed_job.platform_post_id, "m100")
        self.assertEqual(self.post.status, "published")


if __name__ == "__main__":
    unittest.main()
