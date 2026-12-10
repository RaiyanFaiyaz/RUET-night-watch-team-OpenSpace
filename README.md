# Night Watch (Byte City AI Hackathon, Mission 01)

Pure-Python 3.11 standard-library service. No dependencies, no API keys.

    GET  /health   -> {"status":"ok"}
    POST /decide   -> one event in, one response out

## Run locally
    python -m night_watch            # listens on $PORT (default 8080)

## Test
    python -m unittest night_watch.test_night_watch
    python tools/replay.py http://localhost:8080      # Night 0 replay, works on any URL

## Deploy on Render
1. Push this folder to GitHub (Dockerfile at the repo root, next to `night_watch/`).
2. Render -> New -> Web Service -> pick the repo, Runtime = Docker.
3. Instances = 1 (state is in memory, so never scale out). Health check path = `/health`.
4. Free tier sleeps when idle and loses state; use a paid instance if you can.
5. After deploy: `python tools/replay.py https://<your-service>.onrender.com`
