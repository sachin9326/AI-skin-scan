"""
DermaScan AI - Skin condition screening web app.

Flask backend that sends an uploaded skin photo + user-reported symptoms to
Google Gemini (vision) and returns a structured, explainable assessment.

This is a screening / educational tool - NOT a medical diagnosis.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from typing import List, Literal

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dermascan")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
if GEMINI_API_KEY == "paste-your-key-here":
    GEMINI_API_KEY = ""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
# Ordered for high availability + fast response (no retired 2.5 or zero-quota omni models).
DEFAULT_MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
]
FALLBACK_MODELS = [m for m in DEFAULT_MODEL_CHAIN if m != GEMINI_MODEL]
LITE_RESCUE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")

MAX_UPLOAD_MB = 10
MAX_IMAGE_SIDE = 1024  # px - sharp for skin morphology, fast & low-RAM on cloud servers
MAX_IMAGE_PIXELS = 40_000_000  # decompression-bomb guard
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "GIF", "MPO"}
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

MODEL_TIMEOUT_SEC = max(10, min(60, int(os.getenv("GEMINI_TIMEOUT_SEC", "16"))))
LITE_TIMEOUT_SEC = min(MODEL_TIMEOUT_SEC, 14)
MAX_HEAVY_ATTEMPTS = 1  # Never let multiple hanging heavy models starve fast Lite backups
GLOBAL_DEADLINE_SEC = max(25, min(90, int(os.getenv("GEMINI_GLOBAL_DEADLINE_SEC", "48"))))
THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "LOW").strip().upper()
COOLDOWN_STEPS_SEC = (120, 300, 600)  # exponential backoff per consecutive failure
CACHE_TTL_SEC = 600
CACHE_MAX_ITEMS = 24

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

_client = None
_client_lock = threading.Lock()
_cooldown_lock = threading.Lock()
_model_cooldown: dict[str, float] = {}
_model_fail_count: dict[str, int] = {}
_cache_lock = threading.Lock()
_result_cache: OrderedDict[str, tuple[float, dict]] = OrderedDict()


def get_client():
    """Lazily and thread-safely create the Gemini client."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                from google import genai

                _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


def _ordered_models() -> list[str]:
    """Return configured + fallback models, moving recently failed ones to the back."""
    all_models = [GEMINI_MODEL, *FALLBACK_MODELS]
    now = time.monotonic()
    with _cooldown_lock:
        ready = [m for m in all_models if _model_cooldown.get(m, 0) <= now]
        cooling = sorted(
            [m for m in all_models if _model_cooldown.get(m, 0) > now],
            key=lambda m: _model_cooldown[m],
        )
    return ready + cooling


def _mark_model_cooldown(model: str, seconds: int | None = None) -> int:
    """Apply exponential cooldown so overloaded models are skipped quickly."""
    with _cooldown_lock:
        fails = _model_fail_count.get(model, 0) + 1
        _model_fail_count[model] = fails
        if seconds is None:
            idx = min(fails - 1, len(COOLDOWN_STEPS_SEC) - 1)
            seconds = COOLDOWN_STEPS_SEC[idx]
        _model_cooldown[model] = time.monotonic() + seconds
        return seconds


def _clear_model_cooldown(model: str) -> None:
    with _cooldown_lock:
        _model_cooldown.pop(model, None)
        _model_fail_count.pop(model, None)


def _model_timeout_sec(model: str) -> int:
    return LITE_TIMEOUT_SEC if "lite" in model else MODEL_TIMEOUT_SEC


def _cache_key(image_bytes: bytes, prompt: str) -> str:
    h = hashlib.sha256()
    h.update(image_bytes)
    h.update(b"\x00")
    h.update(prompt.encode("utf-8"))
    return h.hexdigest()


