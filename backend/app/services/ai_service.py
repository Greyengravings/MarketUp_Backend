
import base64
import logging
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.core.config import settings
from app.schemas import GenerateContentRequest

logger = logging.getLogger(__name__)


class GeminiAPIError(Exception):
    """Kept under the existing name to avoid breaking router imports."""
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _clean(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _slug(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "", value.lower())
    return value[:24] or "business"


def _build_image_prompt(request: GenerateContentRequest) -> str:
    business = request.business_profile
    colors = ", ".join(business.brand_colors or []) or "professional, balanced colors"
    business_name = _clean(business.business_name) or "local business"
    sector = _clean(business.sector)
    sub_sector = _clean(business.sub_sector)
    description = _clean(business.description)
    audience = _clean(business.target_audience)
    personality = _clean(business.brand_personality)
    occasion = _clean(request.occasion)
    post_type = _clean(request.post_type) or "social media promotional post"
    goal = _clean(request.goal) or "brand awareness"

    details = [
        f"Create a premium visual for {business_name}, a business in {sector} {sub_sector}.",
        f"Business description: {description}." if description else "",
        f"Target audience: {audience}." if audience else "",
        f"Brand personality: {personality}." if personality else "",
        f"Campaign occasion: {occasion}." if occasion else "",
        f"Post format: {post_type}. Campaign goal: {goal}.",
        f"Use this brand colour palette: {colors}.",
        "Create a polished, visually striking social media advertisement.",
        "Use professional lighting, strong composition, realistic details and premium commercial photography.",
        "Keep the main subject clear and visually prominent.",
        "Do not generate text, letters, captions, watermarks, logos or typography.",
        "Square 1:1 composition, suitable for Instagram and Facebook."
    ]
    return " ".join(part for part in details if part)


def _build_caption(request: GenerateContentRequest) -> str:
    business = request.business_profile
    name = _clean(business.business_name) or "Our Business"
    description = _clean(business.description)
    sector = _clean(business.sub_sector) or _clean(business.sector) or "our services"
    occasion = _clean(request.occasion)
    tone = (_clean(request.tone) or _clean(business.tone_of_voice) or "professional").lower()

    opening = f"{occasion} is a great time to discover {name}!" if occasion else f"Discover {name}!"
    if description:
        middle = description.rstrip(".") + "."
    else:
        middle = f"We are here to help you with {sector}."

    if "friendly" in tone or "casual" in tone:
        ending = "We would love to hear from you!"
    elif "luxury" in tone or "premium" in tone:
        ending = "Experience quality and attention to detail with us."
    else:
        ending = "Connect with us to know more."

    return f"{opening} {middle} {ending}"


def _build_hashtags(request: GenerateContentRequest) -> list[str]:
    business = request.business_profile
    candidates = [
        f"#{_slug(_clean(business.business_name))}",
        f"#{_slug(_clean(business.sector))}",
        f"#{_slug(_clean(business.sub_sector))}",
        "#SmallBusiness",
        "#ShopLocal",
        "#IndiaBusiness",
        "#SupportLocal",
        "#BrandAwareness",
    ]

    result = []
    for tag in candidates:
        if tag.lower() not in [item.lower() for item in result]:
            result.append(tag)
        if len(result) == 7:
            break
    return result


def _call_colab_image(prompt: str) -> str:
    api_url = _clean(settings.colab_image_api_url).rstrip("/")
    api_secret = _clean(settings.colab_image_api_secret)

    if not api_url:
        raise RuntimeError("COLAB_IMAGE_API_URL is missing in Render environment variables.")
    if not api_secret:
        raise RuntimeError("COLAB_IMAGE_API_SECRET is missing in Render environment variables.")

    if api_url.endswith("/generate"):
        endpoint = api_url
    else:
        endpoint = f"{api_url}/generate"

    payload = {
        "prompt": prompt,
        "steps": 4
    }

    image_request = Request(
        endpoint,
        data=__import__("json").dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_secret}",
        },
        method="POST",
    )

    try:
        with urlopen(image_request, timeout=240) as response:
            image_bytes = response.read()
            content_type = response.headers.get("Content-Type", "").split(";")[0].lower()

        if content_type != "image/png":
            raise RuntimeError(
                f"Colab returned an unexpected content type: {content_type or 'unknown'}"
            )
        if not image_bytes:
            raise RuntimeError("Colab returned an empty image.")

        encoded = base64.b64encode(image_bytes).decode("ascii")
        return f"data:image/png;base64,{encoded}"

    except HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")[:500]
        logger.error("Colab image API returned HTTP %s: %s", exc.code, error_body)
        raise RuntimeError(f"Colab image generation failed (HTTP {exc.code}).") from exc
    except (URLError, TimeoutError) as exc:
        logger.exception("Could not connect to Colab image API")
        raise RuntimeError(
            "Could not reach the Colab image server. Check that the Colab runtime and tunnel are running."
        ) from exc


def generate_post_content(
    request: GenerateContentRequest,
    api_key: str | None = None
) -> dict:
    """
    Generates post copy locally using templates and generates the image
    directly through the SDXL Turbo model running in Google Colab.
    Gemini is not called.
    """
    business = request.business_profile

    caption = _build_caption(request)
    hashtags = _build_hashtags(request) if request.include_hashtags else []
    cta = (
        _clean(business.preferred_cta) or "Get in touch with us today!"
        if request.include_cta
        else ""
    )

    image_prompt = ""
    generated_image = None

    if request.include_image_prompt:
        image_prompt = _build_image_prompt(request)
        logger.info("Sending image generation request directly to Colab SDXL Turbo")
        generated_image = _call_colab_image(image_prompt)

    reel_idea = None
    if request.include_reel_idea:
        name = _clean(business.business_name) or "the business"
        reel_idea = (
            f"Create a short behind-the-scenes video showcasing {name}, "
            "its products or services, and the experience it offers."
        )

    return {
        "caption": caption,
        "hashtags": hashtags,
        "cta": cta,
        "image_prompt": image_prompt,
        "generated_image": generated_image,
        "reel_idea": reel_idea,
        "business_id": business.id,
        "model_used": "SDXL Turbo - Google Colab"
    }
