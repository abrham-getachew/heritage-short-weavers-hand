"""Remote model APIs, kept apart from stage logic: Cloudflare Workers AI images and Gemini TTS.

Every attempt (success or failure) is logged to runs.jsonl by `call_with_retries`.
Stages decide *whether* to call (caching); this module decides *how*.
"""

from __future__ import annotations

import base64
import io
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

from pipeline import utils

TIMEOUT_S = 180
MAX_ATTEMPTS = 3
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


def http_post(session: requests.Session, url: str, *, headers: dict, json_body: dict | None = None,
              files: dict | None = None) -> requests.Response:
    """POST and translate transport/HTTP failures into ApiError with a retryable flag."""
    try:
        resp = session.post(url, headers=headers, json=json_body, files=files, timeout=TIMEOUT_S,
                            verify=utils.requests_verify())
    except requests.exceptions.SSLError as exc:
        raise ApiError(f"TLS error (corporate proxy?). Set SSL_VERIFY in .env: {exc}", None, False) from exc
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ApiError(f"{type(exc).__name__}: {exc}", None, True) from exc
    if resp.status_code != 200:
        ra = resp.headers.get("Retry-After", "")
        raise ApiError(f"HTTP {resp.status_code}: {resp.text[:400]}", resp.status_code,
                       resp.status_code in RETRYABLE_STATUS,
                       float(ra) if ra.replace(".", "", 1).isdigit() else None)
    return resp


@dataclass
class CallContext:
    """What every runs.jsonl line for this call needs."""
    stage: str
    provider: str
    model: str
    parameters: dict[str, Any]
    seed: int | None = None
    shot_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def call_with_retries(ctx: CallContext, fn: Callable[[], Any], *, sleep: Callable[[float], None] = time.sleep,
                      max_attempts: int = MAX_ATTEMPTS) -> tuple[Any, float, int]:
    """Run fn() with retries/backoff. Logs each failed attempt; returns (result, latency_s, attempt).
    The caller logs the success line because only it knows the output path and cost."""
    for attempt in range(1, max_attempts + 1):
        with utils.Stopwatch() as sw:
            try:
                result = fn()
                error = None
            except ApiError as exc:
                error = exc
        if error is None:
            return result, sw.elapsed, attempt
        utils.log_run(stage=ctx.stage, provider=ctx.provider, model=ctx.model, shot_id=ctx.shot_id,
                      parameters=ctx.parameters, seed=ctx.seed, latency_s=sw.elapsed, status="error",
                      cost_usd=None, cost_basis="failed request", error=str(error),
                      extra={**ctx.extra, "attempt": attempt, "http_status": error.status})
        if not error.retryable or attempt == max_attempts:
            raise error
        sleep(min(error.retry_after or 2 ** attempt, 60))
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Cloudflare Workers AI images
# ---------------------------------------------------------------------------

CF_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
CF_MODELS = {
    "flux-2-klein-4b": "@cf/black-forest-labs/flux-2-klein-4b",
    "flux-1-schnell": "@cf/black-forest-labs/flux-1-schnell",
}
KLEIN_REF_MAX_SIDE = 500      # reference images must be smaller than 512x512
SCHNELL_MAX_PROMPT = 2048


@dataclass
class ImageResult:
    data: bytes                 # JPEG bytes
    width: int
    height: int
    model: str                  # full @cf/... id actually used
    seed_sent: int | None
    cost_usd: float | None
    cost_basis: str
    parameters: dict[str, Any]
    latency_s: float = 0.0
    attempt: int = 1


def _image_from_response(resp: requests.Response) -> bytes:
    ctype = resp.headers.get("Content-Type", "")
    if ctype.startswith("image/"):
        return resp.content
    try:
        body = resp.json()
    except ValueError as exc:
        raise ApiError(f"non-JSON response ({ctype or 'no content-type'})", resp.status_code, True) from exc
    if body.get("success") is False:
        raise ApiError(f"API reported failure: {body.get('errors')}", resp.status_code, False)
    result = body.get("result") if isinstance(body.get("result"), dict) else body
    b64 = result.get("image") if isinstance(result, dict) else None
    if not b64:
        raise ApiError(f"response has no image field (keys: {list(body)})", resp.status_code, True)
    if b64.startswith("data:"):
        b64 = b64.split(",", 1)[1]
    return base64.b64decode(b64)


