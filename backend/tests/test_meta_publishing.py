import io
import unittest
from unittest.mock import patch

from app.services.meta_publishing_service import meta_publishing_service, MetaPublishingError
from tests.mocks.mock_meta_api import MockMetaAPIResponseFactory


class MetaPublishingServiceTests(unittest.TestCase):

    def test_instagram_3_step_publishing_workflow(self):
        container_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_creation_response("cont_777"))
        status_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_status_response("FINISHED"))
        publish_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_media_publish_response("ig_media_999"))

        with patch("urllib.request.urlopen", side_effect=[container_resp, status_resp, publish_resp]):
            media_id, container_id = meta_publishing_service.execute_instagram_publish_workflow(
                ig_user_id="ig_user_123",
                access_token="page_token_abc",
                image_url="http://localhost:8000/public/media/post_1.png",
                caption="Special Sale Today! #MarketUp",
                max_status_polls=3,
                poll_interval_sec=0.01,
            )

        self.assertEqual(container_id, "cont_777")
        self.assertEqual(media_id, "ig_media_999")

    def test_instagram_publishing_fails_when_container_status_is_error(self):
        container_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_creation_response("cont_777"))
        error_status_resp = io.BytesIO(MockMetaAPIResponseFactory.ig_container_status_response("ERROR", "Image aspect ratio unsupported"))

        with patch("urllib.request.urlopen", side_effect=[container_resp, error_status_resp]):
            with self.assertRaises(MetaPublishingError) as ctx:
                meta_publishing_service.execute_instagram_publish_workflow(
                    ig_user_id="ig_user_123",
                    access_token="page_token_abc",
                    image_url="http://localhost:8000/public/media/post_1.png",
                    caption="Caption",
                    max_status_polls=3,
                    poll_interval_sec=0.01,
                )

        self.assertIn("ERROR", str(ctx.exception))

    def test_facebook_page_photo_publishing(self):
        fb_resp = io.BytesIO(MockMetaAPIResponseFactory.fb_photo_publish_response("fb_post_888"))

        with patch("urllib.request.urlopen", return_value=fb_resp):
            post_id = meta_publishing_service.execute_facebook_page_publish(
                page_id="page_123",
                access_token="page_token_abc",
                image_url="http://localhost:8000/public/media/post_1.png",
                caption="Facebook Post Caption",
            )

        self.assertEqual(post_id, "fb_post_888")


if __name__ == "__main__":
    unittest.main()
