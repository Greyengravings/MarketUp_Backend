import json
import time
import logging
import urllib.parse
import urllib.request
import urllib.error
from typing import Dict, Any, Tuple, Optional

from app.core.meta_config import meta_settings

logger = logging.getLogger(__name__)


class MetaPublishingError(Exception):
    """Custom exception raised for Meta Graph API publishing failures."""
    def __init__(self, message: str, error_code: int = None, error_subcode: int = None, status_code: int = 400):
        super().__init__(message)
        self.error_code = error_code
        self.error_subcode = error_subcode
        self.status_code = status_code


class MetaPublishingService:
    """
    Service implementing official Meta Graph API v22.0 publishing workflows for:
    1. Instagram Professional Accounts (3-step Container API: Create -> Poll Status -> Publish)
    2. Facebook Pages (Photo Publishing API)
    """

    def _http_request(self, method: str, url: str, data: Dict[str, Any] = None) -> Dict[str, Any]:
        headers = {
            "User-Agent": "MarketUp-Publisher/1.0",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        encoded_data = None
        if data:
            encoded_data = urllib.parse.urlencode(data).encode("utf-8")

        req = urllib.request.Request(url, data=encoded_data, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8")
            logger.error(f"Meta Graph API publishing error {err.code}")
            err_code = None
            err_subcode = None
            error_msg = body
            try:
                parsed = json.loads(body)
                err_dict = parsed.get("error", {})
                error_msg = err_dict.get("message", body)
                err_code = err_dict.get("code")
                err_subcode = err_dict.get("error_subcode")
            except Exception:
                pass
            raise MetaPublishingError(
                message=f"Meta publishing failed ({err.code}): {error_msg}",
                error_code=err_code,
                error_subcode=err_subcode,
                status_code=err.code,
            ) from err
        except Exception as err:
            logger.error("Meta API network connection failure")
            raise MetaPublishingError(f"Network error connecting to Meta API: {err}", status_code=502) from err

    # ---------- Instagram Publishing Workflow ----------
    def create_instagram_container(self, ig_user_id: str, access_token: str, image_url: str, caption: str) -> str:
        """
        Step 1: Create Instagram Media Container.
        POST /{ig-user-id}/media
        """
        url = f"{meta_settings.meta_graph_base_url}/{meta_settings.meta_api_version}/{ig_user_id}/media"
        payload = {
            "image_url": image_url,
            "caption": caption,
            "access_token": access_token,
        }
        res = self._http_request("POST", url, data=payload)
        container_id = res.get("id")
        if not container_id:
            raise MetaPublishingError("Instagram container creation returned no container ID")
        return container_id

    def check_instagram_container_status(self, container_id: str, access_token: str) -> Tuple[str, str]:
        """
        Step 2: Check Status of Container.
        GET /{container-id}?fields=status_code,status
        Returns: (status_code, status_message)
        """
        params = {
            "fields": "status_code,status",
            "access_token": access_token,
        }
        url = f"{meta_settings.meta_graph_base_url}/{meta_settings.meta_api_version}/{container_id}?{urllib.parse.urlencode(params)}"
        res = self._http_request("GET", url)
        return res.get("status_code", "UNKNOWN"), res.get("status", "")

    def publish_instagram_container(self, ig_user_id: str, access_token: str, container_id: str) -> str:
        """
        Step 3: Publish Container.
        POST /{ig-user-id}/media_publish
        """
        url = f"{meta_settings.meta_graph_base_url}/{meta_settings.meta_api_version}/{ig_user_id}/media_publish"
        payload = {
            "creation_id": container_id,
            "access_token": access_token,
        }
        res = self._http_request("POST", url, data=payload)
        media_id = res.get("id")
        if not media_id:
            raise MetaPublishingError("Instagram media publish call returned no media ID")
        return media_id

    def execute_instagram_publish_workflow(
        self,
        ig_user_id: str,
        access_token: str,
        image_url: str,
        caption: str,
        existing_container_id: Optional[str] = None,
        max_status_polls: int = 10,
        poll_interval_sec: float = 3.0,
    ) -> Tuple[str, str]:
        """
        Executes full 3-step Instagram publishing pipeline.
        If existing_container_id is provided, skips step 1 and resumes polling/publishing existing container.
        Returns: (published_media_id, container_id)
        """
        if existing_container_id:
            logger.info(f"Resuming existing Instagram container {existing_container_id}...")
            container_id = existing_container_id
        else:
            # Step 1: Create Container
            logger.info(f"Creating Instagram container for IG user {ig_user_id}...")
            container_id = self.create_instagram_container(ig_user_id, access_token, image_url, caption)

        # Step 2: Poll Container Status until FINISHED
        for attempt in range(1, max_status_polls + 1):
            status_code, status_msg = self.check_instagram_container_status(container_id, access_token)
            logger.info(f"Container {container_id} status check #{attempt}: {status_code} ({status_msg})")

            if status_code == "FINISHED":
                break
            elif status_code in ("ERROR", "EXPIRED"):
                raise MetaPublishingError(f"Instagram media processing failed: {status_code} - {status_msg}")

            time.sleep(poll_interval_sec)
        else:
            raise MetaPublishingError(f"Instagram media container processing timed out after {max_status_polls} attempts")

        # Step 3: Publish
        logger.info(f"Publishing Instagram container {container_id}...")
        media_id = self.publish_instagram_container(ig_user_id, access_token, container_id)
        return media_id, container_id

    # ---------- Facebook Page Photo Publishing Workflow ----------
    def execute_facebook_page_publish(
        self,
        page_id: str,
        access_token: str,
        image_url: str,
        caption: str,
    ) -> str:
        """
        Publishes photo post directly to Facebook Page.
        POST /{page-id}/photos
        """
        logger.info(f"Publishing photo to Facebook Page {page_id}...")
        url = f"{meta_settings.meta_graph_base_url}/{meta_settings.meta_api_version}/{page_id}/photos"
        payload = {
            "url": image_url,
            "caption": caption,
            "access_token": access_token,
        }
        res = self._http_request("POST", url, data=payload)
        post_id = res.get("post_id") or res.get("id")
        if not post_id:
            raise MetaPublishingError("Facebook photo publish call returned no post ID")
        return str(post_id)


meta_publishing_service = MetaPublishingService()
