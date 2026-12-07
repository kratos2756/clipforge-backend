# Clipforge backend (v1)

Paste a video link, get vertical 1080x1920 clips with burned-in captions and a hook title.

## Run locally
1. Install FFmpeg and Python 3.10+.
2. `pip install -r requirements.txt`
3. `cp .env.example .env`, add your `ANTHROPIC_API_KEY`, then `export $(cat .env | xargs)`
4. `uvicorn app:app --port 8000`

Or with Docker: `docker build -t clipforge . && docker run -p 8000:8000 --env-file .env clipforge`

## API
- `POST /jobs` with `{"url": "https://youtube.com/watch?v=...", "clips": 4}` returns a job with an `id`.
- `GET /jobs/{id}` returns `status` (queued, processing, done, failed), `step`, and `clips`
  (each has `start`, `end`, `score`, `hook`, `url`). Poll every 2 to 3 seconds.
- Clip files are served from `/files/{id}/clip_N.mp4`.

## What v1 does not do yet
- Face tracking (it center-crops), game and sports modes, caption translation.
- Accounts, credits, payments, saved history (jobs live in memory and vanish on restart).
- Posting to TikTok, YouTube, Instagram and X.
- Storage cleanup and object storage (S3 or R2) for finished clips.

## Before real users
Only process videos you own or have permission to clip. Downloading from YouTube and other
platforms can breach their terms, so for a public product use a source flow where users
connect their own channel or upload files. Add rate limiting and auth in front of `POST /jobs`.
