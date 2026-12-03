# Rare Disease Compendium and Fact Sheet Generator

A Python application for exploring a rare-disease database, collecting suggested record corrections for human review, and generating illustrated fact-sheet PDFs from database entries.

The application keeps review suggestions and generated-sheet history in a companion SQLite store. A suggestion decision does not edit the source disease database. Fact-sheet human-review status is tracked separately from database review.

## Features

- Browse the rare-disease database through its bundled HTML viewer
- Submit proposed corrections with a rationale, optional source URL, and optional contact email
- Review suggestions in a token-protected admin queue
- Generate a fact-sheet PDF from a database entry using an AI text and vision service
- Select among PDF templates and local medical illustrations
- Save generated versions and view their history
- Regenerate a sheet with additional instructions
- Record whether a generated sheet has received human review
- Keep deterministic PDF layout safeguards and renderer tests
- Run locally with Python or as a single-container Docker Compose service

## Application flow

1. The browser loads the database viewer and reads disease data from the source SQLite database.
2. Visitors may submit suggested updates. Suggestions are saved as pending review records and do not alter the source database.
3. A reviewer signs in with the admin token and records a decision, note, and reviewer-entered name.
4. A user can request a fact sheet for a disease. The generator combines database context, available organization information, AI-generated content, a selected template, and local images to create a PDF.
5. Generated PDFs and version metadata are stored separately from the source database. A reviewer can mark a generated version as human-reviewed.

## Architecture

| File or directory | Purpose |
| --- | --- |
| `webapp.py` | HTTP server, database viewer integration, review API and queue, fact-sheet viewer, generation jobs, and PDF delivery |
| `main.py` | AI-assisted content generation, template selection, and deterministic PDF rendering |
| `scrape.py` | Fetches and extracts readable text from organization source pages |
| `templates/` | PDF layouts used by the renderer |
| `images/` | Local illustrations available to the generator |
| `alliance_data.csv` | Input data used by the standalone generator command |
| `test_layout.py` | Deterministic PDF renderer tests |
| `share_v0/` | Expected location for the source database and database-viewer HTML; large working data files are not committed |
| `fact_sheets/` | Runtime review store, generated PDFs, and local admin-token file; runtime data is excluded from Git |
| `Dockerfile`, `compose.yaml` | Single-server container setup |

The web server uses Python's standard-library `ThreadingHTTPServer`. The source disease database is opened read-only. Review suggestions, sheet-version metadata, and generated PDFs are kept in separate writable storage.

## Requirements

- Python 3.10 or newer
- Packages listed in `requirements.txt`: `pdfrw`, `Pillow`, and `reportlab`
- A compatible AI service and API key for fact-sheet generation
- The source disease database and database-viewer HTML files

The repository includes generator code, templates, and image assets. It does not include the large, data-specific files `share_v0/data/rare_disease_db.sqlite` or `share_v0/RareDiseaseDB.html`. Obtain the approved project data separately and place it in `share_v0/`, or set `RDC_DISEASE_DB` and `RDC_DATABASE_HTML` to their locations.

## Quick start

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Add your AI service key to the local `.env` file. Set `RDC_REVIEW_ADMIN_TOKEN` there if you want a fixed token; otherwise, the local server creates and prints one on first startup.

Start the app:

```powershell
.\.venv\Scripts\python.exe webapp.py
```

Open `http://127.0.0.1:8001/`. The database viewer contains the review-request form and disease entries with fact-sheet controls. The admin queue is available from Admin sign in.

### macOS and Linux

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Add your AI service key to `.env`, then run:

```sh
python webapp.py
```

## Generate a fact sheet from the command line

The web application can generate a sheet from a disease entry. A standalone command is also available:

```powershell
.\.venv\Scripts\python.exe main.py --row 19
```

The `--row` option is a zero-based row index in `alliance_data.csv` (excluding the header). The command needs the AI service configured and a reachable organization source URL for the selected row.

## Configuration

The application loads settings from the process environment and the local `.env` file.

| Variable | Default | Purpose |
| --- | --- | --- |
| `API_KEY` | None | Required for fact-sheet generation |
| `AI_SERVER_URL` | `https://ai.hackclub.com/proxy/v1` | OpenAI-compatible AI service endpoint |
| `AI_TEXT_MODEL` | Generator default | Text-generation model |
| `AI_VISION_MODEL` | Generator default | Vision-capable model used for design selection |
| `AI_TIMEOUT_MS` | `120000` | AI request timeout |
| `RDC_DISEASE_DB` | `share_v0/data/rare_disease_db.sqlite` | Source SQLite database |
| `RDC_DATABASE_HTML` | `share_v0/RareDiseaseDB.html` | HTML database viewer |
| `RDC_FACT_SHEET_STORE` | `fact_sheets/store.sqlite` | Review and generated-version metadata |
| `RDC_PDF_ROOT` | `fact_sheets/generated` | Generated PDF directory |
| `RDC_REVIEW_TOKEN_FILE` | `fact_sheets/.review_admin_token` | Local admin-token file |
| `RDC_REVIEW_ADMIN_TOKEN` | Generated locally when unset | Admin token; required for production binding |
| `RDC_HOST` | `127.0.0.1` | Server bind address |
| `RDC_PORT` | `8001` | Server port |
| `RDC_ENV` | `development` | Set to `production` to enable production binding checks |
| `RDC_TRUSTED_PROXY` | Empty | Trusted proxy addresses for forwarded client IPs |

Keep `.env` private and out of Git. For non-localhost binding, use `RDC_ENV=production` and configure an admin token of at least 32 characters. See `compose.yaml` for the single-server container configuration.

## Data and output

- The app reads the source disease database without modifying it.
- Review suggestions and decisions are stored in `fact_sheets/store.sqlite`.
- Fact-sheet version metadata is stored in the same companion database.
- Generated PDFs are written under `fact_sheets/generated/`.
- Keep the SQLite database and output directory on persistent writable storage and back them up.
- The review queue and fact-sheet history are separate from the source disease data.

Generated medical information should be checked by a qualified human before it is shared. The app tracks human-review status for each generated sheet; this does not verify the reviewer's identity or certify the content.

## Running with Docker Compose

The Compose setup runs the application in one container and binds the published port to host loopback (`127.0.0.1:8001`). It mounts `share_v0/` read-only and persists review data and generated PDFs under `fact_sheets/`.

Configure `.env`, then run:

```sh
docker compose up -d --build
docker compose logs -f compendium
```

Place an HTTPS reverse proxy in front of the local service for remote access. Do not expose the application port directly to the public internet. See `Caddyfile.example` for a starter Caddy configuration.

## Tests

Run deterministic renderer tests without calling the AI service:

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```

The tests cover template rendering, image placement, long-word wrapping, and rejection of content that cannot fit safely.
