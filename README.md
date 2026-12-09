# Rare Disease CompendiumDB

Rare Disease CompendiumDB is an open-source catalog and web viewer for rare-disease research. It brings together structured records about diseases, drugs, companies, clinical trials, regulatory activity, and related resources in a searchable interface. The bundled viewer is a static HTML snapshot; a small Python service adds a public correction form and a protected review queue.

## Features

- Browse and search disease, drug, company, clinical trial, and India-related records.
- Inspect linked entities, source notes, regulatory information, and selected record details.
- Submit proposed corrections or additions, including context and optional source links.
- Review submissions in an administrator queue, record reviewer notes, and mark requests accepted, rejected, or pending.
- Keep suggestions and review decisions in a separate SQLite store; decisions do not directly modify the bundled catalog.
- Run locally with Python or in a container with persistent storage for the review queue.

## How the application works

The viewer data is bundled in `share_v1/RareDiseaseDB.html` and can be opened directly in a browser for read-only browsing. When served through `webapp.py`, the same viewer is enhanced with a link to the review queue, and its **Submit a review** form posts to the local service. The backend stores requests in a separate SQLite database and protects the administrator queue with a token. Accepted requests are recorded for a curator to apply through the project's data update process; the app does not edit catalog records automatically.

## Repository contents

| Path | Purpose |
| --- | --- |
| `share_v1/RareDiseaseDB.html` | Self-contained viewer snapshot, including the catalog data and submission form |
| `webapp.py` | Python HTTP server, review API, admin queue, and token management |
| `review_data/` | Runtime review database and locally generated admin token; created on first run and excluded from Git |
| `Dockerfile`, `compose.yaml` | Optional container setup with a persistent local review-data volume |
| `Caddyfile.example` | Example reverse-proxy configuration |

The HTML snapshot contains a copy of the catalog for browsing. The source SQLite database and upstream data-refresh pipeline are not included in this repository.

## Requirements

- Python 3.10 or newer
- No third-party Python packages for local use
- Docker Compose (optional, for containerized use)

## Run locally

```sh
python3 webapp.py
```

Open [http://127.0.0.1:8001](http://127.0.0.1:8001) to browse the viewer and submit a review request. Open [http://127.0.0.1:8001/review-admin](http://127.0.0.1:8001/review-admin) to sign in to the review queue. On first startup, the server prints a generated admin token and saves it at `review_data/.review_admin_token`. Keep the token private. Press Ctrl+C to stop the server.

You can set `RDC_HOST` and `RDC_PORT` to change the listening address and port. By default, the service only listens on localhost.

## Run with Docker Compose

Create a local environment file from the example, then start the app:

```sh
cp .env.example .env
# Set RDC_REVIEW_ADMIN_TOKEN in .env for production-style use.
docker compose up -d --build
```

The app will be available at [http://127.0.0.1:8001](http://127.0.0.1:8001). Compose uses a persistent named volume for the review store and locally generated token, so they survive container restarts. To stop it, run `docker compose down`.

For remote access, place the service behind HTTPS and a reverse proxy. `Caddyfile.example` shows a minimal Caddy configuration. Do not expose the development server directly to the public internet.

## Configuration

Settings can be supplied as environment variables or in a local `.env` file. `.env` is ignored by Git.

| Variable | Default | Purpose |
| --- | --- | --- |
| `RDC_HOST` | `127.0.0.1` | Address to bind the server |
| `RDC_PORT` | `8001` | Port to bind the server |
| `RDC_DATABASE_HTML` | `share_v1/RareDiseaseDB.html` | Path to the viewer HTML |
| `RDC_REVIEW_STORE` | `review_data/review.sqlite` | Path to the persistent suggestions database |
| `RDC_REVIEW_TOKEN_FILE` | `review_data/.review_admin_token` | Path for a generated local admin token |
| `RDC_REVIEW_ADMIN_TOKEN` | Generated on first run | Admin token; required with at least 32 characters for production binding |
| `RDC_ENV` | `development` | Set to `production` to enable non-localhost binding checks |
| `RDC_TRUSTED_PROXY` | Empty | Comma-separated proxy IPs trusted for forwarded client addresses |

When binding beyond localhost, set `RDC_ENV=production` and configure a private `RDC_REVIEW_ADMIN_TOKEN` containing at least 32 characters. Configure `RDC_TRUSTED_PROXY` only with proxy addresses you control.

## Review workflow and limitations

Submissions are stored separately from the catalog. Reviewers can add notes and record accepted, rejected, or pending decisions. These decisions do not update the bundled viewer data automatically. The review token is shared, reviewer names are self-reported, and the request rate limit is in memory. A public deployment should use organization-managed authentication, persistent and backed-up storage, HTTPS, and infrastructure-level rate limiting.

## Data sources and currency

The viewer’s **Sources & method** section describes its sources and how selected fields are derived. The bundled data is a snapshot and may become out of date; consult those source notes before relying on individual records.
