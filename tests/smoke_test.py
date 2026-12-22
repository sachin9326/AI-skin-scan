"""Offline smoke test: routes, headers, image prep, caching, cooldown, normalization, and error handling."""
import io, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["GEMINI_API_KEY"] = "test-key"

from PIL import Image
import app as appmod

captured = {}
call_count = 0
next_fake = None

def fake_call(img, prompt):
    global call_count
    call_count += 1
    captured["img"], captured["prompt"] = img, prompt
    return next_fake, "gemini-3.7-flash"

appmod.GEMINI_API_KEY = "test-key"
appmod.call_gemini = fake_call
c = appmod.app.test_client()

# 0. Page, health & security headers
r_home = c.get("/")
assert r_home.status_code == 200
assert r_home.headers.get("X-Content-Type-Options") == "nosniff"
assert r_home.headers.get("X-Frame-Options") == "DENY"
assert r_home.headers.get("Referrer-Policy") == "no-referrer"
h = c.get("/api/health").get_json()
assert h["api_key_configured"] is True and h["thinking_level"] and h["timeout_sec"] >= 10
assert c.get("/api/does-not-exist").status_code == 404
assert "error" in c.get("/api/does-not-exist").get_json()

# 1. Disease case (Psoriasis) + dedup + input clamping
next_fake = appmod.SkinAssessment(
    is_skin_image=True, image_quality="good", image_quality_notes="",
    has_clear_lesion=True,
    skin_status="condition_detected",
    primary_condition=appmod.Candidate(name="Psoriasis", confidence=140, reasoning="Silvery scale"),
    differential=[appmod.Candidate(name="Psoriasis", confidence=90, reasoning="dup"),
                  appmod.Candidate(name="Eczema", confidence=10, reasoning="a"),
                  appmod.Candidate(name="Ringworm", confidence=20, reasoning="b")],
    healthy_skin_indicators=[],
    visual_findings=["Well-defined plaque"], symptom_correlation="Fits", severity="moderate",
    urgency="see_doctor", red_flags=[], care_tips=["Moisturise"], when_to_see_doctor="Soon",
    summary="Likely psoriasis.",
)
buf = io.BytesIO(); Image.new("RGBA", (3000, 2000), (200, 150, 120, 255)).save(buf, "PNG"); raw_png = buf.getvalue()
payload = {"image": (io.BytesIO(raw_png), "skin.png"), "symptoms": ["Itching", "Thick silvery scales"],
           "duration": "1 – 6 months", "location": "Elbows", "itch": "50", "age": "999"}
r = c.post("/api/analyze", data=payload, content_type="multipart/form-data")
assert r.status_code == 200, r.get_json()
res = r.get_json()["result"]
assert res["primary_condition"]["confidence"] == 100
assert res["model_used"] == "gemini-3.7-flash" and res["cached"] is False
assert [d["name"] for d in res["differential"]] == ["Ringworm", "Eczema"]
out = Image.open(io.BytesIO(captured["img"]))
assert out.format == "JPEG" and max(out.size) == 1024, out.size
assert "Itch level (0-10): 10" in captured["prompt"] and "Age: 120" in captured["prompt"]
assert "NO active symptoms" not in captured["prompt"]

# 1b. Repeat exact same request -> served from in-memory cache
calls_before = call_count
payload2 = {"image": (io.BytesIO(raw_png), "skin.png"), "symptoms": ["Itching", "Thick silvery scales"],
            "duration": "1 – 6 months", "location": "Elbows", "itch": "50", "age": "999"}
r_cached = c.post("/api/analyze", data=payload2, content_type="multipart/form-data")
assert r_cached.status_code == 200 and r_cached.get_json()["result"]["cached"] is True
assert call_count == calls_before

# 2. Normal / Healthy skin case
next_fake = appmod.SkinAssessment(
    is_skin_image=True, image_quality="good", image_quality_notes="",
    has_clear_lesion=False,
    skin_status="uncertain",
    primary_condition=appmod.Candidate(name="Normal / Healthy Skin", confidence=88, reasoning="Intact barrier"),
    differential=[appmod.Candidate(name="Eczema", confidence=40, reasoning="spurious high"),
                  appmod.Candidate(name="Mild dryness", confidence=10, reasoning="minor")],
    healthy_skin_indicators=["Even tone", "No blisters or scales"],
    visual_findings=["Normal pores and skin creases"], symptom_correlation="No symptoms matches healthy skin",
    severity="mild", urgency="see_doctor", red_flags=[],
    care_tips=["Gentle cleanser", "Sunscreen"], when_to_see_doctor="No visit needed unless changes appear.",
    summary="Your skin appears healthy.",
)
buf2 = io.BytesIO(); Image.new("RGB", (600, 600), (210, 175, 150)).save(buf2, "JPEG"); buf2.seek(0)
r2 = c.post("/api/analyze", data={"image": (buf2, "hand.jpg"), "symptoms": ["No symptoms"], "itch": "0", "pain": "0"},
            content_type="multipart/form-data")