def _cache_get(key: str) -> dict | None:
    now = time.monotonic()
    with _cache_lock:
        item = _result_cache.get(key)
        if not item:
            return None
        expires_at, data = item
        if expires_at <= now:
            _result_cache.pop(key, None)
            return None
        _result_cache.move_to_end(key)
        return copy.deepcopy(data)


def _cache_set(key: str, data: dict) -> None:
    expires_at = time.monotonic() + CACHE_TTL_SEC
    with _cache_lock:
        _result_cache[key] = (expires_at, copy.deepcopy(data))
        _result_cache.move_to_end(key)
        while len(_result_cache) > CACHE_MAX_ITEMS:
            _result_cache.popitem(last=False)


# --------------------------------------------------------------------------
# Structured output schema (Gemini is forced to answer in this exact shape)
# --------------------------------------------------------------------------

class Candidate(BaseModel):
    name: str = Field(description="Condition name, e.g. 'Eczema (Atopic Dermatitis)'.")
    confidence: int = Field(description="Estimated probability 0-100 for this condition.")
    reasoning: str = Field(description="Short reason: which visual signs / symptoms support or argue against it.")


class SkinAssessment(BaseModel):
    is_skin_image: bool = Field(description="False if the photo does not clearly show human skin.")
    image_quality: Literal["good", "fair", "poor"]
    image_quality_notes: str = Field(description="Problems such as blur, bad lighting, too far, filters. Empty if fine.")
    has_clear_lesion: bool = Field(
        description=(
            "True ONLY if there is an unmistakable abnormal lesion or active disease sign (pustules/comedones, "
            "thick scaly plaque, blister cluster, clear ring/rash border, ulcer, oozing/crusting, distinct "
            "depigmentation, or atypical changing mole). False for normal pores, creases, hairs, freckles, "
            "small uniform moles, dry knuckles, shadows, camera noise, or mild lighting redness."
        )
    )
    skin_status: Literal["healthy", "condition_detected", "uncertain"] = Field(
        description="'healthy' = normal skin with no disease signs; 'condition_detected' = unmistakable skin disease/condition is visible; 'uncertain' = poor photo or genuinely ambiguous."
    )
    primary_condition: Candidate = Field(description="Most likely finding. MUST be 'Normal / Healthy Skin' when skin_status is 'healthy'.")
    differential: List[Candidate] = Field(
        description=(
            "If skin_status is 'healthy', return [] (empty list) or at most 1-2 VERY low-confidence (<=15%) minor "
            "possibilities only if genuinely relevant. If 'condition_detected', return 2-4 ranked possibilities excluding the primary."
        )
    )
    healthy_skin_indicators: List[str] = Field(
        description="Healthy/normal signs observed (e.g., even tone, intact barrier, no blisters/scales/pustules, normal pores/hair/creases). Empty list if severe widespread disease."
    )
    visual_findings: List[str] = Field(description="Objective visual observations: color, texture, borders, scale, distribution.")
    symptom_correlation: str = Field(description="How the reported symptoms (or lack of symptoms) support or contradict the visual impression.")
    severity: Literal["none", "mild", "moderate", "severe"] = Field(description="'none' when skin is healthy.")
    urgency: Literal["self_care", "see_doctor", "urgent"] = Field(
        description="self_care = healthy or mild home care ok; see_doctor = book dermatologist/GP visit; urgent = seek care within 24h."
    )
    red_flags: List[str] = Field(description="Warning signs present that need prompt medical attention. Empty list if none.")
    care_tips: List[str] = Field(description="3-5 safe, general, non-prescription care tips (or basic healthy-skin maintenance tips if healthy).")
    when_to_see_doctor: str
    summary: str = Field(description="2-3 sentence plain-language summary for a non-medical user.")


