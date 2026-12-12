# Deploying MLD on DigitalOcean

This guide takes Meeting Leech Detector (MLD) from Render to DigitalOcean, one budget line at a time. Do the steps in order. Every value in `ALL_CAPS` or `app.meetpulse.com` is something you replace.

## 0. What gets deployed where

| # | Budget line | What it runs | DigitalOcean / other resource |
|---|---|---|---|
| 1 | Domain name | `app.<your-domain>` for website, API and agents | Cloudflare Registrar + Cloudflare DNS |
| 2 | Cloud server hosting | Java API (`src/`, `Dockerfile`) **and** React site (`frontend/`) | App Platform app `mld`: service `api` (Basic, 512 MB / 1 vCPU) + static site `web` |
| 3 | Managed database | All organisations, users, devices, sessions, reports | Managed PostgreSQL 16, 1 vCPU / 1 GB, BLR1, connection pool |
| 4 | Object storage | `MLD-Agent.exe` installer (78 MB) for employees to download | Spaces bucket `mld-downloads` + built-in CDN |
| 5 | AI assistance tool | Development help | Claude Pro (not a DigitalOcean resource) |
| 6 | Testing environment | Simulating 100+ agents at once | A temporary Droplet running `deploy/loadtest/mld_loadtest.py`; real Windows agents in local VMs |
| 7 | Contingency | Traffic spikes, USD/INR rate, 18% GST on DigitalOcean invoices | No resource. Set a billing alert |

Request flow once live:

```
Browser ──https://app.meetpulse.com/──────────► App Platform "web" (React build, SPA fallback to index.html)
Browser ──https://app.meetpulse.com/api/...───► App Platform "api" (Java, port 8080) ──► PG pool :25061 ──► Managed PostgreSQL
Agents  ──https://app.meetpulse.com/api/...───► same "api"
Browser ──download button───────────────────► Spaces CDN  .../agent/MLD-Agent.exe
```

The website and the API share one domain, so the browser never makes a cross-site request and CORS is not involved.

> **The `api` service must run exactly one instance.** Live sessions, alerts and joined participants are held in the Java process's memory. Never turn on autoscaling or raise `instance_count`. A redeploy or restart ends any meeting in progress, so deploy outside meeting hours.

## 1. Code changes made for this deployment

These changes are already in the working tree. Commit and push them yourself (the commands are in step 10).

| File | Change | Why |
|---|---|---|
| `frontend/src/api.js` | Calls `<same origin>/api` in production (or `VITE_API_BASE_URL`) | It was hardcoded to `mld-server.onrender.com` |
| `frontend/src/pages/Login.jsx`, `EmployeeSignup.jsx`, `OrganizationSignup.jsx` | Google client ID read from `VITE_GOOGLE_CLIENT_ID` (old value kept as fallback) | Configurable per environment |
| `frontend/src/pages/AgentSetup.jsx` | Download links use `VITE_AGENT_DOWNLOAD_BASE` (the Spaces CDN) | Keeps the 78 MB installer off the app server |
| `src/api/ApiServer.java` | CORS also reads `ALLOWED_ORIGINS` | New domain |
| | Login lockout uses the `do-connecting-ip` header | Behind the App Platform proxy all users share one IP, so 5 bad passwords from anyone locked **everyone** out |
| | `/api/download-agent` redirects to `AGENT_DOWNLOAD_URL`; local file is streamed, not loaded into memory | 78 MB file in a 512 MB container |
| | CSV export self-call uses the real port | It was hardcoded to 3000; the container listens on 8080 |
| `src/database/DatabaseHelper.java` | Creates the missing `notifications` table | It was queried and inserted into but never created |
| | Adds indexes on the hot lookup columns | Heartbeats/telemetry from 100+ agents |
| | `prepareThreshold=0` for DigitalOcean pools (port 25061) or `DB_POOLED=true` | PgBouncer transaction mode breaks server-side prepared statements |
| | `REQUIRE_DATABASE=true` exits if Postgres is unreachable | Otherwise production silently runs on the in-memory store, losing data, with demo login `admin@mld.com` / `admin123` |
| | Password-reset code is no longer returned to the browser in production | Anyone could reset any account knowing only its email. See section 11 |
| `Dockerfile`, `.dockerignore` | Multi-stage JRE image, non-root, port 8080, JVM sized for 512 MB | Smaller image, fits the Basic plan |
| `mld-agent-dotnet/…`, `mld-agent-linux/…`, `mld-agent-macos/…` | Default server is `https://app.meetpulse.com`; saved configs pointing at `onrender.com` are migrated | Agents had Render hardcoded in 9 places |
| `.do/app.yaml` | App Platform spec (routes, health check, alerts, env vars) | Reproducible app |
| `deploy/set-domain.ps1` | Replaces `app.meetpulse.com` with your domain everywhere | One command once you buy the domain |
| `deploy/loadtest/mld_loadtest.py` | Simulates N agents in a live meeting | Budget line 6 |
| `.env.example` | Documents every variable | |

