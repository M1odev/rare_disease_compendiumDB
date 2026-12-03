# Fact sheet automation and rare-disease compendium

One Python web app serves the database viewer, review request form, admin review queue, and generated fact-sheet viewer. Suggestions and generated-sheet history share one persistent SQLite store. Suggested edits remain pending until an administrator reviews them; they do not change source database records automatically.

## Run locally

From this folder, create a virtual environment and install the app's Python packages (skip the first command if `.venv` already exists):

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe webapp.py
```

Open <http://127.0.0.1:8001/>. The **Review requests** tab contains the public form; **Admin sign in** opens the review queue on the same server. On first startup, the server prints an admin token and saves it in `fact_sheets/.review_admin_token`. Keep the token private. If port 8001 is already in use, use `.\.venv\Scripts\python.exe webapp.py --port 8002`.

The source database defaults to `share_v0/data/rare_disease_db.sqlite`. Requests, fact-sheet version metadata, and review decisions are stored in `fact_sheets/store.sqlite`; generated PDFs are stored in `fact_sheets/generated/`. These files must remain on writable, persistent local storage.

## Sharing the prototype with the website team

Treat this as a working prototype for review and integration planning. The website team should choose the production architecture after confirming what the organization already runs, who owns hosting and data, and what security and accessibility requirements apply. A public demo deployment is not required before that conversation.

For a live local demo, start the app from this folder in PowerShell:

```powershell
.\.venv\Scripts\python.exe webapp.py
```

Then open <http://127.0.0.1:8001/>. The database viewer, public review-request form, admin review queue, generated fact-sheet viewer, and regeneration controls are served by this one app. Keep the terminal open during the demo and press Ctrl+C to stop it. The app prints the review admin token on first startup and stores it under `fact_sheets/.review_admin_token`; share the token only with intended reviewers through a private channel.

When handing the work to the website team, share the repository or a review branch and the local demo instructions. Explain that the current prototype:

- Uses Python's built-in `ThreadingHTTPServer` for its HTTP server and Python code for fact-sheet generation.
- Reads the source disease database from SQLite at `share_v0/data/rare_disease_db.sqlite` by default.
- Writes review requests, review decisions, and fact-sheet version metadata to `fact_sheets/store.sqlite` and generated PDFs under `fact_sheets/generated/`.
- Calls the configured AI service when a fact sheet is generated. The server needs `API_KEY`; optional model and endpoint settings are documented below.
- Includes a Docker Compose setup for running the complete app on one server behind an HTTPS reverse proxy. It is a deployment starting point, not a deployment to the organization's infrastructure.

Never include `.env`, an API key, the admin token, or private credentials in a shared branch, screenshots, or public demo. The example environment file is safe to share; the real `.env` is not.

Ask the website team to confirm:

1. Which site platform, frontend framework, backend language/framework, and hosting environment they use, and which team owns each part.
2. Whether they prefer a link to a separately hosted feature, an embedded or API-connected service, or a feature built directly into the existing site.
3. Where persistent database records and generated PDFs should live, how backups and retention work, and who will maintain them.
4. How sign-in and reviewer identity should work. The prototype currently uses one shared admin token; reviewer names are entered by users and are not independently verified. Production access may need the organization's identity provider or SSO.
5. How the AI service and its secret should be approved, configured, monitored, and paid for, and what privacy or data-handling review is required.
6. Who will own deployment, the public URL, security review, accessibility review, monitoring, and ongoing support.

## Choosing an integration approach

Python is a common choice for web backends: frameworks such as [Django](https://docs.djangoproject.com/en/stable/) and [FastAPI](https://fastapi.tiangolo.com/) are used to build production web applications and APIs. The important question is whether this particular Python service fits the organization's hosting and integration model. The current prototype uses Python's small built-in HTTP server rather than a full web framework, and it expects writable local files for SQLite and generated PDFs. Those assumptions can work for a self-contained service on one server, as the included Docker setup describes. If the organization's site uses a different stack, the feature may still be linked or integrated through an API, but the team would need to decide whether to keep this as a separate Python service or adapt/rebuild it to fit their platform. Hosting it on a serverless platform would also require replacing or moving its persistent SQLite and PDF storage.

You can make an initial public check with a technology lookup such as [Wappalyzer](https://www.wappalyzer.com/lookup/) or [BuiltWith](https://builtwith.com/), and by looking at the site's page source and browser developer tools (Network tab, response headers, and loaded scripts). These checks can reveal visible frontend frameworks, content-management systems, analytics, and hosting clues. They usually cannot prove which backend language or private infrastructure the site uses: a proxy, CDN, or managed platform may hide those details, and a site may not expose detectable technology at all. Treat the results as clues, then ask the website team to confirm the stack and supported integration path. If you know the public site URL, it can be inspected for these public clues before the handoff.

## Deploy on one server

The included Docker Compose setup runs the complete application in one container and exposes it only on the server's loopback interface. This allows an HTTPS reverse proxy on the same machine to handle public or company-network traffic.

1. Deploy a clean checkout and the `share_v0` directory to the server's local disk. Avoid OneDrive, NFS, and other synchronized/network folders for SQLite data.
2. Create the server environment file and set its secrets:

   ```sh
   cp .env.example .env
   ```

   Set `API_KEY` for fact-sheet generation and set `RDC_REVIEW_ADMIN_TOKEN` to a random secret of at least 32 characters. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Never commit `.env`.

3. Ensure the persistent `fact_sheets` directory is writable by container user ID `10001` on Linux:

   ```sh
   mkdir -p fact_sheets
   sudo chown -R 10001:10001 fact_sheets
   ```

4. Build and start the app:

   ```sh
   docker compose up -d --build
   docker compose logs -f compendium
   ```

   The app listens on `127.0.0.1:8001` on the host. `docker compose ps` reports health through `/healthz`. Configure the host's HTTPS reverse proxy to forward your chosen domain to `127.0.0.1:8001`; `Caddyfile.example` is a starter config for Caddy's automatic TLS. Point the domain's DNS at the server first. Do not expose port 8001 directly to the public internet.

5. Back up the `fact_sheets` directory and the source database regularly. It contains the review queue, sheet versions, PDFs, and the local admin token file if environment-based token configuration is not used.

The app limits unauthenticated suggestions and fact-sheet generations per client address and limits concurrent PDF generation. If using a reverse proxy, configure it to replace `X-Forwarded-For` and set `RDC_TRUSTED_PROXY` to the proxy's address so limits use the real client address. The rate limits are in-memory and reset when the app restarts; enforce additional limits at the proxy for public deployments.

For production, set `RDC_ENV=production` and provide `RDC_REVIEW_ADMIN_TOKEN` in the environment. The app refuses non-localhost binding without production mode and a 32-character admin token. The admin token is sent only in an authorization header and is not stored in browser local storage after sign-out.

Admin access currently uses one shared token; each decision records the reviewer's entered name, but that name is not independently verified. If your organization requires per-person identity and access revocation, connect its SSO/identity provider before opening the service to a wider audience.

## Generation configuration

Fact-sheet generation uses `API_KEY` and optional `AI_SERVER_URL`, `AI_TEXT_MODEL`, `AI_VISION_MODEL`, and `AI_TIMEOUT_MS` environment settings. Generation requires the AI service to be reachable from the server. The app loads `.env` at startup without printing its values.

## Layout safeguards

- Every template has explicit text and image regions.
- Text regions include internal padding and a readable minimum font size.
- Wrapping splits unusually long medical terms instead of allowing them to escape a box.
- Content that cannot fit at the minimum size raises `LayoutError`, allowing generation to retry rather than silently producing unreadable output.
- Images preserve their source aspect ratio, are centered inside their slot, and are rejected if their calculated bounds escape the slot.
- A template rejects more images than it has assigned slots.

## Renderer validation

Run deterministic renderer checks without calling the AI service:

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```