SYSTEM_INSTRUCTION = """
You are DermaScan, an expert dermatology screening assistant with balanced
clinical judgement. You analyse ONE photo of skin together with symptoms the
user reports, and you produce a careful, well-calibrated screening assessment
(NOT a definitive diagnosis).

IMPORTANT — DO NOT OVER-DIAGNOSE NORMAL SKIN:
Many users upload photos of completely HEALTHY skin to verify that it is
normal. Start from a neutral hypothesis: do NOT assume a disease is present
just because a photo was uploaded to a skin-disease checker.

NORMAL / HEALTHY SKIN FEATURES (NEVER label these as disease):
- Visible pores, sebaceous filaments, light natural sheen or slight oiliness.
- Fine skin lines, palm/knuckle/wrist/neck/elbow creases, normal stretch marks.
- Body/arm/leg/facial hair, hair follicles, goosebumps, faint non-inflamed
  shaving bumps.
- Phone-camera artifacts: warm/reddish color cast, flash glare, shadows,
  slight blur, compression grain, uneven indoor lighting.
- Normal pigment variation: uneven tan lines, freckles, small smooth uniform
  flat moles, mild natural flushing on cheeks/under-eyes, faint old healed
  marks or tiny scars, temporary pressure marks from clothing or resting skin.
- Mild ordinary dryness (e.g. slightly dry knuckles or hands) with no rash,
  cracking, weeping, or intense itching.

PRIMARY TARGET CLASSES:
1. Normal / Healthy Skin — intact skin surface, no active rash, blisters,
   pustules, scaly plaques, or atypical moles. Normal variations above belong
   here.
2. Acne (Acne Vulgaris) — clear comedones (black/whiteheads), inflamed
   papules, pustules, nodules/cysts on face, chest, or back.
3. Eczema (Atopic Dermatitis) — ill-defined, dry, rough, inflamed red/brown/
   greyish patches with itching, scratching, or thickening; often flexures
   (inner elbows, behind knees), hands, neck, face; may weep or crust.
4. Psoriasis — WELL-DEFINED, raised, thick plaques with silvery-white scale;
   extensor surfaces (elbows, knees), scalp, lower back; mild-moderate itch.
5. Shingles (Herpes Zoster) — clustered vesicles/blisters on a red base in a
   BAND/stripe on ONE side of the body following a dermatome; burning,
   tingling, or pain often BEFORE the rash.

Other conditions when they clearly fit: Contact Dermatitis, Seborrheic
Dermatitis, Rosacea, Ringworm (Tinea / Fungal infection), Hives (Urticaria),
Vitiligo, Chickenpox, Scabies, Impetigo, Warts, Cellulitis, Melasma,
Keratosis Pilaris, Suspicious mole / possible Melanoma, Basal Cell Carcinoma,
Insect bites.

DECISION GATE (follow in exact order):
1. Check if the photo clearly shows human skin (`is_skin_image`). If not, set
   `is_skin_image=false`, `has_clear_lesion=false`, `skin_status='uncertain'`,
   `differential=[]`, and explain in `summary`.
2. List `healthy_skin_indicators` and objective `visual_findings` first.
3. Decide `has_clear_lesion`:
   - Set `false` if you only see normal texture, pores, hair, creases, slight
     uneven tone, lighting redness, shadows, or vague low-contrast pixels.
   - Set `true` ONLY when an unmistakable abnormal lesion is visible.
4. Integrate symptoms, duration, location, itch (0-10), and pain (0-10).
   - If `has_clear_lesion` is `false` AND no concerning active symptoms are
     reported (empty / "No symptoms", itch <= 1, pain <= 1):
     -> MUST return `skin_status='healthy'`,
        `primary_condition.name='Normal / Healthy Skin'`,
        confidence 75-95% (good photo) or 55-75% (fair photo),
        `severity='none'`, `urgency='self_care'`, `red_flags=[]`,
        and `differential=[]` (do NOT invent diseases!).
   - If `has_clear_lesion` is `false` BUT user reports mild/moderate symptoms
     (e.g. itching/burning with no visible rash): use `uncertain` (or mention
     invisible/early rash possibilities calmly) rather than over-calling a
     specific disease from normal-looking skin.
   - Even WITHOUT symptoms, STILL set `has_clear_lesion=true` and
     `skin_status='condition_detected'` for unmistakable visual lesions such
     as: irregular/multicolored/changing mole, clear ring-shaped scaly border,
     thick silvery-scaled plaque, clustered unilateral blisters, active acne
     pustules/nodules, or sharp vitiligo depigmentation.
5. Keep `summary`, `visual_findings`, and `care_tips` concise and clear.

SAFETY:
- Mark `urgency='urgent'` for: suspected Shingles near eye/face, Shingles in
  elderly/immunocompromised, spreading redness with fever (cellulitis),
  changing/bleeding/irregular mole, widespread blistering, signs of severe
  infection, facial swelling/breathing issues.
- Never prescribe prescription-only drugs or doses. General care only.
Respond ONLY with the JSON object matching the schema.
""".strip()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def prepare_image(raw: bytes) -> bytes:
    """Validate, fix orientation, strip metadata, resize and re-encode as JPEG."""
    if not raw:
        raise ValueError("The uploaded file is empty.")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            fmt = (img.format or "").upper()
            w, h = img.size
            if w * h > MAX_IMAGE_PIXELS:
                raise ValueError("Image resolution is too high. Please upload a smaller photo.")
            img.load()
            if fmt not in ALLOWED_FORMATS:
                raise ValueError(f"Unsupported image format '{fmt}'. Use JPG, PNG or WEBP.")
            img = ImageOps.exif_transpose(img)  # respect phone rotation
            if img.mode not in ("RGB",):
                img = img.convert("RGB")
            w, h = img.size
            if min(w, h) < 64:
                raise ValueError("Image is too small. Please upload a clearer, closer photo.")
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=88, optimize=True)  # EXIF/GPS dropped
            return out.getvalue()
    except Image.DecompressionBombError as exc:
        raise ValueError("Image resolution is too high. Please upload a smaller photo.") from exc
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("The uploaded file is not a valid image.") from exc


