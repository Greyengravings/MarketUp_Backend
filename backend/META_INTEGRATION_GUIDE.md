# MarketUp Meta Social Media Publishing & Scheduling Integration Guide

This guide documents the architecture, database schema, Meta Developer App configuration, environment variables, background worker deployment, testing workflows, security validation, and future cloud image storage roadmap for MarketUp's Meta publishing feature.

---

## 1. Overview & Architecture

The Meta publishing system enables MarketUp users to connect their Instagram Professional (Business/Creator) and Facebook Page accounts, schedule posts for future publication, or publish AI-generated content (images, captions, CTAs, hashtags) immediately using official Meta Graph API v27.0 workflows.

```
[ MarketUp Android App ]
          │
          ▼  (JWT Bearer)
[ FastAPI Backend / Routers ]
   ├── /api/meta/oauth (OAuth authorization & Account discovery with DB-backed Nonce validation)
   ├── /api/social/publish-now & /api/social/schedule
   └── /api/social/jobs/{id}/status & /api/social/posts/{id}/publishing-history
          │
          ▼
[ Database (SQLAlchemy) ] ── (Persistent Queue: APPROVED -> SCHEDULED -> QUEUED -> PUBLISHING -> PUBLISHED/FAILED/REQUIRES_RECONCILIATION)
          │
          ▼
[ Publishing Worker Service ] (Atomic Job Claiming & Instagram Container Persistence)
   ├── Token Decryption (Fernet AES)
   ├── Image Validation (DNS-resolved IP Inspection & HTTPS Enforcement)
   └── Meta Graph API v27.0 Client
          │
          ├─────────────────────────────────────────┐
          ▼                                         ▼
[ Instagram Graph API v27.0 ]             [ Facebook Graph API v27.0 ]
 1. POST /{ig_id}/media (Container -> persisted in DB immediately)
 2. GET /{container_id} (Poll Status)
 3. POST /{ig_id}/media_publish
```

---

## 2. Security, Persistent Nonces & Token Encryption

1. **Fernet Token Encryption**:
   - Access tokens (Meta Page Access Tokens) are encrypted at rest using **Fernet AES-128-CBC**.
   - No default/fallback keys or insecure ciphers are permitted. `TOKEN_ENCRYPTION_KEY` must be configured in the environment.

2. **Persistent OAuth Nonces & Business Ownership**:
   - OAuth `state` payloads include `business_id`, `user_id`, UTC timestamp `t`, a random 16-byte hex `nonce`, and an HMAC-SHA256 signature generated with `META_APP_SECRET`.
   - `META_APP_SECRET` is strictly required. No hardcoded fallback secret is used.
   - Nonces are consumed and stored atomically in the database (`oauth_nonces` table), guaranteeing replay attack protection across multiple backend instances and server restarts.
   - Callback routes verify that `business.user_id == user_id` before saving connected accounts (rejecting mismatches with HTTP 403 Forbidden).

