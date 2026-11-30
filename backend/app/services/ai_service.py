
import base64
import json
import logging
import re
import time
from datetime import date
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.core.config import settings
from app.schemas import GenerateContentRequest

logger = logging.getLogger(__name__)

GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

SYSTEM_PROMPT = """You are MarketUp's AI social media copywriter for small Indian businesses.
You write concise, warm, locally-flavoured social media posts that match a business's brand voice.

You MUST respond with exactly one valid JSON object.
Do not include markdown fences, explanations, preambles, or text outside the JSON.

Follow this structure exactly:
{
  "caption": "string, 2-4 sentences, engaging, no hashtags inside it",
  "hashtags": ["#tag1", "#tag2", "5 to 8 relevant hashtags"],
  "cta": "short call to action",
  "image_prompt": "a descriptive prompt for generating a branded social media image",
  "reel_idea": "a short video idea, or an empty string when not requested"
}

All values must be valid JSON values. Escape quotation marks and special characters correctly.
"""


class GeminiAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _call_gemini(
    url: str,
    body: dict,
    api_key: str,
    timeout: int,
    max_attempts: int = 3,
) -> dict:
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    retryable_status_codes = (429, 500, 502, 503, 504)

    for attempt in range(max_attempts):
        gemini_request = Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urlopen(gemini_request, timeout=timeout) as response:
                response_data = json.loads(response.read().decode("utf-8"))

        except HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")[:1000]

            logger.warning(
                "Gemini request failed (attempt=%s/%s, http_status=%s, response=%s)",
                attempt + 1,
                max_attempts,
                exc.code,
                error_body,
            )

            if exc.code in retryable_status_codes and attempt + 1 < max_attempts:
                delay = 2 ** (attempt + 1)

                logger.info(
                    "Retrying Gemini after HTTP %s in %s seconds",
                    exc.code,
                    delay,
                )

                time.sleep(delay)
                continue

            raise GeminiAPIError(
                f"Gemini API request failed with HTTP status {exc.code}.",
                status_code=exc.code,
            ) from exc

        except (URLError, TimeoutError) as exc:
            logger.warning(
                "Gemini connection attempt %s/%s failed (%s)",
                attempt + 1,
                max_attempts,
                type(exc).__name__,
            )

            if attempt + 1 < max_attempts:
                delay = 2 ** attempt

                logger.info("Retrying Gemini request in %s seconds", delay)
                time.sleep(delay)
                continue

            raise GeminiAPIError(
                "Could not connect to the Gemini API."
            ) from exc

        except json.JSONDecodeError as exc:
            logger.error("Gemini returned a non-JSON API response")
            raise GeminiAPIError(
                "Gemini returned an invalid API response."
            ) from exc

        if not isinstance(response_data, dict):
            raise GeminiAPIError("Gemini returned an invalid response.")

        return response_data

    raise GeminiAPIError("Gemini request failed after all attempts.")


def _call_colab_image(prompt: str) -> str:
    api_url = settings.colab_image_api_url.strip().rstrip("/")
    api_secret = settings.colab_image_api_secret.strip()

    if not api_url or not api_secret:
        raise GeminiAPIError(
            "Colab image generation is not configured on the server."
        )

    body = {
        "prompt": (
            "Create one polished, square social media image based on this "
            "art direction. Use the business brand colors and visual identity. "
            "Create a professional, realistic, high-quality image. "
            "Do not add text, captions, watermarks, or logos:\n\n"
            f"{prompt.strip()}"
        ),
        "steps": 4,
    }

    image_request = Request(
        f"{api_url}/generate",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_secret}",
        },
        method="POST",
    )

    logger.info("Sending image-generation request to Colab SDXL Turbo")

    try:
        with urlopen(image_request, timeout=180) as response:
            image_bytes = response.read()
            mime_type = response.headers.get("Content-Type", "")

        if not mime_type.startswith("image/"):
            raise GeminiAPIError(
                "Colab returned an invalid image response."
            )

        encoded_image = base64.b64encode(image_bytes).decode("utf-8")

        logger.info(
            "Colab generated image successfully (mime_type=%s, bytes=%s)",
            mime_type,
            len(image_bytes),
        )

        return f"data:{mime_type};base64,{encoded_image}"

    except HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")[:500]

        logger.error(
            "Colab image request failed (http_status=%s, response=%s)",
            exc.code,
            error_body,
        )

        raise GeminiAPIError(
            f"Colab image generation failed with HTTP status {exc.code}.",
            status_code=exc.code,
        ) from exc

    except (URLError, TimeoutError) as exc:
        logger.error("Could not connect to Colab image API: %s", exc)

        raise GeminiAPIError(
            "Could not connect to the Colab image-generation server."
        ) from exc


