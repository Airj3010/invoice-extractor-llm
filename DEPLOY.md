# Deploying the website

The app is a single Docker container (`Dockerfile`). Any host that runs containers
works; the steps below use **Render**, which has a free plan that can build straight
from your GitHub repo. Check Render's current pricing page before you start, since free
plans change.

## Before going public: read this

1. **Use a paid Gemini key for a public site.** On the free tier Google may use
   uploaded documents to improve its products, which isn't acceptable for other
   people's invoices, and the free rate limits run out quickly with real visitors.
   Turn on billing for your project in Google AI Studio and **set a budget alert**
   in Google Cloud so a traffic spike can't surprise you.
2. **Keep the daily cap on.** `DAILY_CALL_CAP` (default 300) is the hard ceiling on
   Gemini calls per day across all visitors. Start low and raise it once you know your costs.
3. **Never put the key in the repo or the image.** Set it as a secret environment
   variable on the host (below). `.env` is git-ignored and excluded from Docker builds.
4. **Add a privacy notice and terms** before promoting the site: what you collect,
   that files go to Google Gemini for processing, and how long results are kept
   (`CACHE_TTL_HOURS`, default 24).

## Deploy on Render

1. Push this branch to GitHub (merge it into `main` first if that's what Render will build).
2. In the Render dashboard: **New → Web Service → connect your GitHub repo**.
3. Render detects the `Dockerfile`. Pick the instance type (the free one is fine to start).
4. Under **Environment**, add:

   | Variable | Value |
   |---|---|
   | `GEMINI_API_KEY` | your key (mark it secret) |
   | `DAILY_CALL_CAP` | e.g. `200` |
   | `RATE_LIMIT_PER_HOUR` | e.g. `20` |
   | `SHOW_IP_DEBUG` | `1` (temporarily, see step 6) |

5. Set **Health Check Path** to `/healthz` and deploy.
6. **Make the per-visitor rate limit see real IPs.** Open
   `https://<your-app>.onrender.com/api/debug/ip`. If `seen_as` isn't your own public
   IP, set `TRUSTED_PROXY_HOPS` to `1` (then `2` if needed) and redeploy until it is.
   Then **remove `SHOW_IP_DEBUG`** and redeploy.
7. Upload `samples/sample_invoice.png` on the live site and check the result.

## All settings

| Variable | Default | What it does |
|---|---|---|
| `GEMINI_API_KEY` | – | Required. Gemini API key. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Model used for extraction. |
| `MAX_FILE_MB` | `10` | Largest upload accepted. |
| `MAX_CONCURRENT` | `4` | Gemini calls in flight at once, across all visitors. |
| `RATE_LIMIT_PER_HOUR` | `20` | Uploads per visitor IP per hour (`0` = off). |
| `DAILY_CALL_CAP` | `300` | Gemini calls per day for the whole site (`0` = off). |
| `CACHE_TTL_HOURS` | `24` | How long extracted results are kept for repeat uploads (`0` = off). |
| `TRUSTED_PROXY_HOPS` | `0` | Proxies in front of the app, used to find visitor IPs. |
| `EXTRACT_TIMEOUT_SECONDS` | `120` | Give up on one document after this long. |
| `DATA_DIR` | `/tmp/invoice-data` in Docker | Where the SQLite cache and daily counter live. |

## Known limits of this version

- **One server instance.** The rate limiter is in memory and the cache/counter is a
  local SQLite file. On free hosts the disk is wiped on restart, so the daily counter
  and cache reset then. To run several instances, move both to Redis or Postgres.
- **No user accounts.** Abuse protection is per-IP limits plus the global daily cap.
  Add sign-in (and per-user quotas) before charging for the service.
- **Synchronous requests.** Each upload is processed within its HTTP request (up to
  `EXTRACT_TIMEOUT_SECONDS`). For very long documents or big batches, move to a job
  queue with background workers.