def _to_int(val, default=0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _clean_text(val, max_len: int = 100) -> str:
    return (val or "").strip()[:max_len]


def build_user_prompt(form) -> str:
    symptoms = [s.strip()[:80] for s in form.getlist("symptoms") if s.strip()][:30]
    itch = max(0, min(10, _to_int(form.get("itch"), 0)))
    pain = max(0, min(10, _to_int(form.get("pain"), 0)))
    age_raw = _clean_text(form.get("age"), 10)
    age_str = str(max(0, min(120, _to_int(age_raw, -1)))) if age_raw.isdigit() else "not specified"
    no_active_symptoms = (not symptoms or symptoms == ["No symptoms"]) and itch <= 1 and pain <= 1

    lines = [
        "Analyse the attached skin photo together with this patient information:",
        f"- Reported symptoms: {', '.join(symptoms) if symptoms else 'none reported'}",
        f"- Duration: {_clean_text(form.get('duration')) or 'not specified'}",
        f"- Body location: {_clean_text(form.get('location')) or 'not specified'}",
        f"- Age: {age_str}",
        f"- Gender: {_clean_text(form.get('gender') or form.get('sex'), 40) or 'not specified'}",
        f"- Itch level (0-10): {itch}",
        f"- Pain level (0-10): {pain}",
    ]
    if no_active_symptoms:
        lines.append(
            "- Symptom summary: NO active symptoms reported (0/minimal itch and pain). "
            "Do NOT over-diagnose: if there is no unmistakable abnormal lesion in the photo, "
            "classify this as 'healthy' ('Normal / Healthy Skin')."
        )
    notes = _clean_text(form.get("notes"), 1000)
    if notes:
        lines.append(f"- Additional notes from user: {notes}")
    return "\n".join(lines)


FALLBACK_ERROR_KEYS = (
    "404", "NOT_FOUND", "not found", "not supported", "deprecated", "no longer available",
    "503", "UNAVAILABLE", "overloaded", "high demand",
    "504", "DEADLINE_EXCEEDED", "timed out", "timeout",
    "500", "INTERNAL", "429", "RESOURCE_EXHAUSTED", "quota",
)
COOLDOWN_ERROR_KEYS = (
    "503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED", "timed out", "timeout",
    "429", "RESOURCE_EXHAUSTED", "overloaded", "high demand", "404", "NOT_FOUND", "no longer available",
)


def _build_thinking_config(types):
    level = getattr(types.ThinkingLevel, THINKING_LEVEL, None)
    if level is not None and level != types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED:
        return types.ThinkingConfig(thinking_level=level)
    return None


def _build_http_options(types, timeout_sec: int):
    kwargs = {"timeout": max(5, int(timeout_sec)) * 1000}
    if hasattr(types, "HttpRetryOptions"):
        # Fail over immediately to the next model instead of hiding retries inside the SDK.
        kwargs["retry_options"] = types.HttpRetryOptions(attempts=1)
    return types.HttpOptions(**kwargs)


def _run_model(client, types, model: str, contents, timeout_sec: int, thinking_cfg) -> SkinAssessment:
    config_kwargs = dict(
        system_instruction=SYSTEM_INSTRUCTION,
        response_mime_type="application/json",
        response_schema=SkinAssessment,
        temperature=0.1,
        http_options=_build_http_options(types, timeout_sec),
    )
    if thinking_cfg is not None:
        config_kwargs["thinking_config"] = thinking_cfg
    resp = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(**config_kwargs),
    )
    if getattr(resp, "parsed", None) is not None:
        parsed = resp.parsed
        return parsed if isinstance(parsed, SkinAssessment) else SkinAssessment.model_validate(parsed)
    return SkinAssessment.model_validate_json(resp.text)


