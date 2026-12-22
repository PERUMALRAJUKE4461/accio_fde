# Deploy

Target: the Docker image on **Railway** (paid Hobby plan) + **Neon** Postgres. Alternative: Fly.io.
One service, one URL: FastAPI serves the API and the built SPA. On start the container runs
`alembic upgrade head`, then uvicorn on `$PORT` (see `backend/entrypoint.sh`).

> The live link must stay up and **must not sleep** until **31 Jan 2027**. Graders hit it unannounced,
> and a cold start can time out their first request. Don't use free tiers that sleep (e.g. Render free).

## 1. Neon
1. Create a project in the `ap-south-1` (Mumbai) or nearest region.
2. Copy the connection string (`postgres://…?sslmode=require`). The app converts it for asyncpg.
3. Neon's compute may autosuspend. That's acceptable (the DB wakes in about 1 s and `pool_pre_ping` handles dropped connections), but you can disable autosuspend on a paid plan for zero latency.

## 2. Railway
1. New Project → Deploy from GitHub repo. Railway detects the `Dockerfile`.
2. Variables (Service → Variables):
   ```
   DATABASE_URL=<neon url>
   ENABLE_EVAL_HOOKS=true
   TMS_API_KEY=<your tenant key>
   LLM_PROVIDER=… LLM_API_KEY=… LLM_MODEL=…
   OPS_PASSWORD=<strong password>
   APP_ENCRYPTION_KEY=<Fernet key: see .env.example>   # back it up: losing it makes stored PII unreadable
   PHONE_HASH_PEPPER=<long random string>              # never change after data exists (breaks opt-out matching)
   ENABLE_SCHEDULER=true
   APP_BASE_URL=https://<app>.up.railway.app
   APP_VERSION=<git sha or 0.1.x>
   LOG_LEVEL=INFO
   ```
   `PORT` is injected by Railway. Don't set it.
3. Settings → Networking → Generate Domain.
4. Settings → Deploy: Healthcheck path `/healthz`. Keep **Serverless / App Sleeping OFF**. Replicas: **1** (the rate limiter and scheduler are in-process, see PLAN.md M2).

## Alternative: Fly.io
```bash
fly launch --no-deploy                 # uses the Dockerfile; internal_port = 8000
fly secrets set DATABASE_URL=... ENABLE_EVAL_HOOKS=true TMS_API_KEY=... OPS_PASSWORD=... APP_BASE_URL=https://<app>.fly.dev
# in fly.toml: auto_stop_machines = "off", min_machines_running = 1, [[http_service.checks]] path = "/healthz"
fly deploy
```

## 2b. Seed + webhook (after the first deploy)
```bash
# From your machine, pointing at the LIVE database (Neon URL):
DATABASE_URL=<neon url> APP_ENCRYPTION_KEY=<same as Railway> PHONE_HASH_PEPPER=<same> \
APP_BASE_URL=https://<app> TMS_API_KEY=<your key> python scripts/seed_demo.py --max-new 25
curl -u ops:$OPS_PASSWORD https://<app>/api/ops/scheduler        # poll_all_tenants runs > 0
```

## 3. Verify after every deploy
```bash
curl -i https://<app>/healthz
# expect 200 {"status":"ok","db":"ok","version":"…","eval_hooks_enabled":true}
curl -s -o /dev/null -w "%{http_code}\n" https://<app>/console          # 200 (SPA)
curl -s -X POST https://<app>/api/eval/conversations -H 'content-type: application/json' \
  -d '{"awb":"x","tms_api_key":"x"}' -w "\n%{http_code}\n"              # 501 now, real reply after M4
```
A 503 from `/healthz` means the DB is unreachable: check `DATABASE_URL`. Add an external uptime
monitor (e.g. UptimeRobot, every 5 min on `/healthz`) so you're alerted if it goes down before 31 Jan.
