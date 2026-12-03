# User auditing system

This branch contains the user suggestion and reviewer workflow. Visitors can submit proposed corrections to a rare-disease record; administrators can review, accept, reject, or return them to the pending queue. A decision is recorded for audit purposes and does not automatically edit the source database.

## Run locally

The service uses Python's standard library and needs no third-party packages. From this folder, run:

```powershell
python webapp.py
```

Open <http://127.0.0.1:8001/> to submit a suggestion. Open <http://127.0.0.1:8001/review-admin> to sign in and review the queue. On first startup, the server prints a review admin token and stores it in `fact_sheets/.review_admin_token`. Keep the token private. Press Ctrl+C in the terminal to stop the server.

The app stores review requests and decisions in `fact_sheets/store.sqlite`. These local state files are ignored by Git and should be kept on persistent storage. A clean checkout creates the folder and database when the service starts.

## What this prototype does

- Collects a record type and identifier, field name, suggested value, rationale, optional source URL, and optional contact email.
- Saves each suggestion in a pending queue.
- Requires an admin token to view the queue or record a decision.
- Records reviewer-entered names, notes, decision status, and timestamps.
- Applies basic input limits, a honeypot field, and an in-memory per-address request limit.
- Does not edit the source disease database or generate fact sheets.

Admin access currently uses one shared token. Reviewer names are entered by users and are not independently verified. Before wider use, the site team should decide on their identity provider/SSO, hosting, persistent storage, backup, retention, accessibility, and monitoring requirements.

## Website integration handoff

The public website can send JSON submissions to `POST /api/suggestions`. An admin client can use `GET /api/admin/suggestions` and `POST /api/admin/suggestions/{suggestion_id}` with an `Authorization: Bearer <token>` header. The health endpoint is `GET /healthz`.

The website team should confirm whether they want to link to this service, call it through an API, or rebuild the form and review pages inside their existing platform. This service is deliberately independent of a particular website framework and does not need access to the full disease database to record suggestions. They can connect accepted decisions to their data review process after confirming how that process works.

Never commit `.env`, review tokens, API keys, or private credentials. For production, set `RDC_ENV=production` and configure `RDC_REVIEW_ADMIN_TOKEN` with at least 32 characters. The server refuses non-localhost binding without that production setting and token. If using a reverse proxy, set `RDC_TRUSTED_PROXY` only to the proxy addresses that are allowed to supply `X-Forwarded-For`.

## Tests

Run the auditing workflow tests with:

```powershell
python -m unittest discover -s . -p "test_audit.py" -v
```