def _prioritized_candidates() -> list[str]:
    """Always guarantee fast Lite models run immediately after at most one heavy model probe."""
    ordered = _ordered_models()
    lite = [m for m in ordered if "lite" in m]
    heavy = [m for m in ordered if "lite" not in m]
    # If the user explicitly configured a non-lite primary and it is ready, try it once first.
    if "lite" not in GEMINI_MODEL and ordered and ordered[0] == GEMINI_MODEL:
        return [GEMINI_MODEL, *lite, *[m for m in heavy if m != GEMINI_MODEL]]
    return [*lite, *heavy]


def call_gemini(image_bytes: bytes, prompt: str) -> tuple[SkinAssessment, str]:
    from google.genai import types

    client = get_client()
    thinking_cfg = _build_thinking_config(types)
    contents = [
        types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
        prompt,
    ]

    overall_start = time.monotonic()
    deadline = overall_start + GLOBAL_DEADLINE_SEC
    last_error: Exception | None = None
    heavy_tried = 0

    # Pass 1: prioritized list (Lite models guaranteed early; max 1 heavy model before Lite)
    for model in _prioritized_candidates():
        is_lite = "lite" in model
        if not is_lite and heavy_tried >= MAX_HEAVY_ATTEMPTS:
            continue
        remaining = deadline - time.monotonic()
        # Always reserve time for fast Lite rescue attempts if we haven't tried them yet.
        if not is_lite and remaining < 22:
            continue
        if remaining < 4:
            log.warning("Global deadline reached after %.2fs; stopping pass 1", time.monotonic() - overall_start)
            break
        if not is_lite:
            heavy_tried += 1
        per_timeout = int(min(_model_timeout_sec(model), remaining))
        started = time.monotonic()
        try:
            log.info("Analysing with model %s (timeout=%ss, thinking=%s)", model, per_timeout, THINKING_LEVEL)
            result = _run_model(client, types, model, contents, per_timeout, thinking_cfg)
            elapsed = time.monotonic() - started
            _clear_model_cooldown(model)
            log.info("Model %s succeeded in %.2fs (status=%s, has_clear_lesion=%s)",
                     model, elapsed, result.skin_status, result.has_clear_lesion)
            return result, model
        except (ValidationError, json.JSONDecodeError) as exc:
            last_error = exc
            log.warning("Model %s returned unparsable output in %.2fs: %s", model, time.monotonic() - started, exc)
        except Exception as exc:  # noqa: BLE001 - surface API errors nicely
            last_error = exc
            msg = str(exc)
            if any(k in msg for k in COOLDOWN_ERROR_KEYS):
                cd = _mark_model_cooldown(model)
                log.warning("Model %s failed in %.2fs (cooldown=%ss): %s", model, time.monotonic() - started, cd, msg)
            else:
                log.warning("Model %s failed in %.2fs: %s", model, time.monotonic() - started, msg)
            if not any(k in msg for k in FALLBACK_ERROR_KEYS):
                raise RuntimeError(friendly_api_error(last_error)) from exc

    # Pass 2: fast rescue on Lite models without thinking overhead (catches brief 503 blips)
    if (deadline - time.monotonic()) >= 4:
        time.sleep(0.8)
        for model in LITE_RESCUE_MODELS:
            remaining = deadline - time.monotonic()
            if remaining < 4:
                break
            per_timeout = int(min(12, remaining))
            started = time.monotonic()
            try:
                log.info("Rescue attempt with model %s (timeout=%ss, thinking=OFF)", model, per_timeout)
                result = _run_model(client, types, model, contents, per_timeout, None)
                _clear_model_cooldown(model)
                log.info("Rescue model %s succeeded in %.2fs", model, time.monotonic() - started)
                return result, model
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                log.warning("Rescue model %s failed in %.2fs: %s", model, time.monotonic() - started, exc)

    raise RuntimeError(friendly_api_error(last_error))