All 107 tests in `src/test` pass after these changes (`java -cp "lib/*;<classes>" test.MldMasterTestRunner`).

## 2. Domain (Cloudflare Registrar)

1. In Cloudflare, go to **Domain Registration → Register Domains** and buy the domain (1 year).
2. Pick the hostname for the app. This guide uses `app.<domain>`.
3. On your PC, in the `MLD-main` folder:
   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\set-domain.ps1 -Domain app.YOURDOMAIN.com
   ```
   This rewrites `.do/app.yaml`, all three agents and this guide. DNS records come in step 7, after the app exists.

## 3. Managed PostgreSQL

**Databases → Create Database Cluster**
- Engine **PostgreSQL 16**, datacenter **Bangalore (BLR1)**
- Plan: **Basic, 1 vCPU / 1 GB RAM**, storage **15 GiB** (add storage beyond the included amount if needed)
- Cluster name: `mld-db`

When it is ready:

1. **Users & Databases** tab: add database `mld`.
2. The app connects as the built-in user **`doadmin`**. It owns the `mld` database, so it can create the tables with no extra SQL. (`doadmin` is not a PostgreSQL superuser on DigitalOcean. If you prefer a dedicated user, add `mld_app` and, as doadmin in database `mld`, run `GRANT USAGE, CREATE ON SCHEMA public TO mld_app;`. PostgreSQL 15+ does not let other users create tables in `public` by default.)
3. **Connection Pools** tab → **Create a Connection Pool**
   - Name `mld-pool`, database `mld`, user `doadmin`, mode **Transaction**, size **15**
   - Copy its **connection string** (port **25061**). This is your `DATABASE_URL`.
4. **Settings → Trusted sources**: leave this until step 6. You add the app once it exists.
5. Backups: daily backups with 7-day point-in-time recovery are included. Nothing to set up.

### 3a. Moving existing data from Render (skip for a fresh start)

The current `.env` points at an existing Postgres. To bring its users and reports across, do this **before** the first deploy in step 6:

```powershell
# pg_dump / pg_restore ship with pgAdmin 4: C:\Program Files\pgAdmin 4\runtime\
pg_dump  --format=custom --no-owner --no-privileges --file mld_backup.dump "OLD_DATABASE_URL"
pg_restore --no-owner --role=mld_app --dbname "postgresql://mld_app:PASSWORD@HOST:25060/mld?sslmode=require" mld_backup.dump
```
Use the **direct** port 25060 for the restore, not the pool. Then run `SELECT setval(pg_get_serial_sequence('users','user_id'), (SELECT MAX(user_id) FROM users));`, and the same for `organizations.org_id`, `sessions.session_id`, `engagement_logs.log_id` and `session_invites.invite_id`, if any sign-up later fails with a duplicate-key error.

## 4. Spaces object storage + CDN (agent installer)

**Spaces Object Storage → Create Bucket**
- Region **BLR1**, name `mld-downloads`, **Enable CDN** on, file listing **Restricted**

Then:
1. Create a folder `agent` and upload `MLD-Agent.exe` (rebuilt in step 5) into it.
2. Open the file's **⋯ → Manage permissions** and set it to **Public**.
3. Copy the **CDN** URL, e.g. `https://mld-downloads.blr1.cdn.digitaloceanspaces.com/agent/MLD-Agent.exe`.
   - `AGENT_DOWNLOAD_URL` = that full URL
   - `VITE_AGENT_DOWNLOAD_BASE` = `https://mld-downloads.blr1.cdn.digitaloceanspaces.com/agent`

   If you used a different bucket name or region, update these two values in `.do/app.yaml`.
4. Every time you rebuild the agent, upload it over the old file and, in the bucket's **Settings → CDN → Purge cache**, purge `agent/MLD-Agent.exe`.

