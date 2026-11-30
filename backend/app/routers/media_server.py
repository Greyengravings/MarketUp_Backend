import os
import logging
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.core.meta_config import meta_settings

router = APIRouter(prefix="/public", tags=["media-server"])
logger = logging.getLogger(__name__)


@router.get("/media/{filename}")
def serve_hosted_media(filename: str):
    """
    Publicly serves generated post images for Meta Graph API container creation & photo uploads.
    """
    storage_dir = os.path.abspath(meta_settings.media_storage_dir)
    file_path = os.path.abspath(os.path.join(storage_dir, filename))

    # Security check: prevent directory traversal attacks
    if not file_path.startswith(storage_dir):
        raise HTTPException(status_code=403, detail="Access denied")

    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Media file not found")

    ext = os.path.splitext(filename)[1].lower()
    media_type = "image/png"
    if ext in (".jpg", ".jpeg"):
        media_type = "image/jpeg"
    elif ext == ".webp":
        media_type = "image/webp"

    return FileResponse(path=file_path, media_type=media_type)