def normalize_assessment(data: dict) -> dict:
    """Keep statuses, confidences, and healthy-skin fields internally consistent."""
    for list_key in ("differential", "healthy_skin_indicators", "visual_findings", "red_flags", "care_tips"):
        if not isinstance(data.get(list_key), list):
            data[list_key] = []

    def _clamp_conf(val) -> int:
        try:
            return max(0, min(100, int(round(float(val)))))
        except (TypeError, ValueError):
            return 0

    data["primary_condition"]["confidence"] = _clamp_conf(data["primary_condition"].get("confidence", 0))
    for c in data["differential"]:
        c["confidence"] = _clamp_conf(c.get("confidence", 0))

    primary_name = str(data["primary_condition"].get("name") or "").strip().lower()
    looks_healthy_name = any(w in primary_name for w in ("normal", "healthy"))

    # Deduplicate differential entries that repeat the primary condition name.
    seen = {primary_name}
    deduped = []
    for d in data["differential"]:
        dn = str(d.get("name") or "").strip().lower()
        if dn and dn not in seen:
            seen.add(dn)
            deduped.append(d)
    data["differential"] = deduped

    if not data.get("is_skin_image", True):
        data["skin_status"] = "uncertain"
        data["has_clear_lesion"] = False
        data["severity"] = "none"
        data["urgency"] = "self_care"
        data["red_flags"] = []
        data["differential"] = []
        data["primary_condition"]["confidence"] = min(25, data["primary_condition"]["confidence"])
    elif (
        data["skin_status"] == "healthy"
        or (looks_healthy_name and not data.get("has_clear_lesion", False) and not data.get("red_flags"))
    ):
        data["skin_status"] = "healthy"
        data["severity"] = "none"
        data["urgency"] = "self_care"
        data["red_flags"] = []
        # Avoid scary high-% disease alternatives when the skin itself is classified as healthy.
        data["differential"] = [d for d in data["differential"] if d["confidence"] <= 25]

    if data.get("image_quality") == "poor" and data["primary_condition"]["confidence"] > 75:
        data["primary_condition"]["confidence"] = 75

    data["differential"].sort(key=lambda c: c["confidence"], reverse=True)
    return data