The $5 Spaces plan includes 250 GiB of storage and 1 TiB of transfer. 100 downloads of a 78 MB installer use about 8 GB.

## 5. Rebuild the Windows agent with the new domain

The `MLD-Agent.exe` currently in `frontend/public` still talks to Render. After running `set-domain.ps1`:

1. Install the .NET 8 SDK (it is not on this PC yet): `winget install Microsoft.DotNet.SDK.8`
2. Build it:
   ```powershell
   powershell -ExecutionPolicy Bypass -File mld-agent-dotnet\Packaging\publish-win-x64.ps1
   ```
   This writes `MLD-Agent.exe` to the `MLD-main` folder. Copy it over `frontend\public\MLD-Agent.exe` for local development.
3. Upload it to Spaces (step 4).

Employees who already have the old agent: when they install the new one, it moves their saved Render address to the new server automatically, keeping their pairing token. They do **not** need to re-pair, unless the database was not migrated (step 3a).

Optional: sign the exe with a code-signing certificate. Without one, Windows SmartScreen warns on first run.

## 6. App Platform

**Connect GitHub first:** Apps → Create App → GitHub → authorise the DigitalOcean app for the repository `Tirth100/MLD-main`.

**Create the app from the spec.** Either:
- **Control panel:** Create App → pick the repo and branch `main` → go through the wizard → then **Settings → App Spec → Edit**, paste the contents of `.do/app.yaml`, and save; or
- **CLI** (`winget install DigitalOcean.Doctl`, then `doctl auth init`): `doctl apps create --spec .do/app.yaml`

**Set the two secrets:** Settings → component **api** → Environment Variables:
- `DATABASE_URL` = the pool connection string from step 3 (Encrypt ✔)
- `AGENT_DOWNLOAD_URL` = the CDN URL from step 4

**Allow the app into the database:** Databases → `mld-db` → Settings → Trusted sources → add the app **mld**. Until you do this, the API cannot connect. With `REQUIRE_DATABASE=true` it exits, and the deploy shows as failed rather than running on demo data.

**Deploy.** In **Runtime Logs** for `api`, you should see:
```
[Database] PostgreSQL tables initialized and ready for user registration.
[Database] Skipping PostgreSQL demo account seeding (SEED_DEMO_ACCOUNTS not set).
API Server started on port 8080!
```
Note the default URL, `https://mld-xxxxx.ondigitalocean.app`. You need it for DNS.

What the spec configures for you:
- `/api` and `/download` go to the Java service with the path kept; everything else goes to the React site, with unknown paths falling back to `index.html` (this replaces the Render `_redirects` file).
- A health check on `/api`
- Alerts for a failed deploy, a domain failure, CPU above 80%, memory above 85%, and repeated restarts. Add your email under **Settings → Alert policies**.
- `deploy_on_push`: every push to `main` redeploys. Mind the warning in section 0.

## 7. DNS (Cloudflare) and HTTPS

1. App Platform → **Settings → Domains**: the domain from the spec is listed. If not, choose **Add Domain**, enter `app.YOURDOMAIN.com` and pick **"You manage your domain"**.
2. Cloudflare → DNS → **Add record**: type `CNAME`, name `app`, target `mld-xxxxx.ondigitalocean.app`, proxy status **DNS only (grey cloud)**.
3. Wait until App Platform shows the domain as **Active**, which means the certificate has been issued (usually minutes).
4. Optional: to send the bare domain to the app, add a Cloudflare **Redirect Rule** from `YOURDOMAIN.com/*` to `https://app.YOURDOMAIN.com/$1`.

Leave the record on DNS only. If you later turn on the orange cloud, first set Cloudflare **SSL/TLS → Full (strict)**, or you will get redirect loops and certificate renewal problems.

## 8. Google sign-in

Google Cloud Console → APIs & Services → Credentials → OAuth client `117803210601-…`:
- **Authorized JavaScript origins**: add `https://app.YOURDOMAIN.com`
- Keep the old Render origins until Render is switched off, then remove them.

## 9. Go-live checklist

