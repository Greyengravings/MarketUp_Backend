import unittest
import socket
from unittest.mock import patch
from app.services.image_hosting_service import validate_public_https_url
from app.core.meta_config import meta_settings


class ImageUrlValidationTests(unittest.TestCase):

    def setUp(self):
        meta_settings.allow_local_image_dev = False

    def tearDown(self):
        meta_settings.allow_local_image_dev = False

    def test_valid_https_url(self):
        url = "https://picsum.photos/800/800"
        self.assertEqual(validate_public_https_url(url, allow_local_dev=False), url)

    def test_rejects_insecure_http_for_external_domains(self):
        url = "http://example.com/image.jpg"
        with self.assertRaises(ValueError) as ctx:
            validate_public_https_url(url, allow_local_dev=False)
        self.assertIn("https:// scheme", str(ctx.exception))

    def test_rejects_embedded_credentials(self):
        url = "https://user:secret@example.com/image.jpg"
        with self.assertRaises(ValueError) as ctx:
            validate_public_https_url(url, allow_local_dev=False)
        self.assertIn("embedded credentials", str(ctx.exception))

    def test_rejects_missing_hostname(self):
        url = "https:///path/to/image.jpg"
        with self.assertRaises(ValueError) as ctx:
            validate_public_https_url(url, allow_local_dev=False)
        self.assertIn("missing valid hostname", str(ctx.exception))

    def test_rejects_loopback_private_local_internal_in_production(self):
        prohibited_urls = [
            "https://127.0.0.1/image.jpg",
            "https://10.0.0.1/image.jpg",
            "https://192.168.1.1/image.jpg",
            "https://172.16.0.5/image.jpg",
            "https://169.254.169.254/image.jpg",
            "https://0.0.0.0/image.jpg",
            "https://[::1]/image.jpg",
            "https://localhost/image.jpg",
            "https://mydevice.local/image.jpg",
            "https://service.internal/image.jpg",
        ]
        for url in prohibited_urls:
            with self.assertRaises(ValueError) as ctx:
                validate_public_https_url(url, allow_local_dev=False)
            self.assertTrue(
                "prohibited" in str(ctx.exception).lower() or "local" in str(ctx.exception).lower(),
                f"Expected security rejection for {url}, got: {ctx.exception}"
            )

    def test_allows_localhost_only_when_explicitly_enabled_for_dev(self):
        url = "http://localhost:8000/public/media/test.png"
        meta_settings.allow_local_image_dev = True
        validated = validate_public_https_url(url, allow_local_dev=True)
        self.assertEqual(validated, url)

    @patch("socket.getaddrinfo")
    def test_dns_resolution_security_checks(self, mock_getaddrinfo):
        # 1. Hostname resolving to public IP -> Allowed
        mock_getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
        self.assertEqual(validate_public_https_url("https://public-domain.com/img.jpg", allow_local_dev=False), "https://public-domain.com/img.jpg")

        # 2. Hostname resolving to 127.0.0.1 -> Rejected
        mock_getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]
        with self.assertRaises(ValueError):
            validate_public_https_url("https://dns-rebinding-loopback.com/img.jpg", allow_local_dev=False)

        # 3. Hostname resolving to 10.x.x.x -> Rejected
        mock_getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.5.5.5', 443))]
        with self.assertRaises(ValueError):
            validate_public_https_url("https://dns-rebinding-private.com/img.jpg", allow_local_dev=False)

        # 4. HTTPS .local and .internal resolving to private/loopback IP -> Rejected
        for bad_domain in ["https://mydevice.local/img.jpg", "https://service.internal/img.jpg"]:
            mock_getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.50', 443))]
            with self.assertRaises(ValueError):
                validate_public_https_url(bad_domain, allow_local_dev=False)

        # 5. Mixed public and private DNS results -> Rejected (if any IP is private)
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.0.1', 443))
        ]
        with self.assertRaises(ValueError):
            validate_public_https_url("https://mixed-dns.com/img.jpg", allow_local_dev=False)

        # 6. DNS resolution failure -> Rejected
        mock_getaddrinfo.side_effect = socket.gaierror("Name or service not known")
        with self.assertRaises(ValueError):
            validate_public_https_url("https://nonexistent-domain-xyz.com/img.jpg", allow_local_dev=False)


if __name__ == "__main__":
    unittest.main()
