# DermaScan AI — Skin Condition Checker

A web app where a user uploads a skin photo, picks their symptoms, and gets an AI screening result that:

- tells **healthy skin** apart from **skin with a condition**
- focuses on **Normal skin, Acne, Eczema, Psoriasis, Shingles** (and recognises 20+ others such as ringworm, hives, rosacea, vitiligo, contact dermatitis, suspicious moles)
- shows the most likely condition with a confidence score, other possible conditions, what it sees in the photo, how your symptoms fit, severity, urgency, warning signs and care tips

Built with **Python Flask** and **Google Gemini vision AI** (structured JSON output).

## Setup (Windows)

1. Get a free API key: https://aistudio.google.com/apikey
2. Copy `.env.example` to `.env` and paste your key:
   ```
   GEMINI_API_KEY=your-key-here
   ```
3. Install and run:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe app.py
   ```
   Or just double-click `run.bat`.
4. Open http://127.0.0.1:5000

## Project structure

```
app.py               Flask server, image preprocessing, Gemini prompt + response schema
templates/index.html Page layout
static/css/style.css Styles
static/js/app.js     Upload, symptom chips, results rendering
tests/smoke_test.py  Offline test (mocks the AI call)
```

## Accuracy tips

- Use a sharp, close (10–20 cm) photo in natural light, with no filter.
- Fill in symptoms, duration and body location. They help separate look-alikes (e.g. eczema vs psoriasis, shingles vs contact dermatitis).
- For the best speed/accuracy balance, the default is `gemini-3.7-flash` (with automatic fallback to `gemini-3.6-flash`, `gemini-3.5-flash-lite`, and `gemini-3.8-flash` on errors or high demand). You can override `GEMINI_MODEL` in `.env`.

## Deploy on Render

1. Push this project to a GitHub repo (`.env` is already ignored by `.gitignore`).
2. On [Render](https://render.com), click **New → Web Service** (or **New → Blueprint** to auto-read `render.yaml`).
3. If setting up manually, use:
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --workers 1 --threads 8 --timeout 180 --max-requests 250 --max-requests-jitter 25`
   - **Health Check Path:** `/api/health`
4. Add environment variable **`GEMINI_API_KEY`** in Render's **Environment** tab (plus optional `GEMINI_MODEL`, `GEMINI_TIMEOUT_SEC`, `GEMINI_THINKING_LEVEL`).
5. Click **Deploy**.

## Disclaimer

This is a screening and educational tool, **not a medical diagnosis**. Always consult a dermatologist.