- [ ] `https://app.YOURDOMAIN.com/api` returns `{"status": "online", …}`
- [ ] The site loads; refreshing on a deep link such as `/manager-dashboard` or `/agent-setup` still works
- [ ] Register an organisation, log in, register an employee with the org code
- [ ] Google sign-in works
- [ ] **Agent Setup → Download** fetches the exe from the `cdn.digitaloceanspaces.com` URL
- [ ] A fresh agent pairs, shows as connected, and its telemetry appears in a live session
- [ ] Stop the session: the report appears, and **Export** downloads a CSV with rows
- [ ] Forgot password: the code is **not** shown in the browser; it appears in Runtime Logs as `[MLD-AUTH] …`
- [ ] Five wrong passwords from one browser lock out only that browser, not a colleague
- [ ] Load test (section 10) passes
- [ ] Render services suspended; old Render URLs removed from Google OAuth

## 10. Testing environment (load test)

**Simulated agents:** create a Droplet only while you test. Basic, Regular, 1 GB / 1 vCPU, Ubuntu 24.04, region BLR1. It is billed by the hour, so destroy it afterwards.

```bash
# on the droplet
scp deploy/loadtest/mld_loadtest.py root@DROPLET_IP:~      # (run this line from your PC)
python3 mld_loadtest.py --url https://app.YOURDOMAIN.com --agents 120 --minutes 10 --cleanup
```

The script creates a throwaway organisation and N employees, starts a meeting, and has every simulated agent send the same calls a real agent sends (`active-session` and `track` every 8 s, `heartbeat` every 16 s) while a simulated manager polls the dashboard. It prints p50/p95/p99 latency and errors per endpoint for setup, the live meeting, and the stop (where N reports are written at once). Watch the app's and the database's **Insights** tabs while it runs.

Passing looks like: 0 errors, p95 under about 500 ms in steady state, API memory well under 85%, database connections below the pool size. A local run with 20 agents had 0 errors and p95 under 60 ms.

Run it against a separate staging app and database if you can. The test organisation, its manager and its session reports stay in the database (`--cleanup` removes only the employees).

**Real Windows clients:** DigitalOcean has no Windows Droplets. Test the real `MLD-Agent.exe` in Windows VMs in the VirtualBox already installed on this PC, or rent hourly Windows VMs elsewhere if the budget line must be cloud-based.

### Committing and pushing

Per this repo's rules nothing has been pushed. When you have reviewed the changes:

```powershell
git add .do .dockerignore .env.example Dockerfile deploy frontend/src mld-agent-dotnet mld-agent-linux mld-agent-macos src
git commit -m "Prepare MLD for DigitalOcean App Platform, Managed PostgreSQL and Spaces"
git push origin main
```
Check `git status` first; `.env` must stay untracked.

## 11. Known gaps (not fixed by this migration)

1. **No email delivery.** Forgot-password codes go only to the server log. An operator must read them from Runtime Logs and pass them on. DigitalOcean has no email service. Add a transactional email provider (SMTP/API) and send the code there. For a short demo you can set `EXPOSE_DEV_OTP=true` to get the old behaviour back, but that lets anyone take over any account.
2. **macOS and Linux installers don't exist.** The Agent Setup page links to `MLD-Agent.dmg`, `MLD-Agent.AppImage` and `mld-agent.deb`, but nothing in the project builds them. The links will 404 on the CDN. `mld-agent-macos/build.sh` and `mld-agent-linux/` contain the sources.
3. **The database certificate is not verified.** The JDBC URL uses `sslfactory=NonValidatingFactory`. The connection is encrypted, but the server's certificate is not checked. To harden it, download the cluster's CA certificate and use `sslmode=verify-full&sslrootcert=…`.
4. **Times are UTC.** The server runs in UTC, as it did on Render, so alert timestamps show UTC. Don't change the JVM timezone alone: heartbeat freshness relies on the database and the JVM agreeing.
5. **Local Postgres needs SSL.** The `DB_HOST` path forces `sslmode=require`, so a plain local Postgres falls back to in-memory mode. This doesn't affect production.

## 12. Running costs (check the review screen; DigitalOcean bills USD plus 18% GST)

| Resource | List price |
|---|---|
| App Platform `api` Basic 512 MB | $5 / month |
| App Platform static site `web` | usually free (included static-site allowance) |
| Managed PostgreSQL 1 GB | ~$15 / month + extra storage |
| Spaces + CDN | $5 / month |
| Test Droplet 1 GB | $6 / month, **billed hourly**: destroy after use |

Set **Billing → Billing alerts** to your monthly budget so the contingency line is never a surprise.