assert r2.status_code == 200, r2.get_json()
res2 = r2.get_json()["result"]
assert res2["skin_status"] == "healthy"
assert res2["severity"] == "none" and res2["urgency"] == "self_care" and res2["red_flags"] == []
assert [d["name"] for d in res2["differential"]] == ["Mild dryness"]
assert "NO active symptoms" in captured["prompt"]

# 3. Safety guard: red_flags prevent overriding uncertain to healthy
guarded = appmod.normalize_assessment({
    "is_skin_image": True, "has_clear_lesion": False, "skin_status": "uncertain",
    "image_quality": "good",
    "primary_condition": {"name": "Normal / Healthy Skin", "confidence": 60, "reasoning": "x"},
    "differential": [], "severity": "mild", "urgency": "urgent", "red_flags": ["Spreading rapidly with fever"],
})
assert guarded["skin_status"] == "uncertain" and guarded["urgency"] == "urgent"

# 4. Non-skin & poor-quality caps
nonskin = appmod.normalize_assessment({
    "is_skin_image": False, "has_clear_lesion": True, "skin_status": "condition_detected",
    "image_quality": "poor",
    "primary_condition": {"name": "Not skin", "confidence": 80, "reasoning": "x"},
    "differential": [{"name": "Acne", "confidence": 50, "reasoning": "y"}],
    "severity": "severe", "urgency": "urgent", "red_flags": ["bad"],
})
assert nonskin["skin_status"] == "uncertain" and nonskin["primary_condition"]["confidence"] <= 25
assert nonskin["differential"] == [] and nonskin["red_flags"] == [] and nonskin["urgency"] == "self_care"

poor = appmod.normalize_assessment({
    "is_skin_image": True, "has_clear_lesion": True, "skin_status": "condition_detected",
    "image_quality": "poor",
    "primary_condition": {"name": "Eczema", "confidence": 96, "reasoning": "x"},
    "differential": [], "severity": "mild", "urgency": "see_doctor", "red_flags": [],
})
assert poor["primary_condition"]["confidence"] == 75

# 5. Model cooldown ordering & exponential backoff
assert "gemini-3.1-flash-lite" in appmod.FALLBACK_MODELS
assert appmod.GEMINI_MODEL == "gemini-3.5-flash-lite" or "gemini-3.5-flash-lite" in appmod.FALLBACK_MODELS
cd1 = appmod._mark_model_cooldown(appmod.GEMINI_MODEL)
cd2 = appmod._mark_model_cooldown(appmod.GEMINI_MODEL)
assert cd1 == 120 and cd2 == 300, (cd1, cd2)
ordered = appmod._ordered_models()
assert ordered[-1] == appmod.GEMINI_MODEL
appmod._clear_model_cooldown(appmod.GEMINI_MODEL)
assert appmod._ordered_models()[0] == appmod.GEMINI_MODEL

# 5b. Defensive normalization for None lists & string confidence
defensive = appmod.normalize_assessment({
    "is_skin_image": True, "has_clear_lesion": False, "skin_status": "healthy",
    "image_quality": "good",
    "primary_condition": {"name": "Normal / Healthy Skin", "confidence": "86.4", "reasoning": "ok"},
    "differential": None, "healthy_skin_indicators": None, "visual_findings": None,
    "red_flags": None, "care_tips": None, "severity": "mild", "urgency": "see_doctor",
})
assert defensive["primary_condition"]["confidence"] == 86 and defensive["differential"] == []

# 6. Invalid / missing / empty uploads
assert c.post("/api/analyze", data={"image": (io.BytesIO(b"not an image"), "x.jpg")}, content_type="multipart/form-data").status_code == 400
assert c.post("/api/analyze", data={"image": (io.BytesIO(b""), "empty.jpg")}, content_type="multipart/form-data").status_code == 400
assert c.post("/api/analyze", data={}, content_type="multipart/form-data").status_code == 400

# 7. Schema & config accepted by Gemini SDK (including retry_options attempts=1)
from google.genai import types
http_opts = appmod._build_http_options(types, appmod.MODEL_TIMEOUT_SEC)
if hasattr(types, "HttpRetryOptions"):
    assert http_opts.retry_options.attempts == 1
types.GenerateContentConfig(
    response_mime_type="application/json",
    response_schema=appmod.SkinAssessment,
    thinking_config=appmod._build_thinking_config(types),
    http_options=http_opts,
)
print("ALL SMOKE TESTS PASSED")
