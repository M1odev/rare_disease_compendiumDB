# Rare Disease Record Review Inbox

A small Python web application for exploring the rare diasease database and collecting proposed corrections to rare-disease records and routing them to a human review queue. Submitters provide the record, field, proposed value, supporting context, and optionally a source URL or contact email.

Suggestions are stored separately from the source database. Accepting a suggestion records the review decision; it does not automatically change any source record.

## Features

- Public suggestion form with input validation
- Admin queue to view, accept, reject, or return suggestions to pending
- Review notes, reviewer-entered names, and decision timestamps
- SQLite persistence for the queue
- Admin token authentication
- Request-size limits, a honeypot field, and an in-memory rate limit
- Health endpoint for monitoring

## How it works

The app uses Python's standard-library HTTP server. The public form and admin queue are served by the same process. Suggestions and review decisions are saved in a local SQLite database. The app does not need the disease database to collect submissions and does not write to it.

| File | Purpose |
| --- | --- |
| `webapp.py` | HTTP server, form pages, API endpoints, token handling, and SQLite storage |
| `test_audit.py` | End-to-end tests for the suggestion and review workflow |
| `fact_sheets/store.sqlite` | Runtime database created when the app starts; excluded from Git |

## Quick start

Requirements: Python 3.10 or newer. No third-party Python packages are required.

From this directory, start the server:

```powershell
python webapp.py
```

Open `http://127.0.0.1:8001/` to submit a suggestion. Open `http://127.0.0.1:8001/review-admin` to sign in and review the queue. On first startup, the server prints an admin token and saves it in `fact_sheets/.review_admin_token`. Keep the token private. Press Ctrl+C in the terminal to stop the server.

Set the listening address and port with `RDC_HOST` and `RDC_PORT`, or pass `--host` and `--port` command-line options.

## API

| Method and path | Purpose | Access |
| --- | --- | --- |
| `POST /api/suggestions` | Submit a suggestion as JSON | Public |
| `GET /api/admin/suggestions` | List submissions, pending items first | Admin bearer token |
| `POST /api/admin/suggestions/{suggestion_id}` | Record a decision and reviewer note | Admin bearer token |
| `GET /healthz` | Check that the service and store respond | Public |

Admin requests use the `Authorization: Bearer <token>` header. Decision status is `accepted`, `rejected`, or `pending`. These decisions are workflow records and do not update an external database.

## Configuration

All settings are optional for a local run.

| Variable | Default | Purpose |
| --- | --- | --- |
| `RDC_HOST` | `127.0.0.1` | Address to bind the server |
| `RDC_PORT` | `8001` | Port to bind the server |
| `RDC_REVIEW_STORE` | `fact_sheets/store.sqlite` | Path to the persistent review database |
| `RDC_REVIEW_TOKEN_FILE` | `fact_sheets/.review_admin_token` | Path used to save a locally generated admin token |
| `RDC_REVIEW_ADMIN_TOKEN` | Generated locally when unset | Admin token supplied by the environment |
| `RDC_ENV` | `development` | Set to `production` to enable non-localhost binding checks |
| `RDC_TRUSTED_PROXY` | Empty | Trusted proxy addresses for forwarded client IPs |

For non-localhost binding, set `RDC_ENV=production` and provide an `RDC_REVIEW_ADMIN_TOKEN` of at least 32 characters. If the service is behind a proxy, only list proxy addresses you control in `RDC_TRUSTED_PROXY`.

## Data and access notes

The review store is separate from any disease database and should live on persistent storage if submissions need to survive restarts. Back it up and apply the organization's retention rules.

Admin access currently uses one shared token. Reviewer names are entered by users and are not independently verified. The suggestion rate limit is held in memory and resets when the server restarts. These are prototype-level controls; wider use should include an organization-managed identity system and deployment controls.

Never commit `.env` files, admin tokens, API keys, or other private credentials.

## Production handoff and database updates

This branch is suitable for code review, local evaluation, and a website-team handoff. It is not yet a production deployment package. Before opening the service to the public, the site team should choose persistent storage and backups, put the app behind HTTPS and a managed reverse proxy, and replace the shared admin token with organization-managed accounts and permissions. The built-in rate limit is process-local, so public deployments should also use rate limiting at the proxy or hosting layer.

Marking a suggestion as accepted records an admin decision only. It does not update a disease, drug, company, or trial record. Automatically applying accepted suggestions would need a defined, validated field map to the site's authoritative database, conflict checks, a transaction and audit trail, and a rollback path. The database viewer bundle is generated from a data pipeline, so long-lived corrections should be stored as a reviewed curation/override source that the pipeline applies on rebuild, rather than as edits that a rebuild could erase. Until the website team identifies its database and update process, keep accepted suggestions as reviewed queue records for a person to apply.

## Tests

Run the workflow tests with:

```powershell
python -m unittest discover -s . -p "test_audit.py" -v
```

The tests start a temporary localhost server and use temporary SQLite and token files.