### Key Generation
Generate a secure 32 url-safe base64-encoded key:
```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Configure variables in your environment `.env` file:
```env
META_APP_ID=your_meta_app_id
META_APP_SECRET=your_meta_app_secret
TOKEN_ENCRYPTION_KEY=RStvN9_aB8Tl0NlMM2y__sAOIfU8CiujGuNJhEOoZqc=
ALLOW_LOCAL_IMAGE_DEV=false
```

---

## 3. Meta Developer Application Setup & Permissions

To publish to Instagram Professional accounts and Facebook Pages, register an application in the [Meta for Developers Portal](https://developers.facebook.com/).

### Prerequisites
- **Instagram Professional Account**: Instagram account must be converted to a **Business** or **Creator** profile.
- **Facebook Page Connection**: The Instagram Professional account must be linked to a Facebook Page owned or managed by the user.

### Required Meta API Scopes
1. `instagram_basic`: Read basic Instagram account details (ID, username, profile pic).
2. `instagram_content_publish`: Create containers and publish photos/carousels to Instagram.
3. `pages_show_list`: Retrieve Facebook Pages managed by the logged-in user.
4. `pages_read_engagement`: Access Page metadata and status.
5. `pages_manage_posts`: Publish photo posts to Facebook Pages.
6. `business_management`: Read connected business assets and linked Instagram accounts.

### OAuth Redirect URI Configuration
In Meta Developer Dashboard -> **Facebook Login Settings** -> **Valid OAuth Redirect URIs**, add:
```
http://localhost:8000/api/meta/oauth/callback
https://your-production-domain.com/api/meta/oauth/callback
```

---

## 4. Database Models & Pipeline Lifecycle

### Pipeline Job Lifecycle Statuses
1. `APPROVED`: Post approved by user, ready for scheduling or immediate publishing.
2. `SCHEDULED`: Job stored in database with future `scheduled_at` timestamp.
3. `QUEUED`: Job due or marked for immediate publishing, waiting for worker execution.
4. `PUBLISHING`: Worker actively processing Meta Graph API container creation and publishing.
5. `PUBLISHED`: Successfully published to platform; `platform_post_id` recorded.
6. `FAILED`: Publishing failed after maximum retries (`max_retries = 3`); `error_message` recorded.
7. `REQUIRES_RECONCILIATION`: Ambiguous outcome after publish request transmission; manual reconciliation required to prevent duplicate posting.

### Database Tables
- `oauth_nonces`: Persistent one-time token replay prevention storage.
- `social_accounts`: Stores connected Instagram and Facebook Page accounts with encrypted Page Access Tokens.
- `publish_jobs`: Stores scheduled and immediate publication jobs, target platforms, public image URLs, container IDs, formatted captions, statuses, and platform post IDs.
- `publishing_logs`: Immutable audit log tracking state transitions and error details.

---

## 5. Worker Deployment, Atomic Job Claiming & Stale Recovery

The background worker uses **atomic database job claiming** (`claim_next_due_job`) to prevent duplicate execution across multi-instance worker deployments:

```sql
UPDATE publish_jobs
SET status='PUBLISHING', updated_at=:now
WHERE id=:id AND status IN ('SCHEDULED', 'QUEUED');
```

- **Instagram Container Persistence**: Container IDs are persisted to `PublishJob.container_id` immediately upon creation in Step 1, before polling or publishing. Worker crashes or restarts resume publishing using the persisted container ID.
- **Ambiguous Outcome Recovery**: If a worker crashes or times out *after* transmitting a publish request (such as Facebook `/photos`), the job is marked `REQUIRES_RECONCILIATION` rather than being blindly retried, avoiding duplicate posts.

---

## 6. Image Handling, DNS Security & Limitations

### DNS-Resolved IP Validation
- Image URL validation (`validate_public_https_url`) uses `socket.getaddrinfo` to resolve domain names and inspect **all** resolved IP addresses.
- It explicitly rejects loopback (`127.0.0.1`, `::1`), private IP ranges (`10.x`, `192.168.x`, `172.16.x`), link-local (`169.254.x.x`), reserved, and multicast addresses. Mixed DNS results containing any prohibited IP are rejected.
- **Local Dev Isolation**: Localhost/127.0.0.1 URLs are rejected in production unless `ALLOW_LOCAL_IMAGE_DEV=true` is explicitly configured for local testing.

### DNS Rebinding & TOCTOU Limitation
- *Security Note*: While the application validates DNS at request time, Meta Graph API servers fetch image URLs independently over Meta's own network infrastructure. Because of Time-of-Check to Time-of-Use (TOCTOU) and DNS rebinding, application-layer DNS validation cannot prevent Meta's subsequent resolvers from interacting with external targets. Production environments should host assets on dedicated, hardened public content delivery networks (CDNs).

---

## 7. Testing Instructions

### Automated Unit Tests (Mocked Meta API)
Run tests in backend virtual environment:
```bash
cd backend/backend
venv/bin/python -m unittest tests/test_image_validation.py tests/test_meta_oauth.py tests/test_meta_publishing.py tests/test_publishing_scheduler.py
```

### Live Test with Public Image URL
When testing live Meta publishing with real Facebook Pages or Instagram Professional accounts:
1. Obtain real Meta authorization code via `/api/meta/oauth/authorize`.
2. Send `POST /api/social/publish-now`:
```json
{
  "post_id": "your_post_uuid",
  "target_account_ids": ["your_connected_social_account_id"],
  "custom_image_url": "https://picsum.photos/800/800"
}
```
3. Check status via `GET /api/social/jobs/{job_id}/status`.