def _parse_post_json(raw_text: str) -> dict:
    cleaned = raw_text.strip()

    cleaned = re.sub(
        r"^```(?:json)?\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()

    for index, character in enumerate(cleaned):
        if character != "{":
            continue

        try:
            data, _ = decoder.raw_decode(cleaned[index:])
            if isinstance(data, dict):
                logger.warning(
                    "Recovered JSON object from Gemini response with extra text."
                )
                return data
        except json.JSONDecodeError:
            continue

    logger.error(
        "Gemini post JSON parsing failed (response_length=%s)",
        len(raw_text),
    )
    raise GeminiAPIError("Gemini returned malformed post content.")


def _build_user_prompt(request: GenerateContentRequest) -> str:
    business = request.business_profile

    occasion_line = (
        f"Occasion / theme to write about: {request.occasion}."
        if request.occasion
        else (
            f"No specific occasion was given — pick something naturally relevant "
            f"for today ({date.today().isoformat()}) for this type of business "
            f"(e.g. a seasonal angle, a general trust/quality angle, "
            f"or a light promotional angle)."
        )
    )

    colors = (
        ", ".join(business.brand_colors)
        if business.brand_colors
        else "not specified"
    )

    tone = request.tone or business.tone_of_voice or "Professional"
    post_type = request.post_type or "social media post"
    goal = request.goal or "Brand Awareness"

    return f"""Business name: {business.business_name}
Owner: {business.owner_name or "not specified"}
Sector: {business.sector} / {business.sub_sector or "n/a"}
Description: {business.description or "n/a"}
Location/address: {business.address or "n/a"}
Target audience: {business.target_audience or "not specified"}
Brand personality: {business.brand_personality or "not specified"}
Brand colors: {colors}
Post type: {post_type}
Tone: {tone}
Campaign goal: {goal}
{occasion_line}

Include hashtags: {request.include_hashtags}
Include a call to action: {request.include_cta}
Include an image prompt: {request.include_image_prompt}
Include a reel idea: {request.include_reel_idea}
Preferred call to action: {business.preferred_cta or "choose one that fits"}
Social handles: {business.social_handles or "not specified"}

Write one social media post for this business following the JSON schema exactly."""


def generate_post_content(
    request: GenerateContentRequest,
    api_key: Optional[str] = None,
) -> dict:
    """Generate branded social media content and optionally an image."""

    provider_api_key = api_key or settings.api_key

    if not provider_api_key:
        raise RuntimeError(
            "No API key was provided. Add one in the app or configure API_KEY on the server."
        )

    model = settings.gemini_model
    url = GEMINI_API_URL.format(model=quote(model, safe=""))

    body = {
        "systemInstruction": {
            "parts": [{"text": SYSTEM_PROMPT}]
        },
        "contents": [
            {"parts": [{"text": _build_user_prompt(request)}]}
        ],
        "generationConfig": {
            "maxOutputTokens": 1200,
            "responseMimeType": "application/json",
        },
    }

    logger.info(
        "Starting Gemini content generation (model=%s)",
        model,
    )

    response_data = _call_gemini(
        url,
        body,
        provider_api_key,
        timeout=75,
    )

    candidates = response_data.get("candidates") or []

    if not candidates:
        block_reason = (
            response_data.get("promptFeedback") or {}
        ).get("blockReason")

        logger.warning(
            "Gemini returned no candidates (block_reason=%s)",
            block_reason,
        )

        raise GeminiAPIError(
            f"Gemini did not generate a response "
            f"(block reason: {block_reason or 'unknown'})."
        )

    candidate = candidates[0]
    parts = (candidate.get("content") or {}).get("parts") or []

    raw_text = "".join(
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and isinstance(part.get("text"), str)
    ).strip()

    if not raw_text:
        finish_reason = candidate.get("finishReason", "unknown")

        raise GeminiAPIError(
            f"Gemini returned no text content "
            f"(finish reason: {finish_reason})."
        )

    data = _parse_post_json(raw_text)

    caption = data.get("caption")

    if not isinstance(caption, str) or not caption.strip():
        raise GeminiAPIError(
            "Gemini response did not include a valid caption."
        )

    hashtags = data.get("hashtags", [])

    if not isinstance(hashtags, list):
        hashtags = []

    cta = data.get("cta", "")

    if not isinstance(cta, str):
        cta = ""

    profile = request.business_profile

    image_prompt = (
        data.get("image_prompt", "")
        if request.include_image_prompt
        else ""
    )

    if not isinstance(image_prompt, str):
        image_prompt = ""

    generated_image = None

    if request.include_image_prompt:
        if not image_prompt.strip():
            raise GeminiAPIError(
                "Gemini response did not include an image prompt."
            )

        generated_image = _call_colab_image(image_prompt)

    reel_idea = data.get("reel_idea", "")

    if not isinstance(reel_idea, str):
        reel_idea = ""

    return {
        "caption": caption.strip(),
        "hashtags": hashtags if request.include_hashtags else [],
        "cta": cta if request.include_cta else "",
        "image_prompt": image_prompt,
        "generated_image": generated_image,
        "reel_idea": reel_idea if request.include_reel_idea else None,
        "business_id": profile.id,
        "model_used": model,
    }