def _as_jpeg(data: bytes) -> tuple[bytes, int, int]:
    """Validate the image and return (JPEG bytes, width, height). Re-encodes only if not already JPEG."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            w, h, fmt = img.width, img.height, img.format
            if fmt == "JPEG":
                return data, w, h
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=95)
            return buf.getvalue(), w, h
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"response was not a decodable image: {exc}", None, True) from exc


def reference_bytes(path) -> bytes:
    """Downscale a reference image so its longest side is < 512 px (Workers AI FLUX.2 limit)."""
    from PIL import Image
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((KLEIN_REF_MAX_SIDE, KLEIN_REF_MAX_SIDE))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        return buf.getvalue()


def generate_image(session: requests.Session, *, model_key: str, prompt: str, width: int, height: int,
                   seed: int | None, references: list[bytes], stage: str, shot_id: str | None,
                   guidance: float | None = None, sleep: Callable[[float], None] = time.sleep) -> ImageResult:
    env = utils.require_env("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN")
    model = CF_MODELS[model_key]
    url = CF_URL.format(account=env["CLOUDFLARE_ACCOUNT_ID"], model=model)
    headers = {"Authorization": f"Bearer {env['CLOUDFLARE_API_TOKEN']}"}

    if model_key == "flux-2-klein-4b":
        # Multipart form, even without images. Fields: prompt, width, height, seed, guidance, input_image_0..3.
        params: dict[str, Any] = {"prompt": prompt, "width": width, "height": height, "seed": seed,
                                  "reference_images": len(references)}
        if guidance is not None:
            params["guidance"] = guidance
        files: dict[str, Any] = {"prompt": (None, prompt), "width": (None, str(width)),
                                 "height": (None, str(height))}
        if seed is not None:
            files["seed"] = (None, str(seed))
        if guidance is not None:
            files["guidance"] = (None, str(guidance))
        for i, ref in enumerate(references[:4]):
            files[f"input_image_{i}"] = (f"ref_{i}.jpg", ref, "image/jpeg")

        def do() -> bytes:
            return _image_from_response(http_post(session, url, headers=headers, files=files))
        seed_sent = seed
    else:
        # FLUX.1 schnell: JSON body, prompt + steps only. It rejects `seed` (HTTP 400, see FAILURES.md)
        # and has no width/height (returns 1024x1024), and cannot take reference images.
        p = prompt[:SCHNELL_MAX_PROMPT]
        params = {"prompt": p, "steps": 4}

        def do() -> bytes:
            return _image_from_response(http_post(session, url, headers=headers, json_body=params))
        seed_sent = None

    ctx = CallContext(stage=stage, provider="cloudflare-workers-ai", model=model, parameters=params,
                      seed=seed_sent, shot_id=shot_id)

    def do_and_check() -> tuple[bytes, int, int]:
        return _as_jpeg(do())

    (jpeg, w, h), latency, attempt = call_with_retries(ctx, do_and_check, sleep=sleep)
    price = utils.PRICES[model]
    if model_key == "flux-2-klein-4b":
        in_tiles = len(references[:4])          # each reference is < 512x512, i.e. one tile
        out_tiles = utils.tiles_512(w, h)
        cost = in_tiles * price["per_input_512_tile"] + out_tiles * price["per_output_512_tile"]
        basis = f"{in_tiles} input + {out_tiles} output 512-tiles (Workers AI list price)"
    else:
        tiles = utils.tiles_512(w, h)
        cost = tiles * price["per_512_tile"] + 4 * price["per_step"]
        basis = f"{tiles} tiles + 4 steps (Workers AI list price)"
    return ImageResult(jpeg, w, h, model, seed_sent, cost, basis, params, latency, attempt)


# ---------------------------------------------------------------------------
# Gemini TTS (Interactions API)
# ---------------------------------------------------------------------------

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


def _find_audio_b64(node: Any) -> str | None:
    """Locate base64 audio in an Interactions response (steps[].content[] with type=audio),
    or in a legacy generateContent response (candidates[].content.parts[].inlineData.data)."""
    if isinstance(node, dict):
        if node.get("type") == "audio" and isinstance(node.get("data"), str):
            return node["data"]
        inline = node.get("inlineData") or node.get("inline_data")
        if isinstance(inline, dict) and isinstance(inline.get("data"), str):
            return inline["data"]
        for v in node.values():
            found = _find_audio_b64(v)
            if found:
                return found
    elif isinstance(node, list):
        for v in reversed(node):  # the model output comes last
            found = _find_audio_b64(v)
            if found:
                return found
    return None


def pcm_to_wav(pcm: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def gemini_tts(session: requests.Session, *, text: str, model: str, voice: str, style: str | None,
               shot_id: str | None, stage: str = "narration",
               sleep: Callable[[float], None] = time.sleep) -> tuple[bytes, float, int, dict]:
    """Return (wav_bytes, latency_s, attempt, logged_parameters)."""
    env = utils.require_env("GEMINI_API_KEY")
    content: dict[str, Any] = {"type": "text", "text": text}
    if style:
        content["annotations"] = [{"type": "speech_metadata", "style": style}]
    body = {
        "model": model,
        "input": [{"type": "user_input", "content": [content]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }
    headers = {"x-goog-api-key": env["GEMINI_API_KEY"], "Content-Type": "application/json"}
    params = {"voice": voice, "style": style, "text": text, "text_chars": len(text)}
    ctx = CallContext(stage=stage, provider="google-gemini-api", model=model, parameters=params, shot_id=shot_id)

    def do() -> bytes:
        resp = http_post(session, GEMINI_URL, headers=headers, json_body=body)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ApiError("non-JSON response from Gemini", resp.status_code, True) from exc
        b64 = _find_audio_b64(payload)
        if not b64:
            raise ApiError(f"no audio in Gemini response: {json.dumps(payload)[:300]}", resp.status_code, True)
        audio = base64.b64decode(b64)
        return audio if audio[:4] == b"RIFF" else pcm_to_wav(audio)  # default is audio/wav; L16 if configured

    wav, latency, attempt = call_with_retries(ctx, do, sleep=sleep)
    return wav, latency, attempt, params