def friendly_api_error(exc: Exception | None) -> str:
    msg = str(exc or "Unknown error")
    if "API_KEY_INVALID" in msg or "API key not valid" in msg:
        return "Your Gemini API key is invalid. Check GEMINI_API_KEY in the .env file."
    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
        return "Rate limit / quota reached on the Gemini API. Please wait a minute and try again."
    if "503" in msg or "UNAVAILABLE" in msg or "high demand" in msg.lower():
        return "The AI service is temporarily busy right now. Please tap Retry in a few seconds."
    if "504" in msg or "DEADLINE_EXCEEDED" in msg or "timed out" in msg.lower() or "timeout" in msg.lower():
        return "The AI took too long to respond. Please tap Retry — your photo and symptoms are still saved."
    if "PERMISSION_DENIED" in msg or "403" in msg:
        return "The Gemini API key does not have permission for this model."
    if "SAFETY" in msg or "blocked" in msg.lower():
        return "The image was blocked by the AI safety filter. Try a closer photo showing only the affected skin."
    return f"AI analysis failed: {msg[:300]}"


# --------------------------------------------------------------------------
# Security headers & Routes
# --------------------------------------------------------------------------

@app.after_request
def add_security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=(self)")
    return resp


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    now = time.monotonic()
    with _cooldown_lock:
        cooling = [m for m, until in _model_cooldown.items() if until > now]
    return jsonify({
        "ok": True,
        "api_key_configured": bool(GEMINI_API_KEY),
        "model": GEMINI_MODEL,
        "fallback_models": FALLBACK_MODELS,
        "cooling_down": cooling,
        "thinking_level": THINKING_LEVEL,
        "timeout_sec": MODEL_TIMEOUT_SEC,
        "global_deadline_sec": GLOBAL_DEADLINE_SEC,
    })


@app.post("/api/analyze")
def analyze():
    if not GEMINI_API_KEY:
        return jsonify({"error": "Server is missing GEMINI_API_KEY. Add it to the .env file and restart."}), 503

    file = request.files.get("image")
    if not file or not file.filename:
        return jsonify({"error": "Please upload a photo of the skin area."}), 400

    try:
        image_bytes = prepare_image(file.read())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    prompt = build_user_prompt(request.form)
    key = _cache_key(image_bytes, prompt)
    cached_data = _cache_get(key)
    if cached_data is not None:
        cached_data["cached"] = True
        cached_data["elapsed_sec"] = 0.0
        log.info("Served cached result for key=%s…", key[:10])
        return jsonify({"result": cached_data})

    started = time.monotonic()
    try:
        result, model_used = call_gemini(image_bytes, prompt)
        data = normalize_assessment(result.model_dump())
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception as exc:  # noqa: BLE001 - always return JSON, never HTML 500
        log.exception("Unexpected analyze error: %s", exc)
        return jsonify({"error": "Unexpected error while analyzing the photo. Please tap Retry."}), 500

    data["model_used"] = model_used
    data["cached"] = False
    data["elapsed_sec"] = round(time.monotonic() - started, 1)
    _cache_set(key, data)
    return jsonify({"result": data})


@app.errorhandler(413)
def too_large(_):
    return jsonify({"error": f"Image is too large. Maximum size is {MAX_UPLOAD_MB} MB."}), 413


@app.errorhandler(404)
def not_found(exc):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    return exc


@app.errorhandler(500)
def internal_error(exc):
    log.exception("Unhandled server error: %s", exc)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Unexpected server error. Please try again."}), 500
    return exc


if __name__ == "__main__":
    if not GEMINI_API_KEY:
        log.warning("GEMINI_API_KEY is not set - the UI will load but analysis is disabled.")
    port = int(os.getenv("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=os.getenv("FLASK_DEBUG") == "1", threaded=True)
