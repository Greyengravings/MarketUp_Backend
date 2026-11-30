import base64
import os
import uuid
import logging
import urllib.parse
import ipaddress
import socket
from typing import Optional

from app.core.meta_config import meta_settings

logger = logging.getLogger(__name__)


def validate_public_https_url(url_str: str, allow_local_dev: Optional[bool] = None) -> str:
    """
    Rigorously validates that a URL is a secure, publicly accessible HTTPS destination.
    Performs DNS resolution and inspects all resolved IP addresses to explicitly reject:
    - Private IP ranges (RFC 1918, RFC 4193, etc.)
    - Loopback addresses (127.0.0.1, ::1)
    - Link-local and multicast addresses
    - Unspecified and reserved addresses
    - Local/internal hostnames (.local, .internal, localhost) unless allow_local_dev is explicitly enabled.
    - Embedded credentials and insecure HTTP schemes.
    """
    if not url_str or not isinstance(url_str, str):
        raise ValueError("Image URL is required")

    is_dev_mode = allow_local_dev if allow_local_dev is not None else meta_settings.allow_local_image_dev

    stripped = url_str.strip()
    parsed = urllib.parse.urlparse(stripped)

    # 1. Scheme validation
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("Invalid image URL: missing valid hostname")

    is_local_host = hostname.lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or hostname.endswith(".local") or hostname.endswith(".internal")

    if is_local_host:
        if not is_dev_mode:
            raise ValueError(f"Security rejection: Local or internal hostname '{hostname}' is prohibited in production")
        if scheme not in ("http", "https"):
            raise ValueError("Invalid image URL: local development URLs must use http or https scheme")
    else:
        if scheme != "https":
            raise ValueError("Invalid image URL: production publishing requires secure https:// scheme")

    # 2. Credential rejection
    if parsed.username or parsed.password:
        raise ValueError("Invalid image URL: embedded credentials are not allowed")

    # 3. Direct IP or DNS Resolution IP validation
    ips_to_check = []
    try:
        direct_ip = ipaddress.ip_address(hostname)
        ips_to_check.append(direct_ip)
    except ValueError:
        if is_local_host and is_dev_mode:
            return parsed.geturl()

        try:
            addr_info = socket.getaddrinfo(hostname, None)
            for item in addr_info:
                sockaddr = item[4]
                ip_str = sockaddr[0]
                ips_to_check.append(ipaddress.ip_address(ip_str))
        except socket.gaierror as dns_err:
            raise ValueError(f"Invalid image URL: DNS resolution failed for hostname '{hostname}': {dns_err}") from dns_err

    # 4. Enforce security constraints on all resolved IP addresses
    for ip in ips_to_check:
        if is_local_host and is_dev_mode:
            continue

        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_reserved
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(f"Security rejection: Image URL resolves to prohibited IP address range ({ip})")

    return parsed.geturl()


class ImageHostingService:
    """
    Service responsible for serving post images at publicly accessible HTTP/HTTPS URLs.
    Meta Graph API servers require images to be hosted on public URLs during publication.
    """
    def __init__(self, storage_dir: str = None, public_base_url: str = None):
        self.storage_dir = os.path.abspath(storage_dir or meta_settings.media_storage_dir)
        self.public_base_url = (public_base_url or meta_settings.media_public_base_url).rstrip("/")
        os.makedirs(self.storage_dir, exist_ok=True)

    def prepare_public_image_url(self, image_source: str, filename_prefix: str = "post") -> str:
        """
        Converts base64 image data or local paths into a publicly accessible HTTP URL.
        If image_source is already a public HTTP/HTTPS URL, it validates it.
        """
        if not image_source:
            raise ValueError("Image source is required for Meta publishing")

        stripped = image_source.strip()
        if stripped.startswith("http://") or stripped.startswith("https://"):
            return validate_public_https_url(stripped, allow_local_dev=meta_settings.allow_local_image_dev)

        # Handle Data URL base64 format (e.g. data:image/png;base64,iVBORw0KGgo...)
        if "base64," in stripped:
            header, base64_data = stripped.split("base64,", 1)
            ext = "png"
            if "jpeg" in header or "jpg" in header:
                ext = "jpg"
            elif "webp" in header:
                ext = "webp"

            file_name = f"{filename_prefix}_{uuid.uuid4().hex[:12]}.{ext}"
            file_path = os.path.join(self.storage_dir, file_name)

            try:
                image_bytes = base64.b64decode(base64_data)
                with open(file_path, "wb") as f:
                    f.write(image_bytes)
                logger.info(f"Saved base64 image to local media host: {file_path}")
            except Exception as e:
                logger.error(f"Failed to decode base64 image: {e}")
                raise ValueError(f"Invalid base64 image data: {e}")

            url = f"{self.public_base_url}/public/media/{file_name}"
            return validate_public_https_url(url, allow_local_dev=meta_settings.allow_local_image_dev)

        # If it's a local file path on disk
        if os.path.isfile(stripped):
            ext = os.path.splitext(stripped)[1].lstrip(".") or "png"
            file_name = f"{filename_prefix}_{uuid.uuid4().hex[:12]}.{ext}"
            file_path = os.path.join(self.storage_dir, file_name)

            with open(stripped, "rb") as src, open(file_path, "wb") as dst:
                dst.write(src.read())

            url = f"{self.public_base_url}/public/media/{file_name}"
            return validate_public_https_url(url, allow_local_dev=meta_settings.allow_local_image_dev)

        ValueError("Unsupported image format. Must be an HTTPS/HTTP URL, local file, or base64 data URL.")


image_hosting_service = ImageHostingService()
