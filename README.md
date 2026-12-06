# Rare Disease CompendiumDB

Rare Disease CompendiumDB is a Python web application for exploring a rare-disease catalog, collecting proposed record corrections, and creating illustrated fact-sheet PDFs from disease entries. It combines a read-only SQLite source database and browser viewer with a separate review workflow and a PDF generator.

Disease records include structured fields such as inheritance, prevalence, age of onset, linked genes and patient organizations, and external reference links.

The project is designed to keep source records, community suggestions, and generated fact sheets distinct. Reviewing a suggestion does not automatically change the disease database, and the human-review status on a fact sheet is tracked separately from decisions about database records.

## Project features

- **Disease catalog viewer:** Browse disease records through the HTML database viewer backed by SQLite.
- **Correction suggestions:** Visitors can suggest a field change for a disease or related record, explain why, and optionally add a source URL and contact email.
- **Admin review queue:** Reviewers use an admin token to examine suggestions, add a note, and mark them accepted, rejected, or pending. Decisions are recorded for review but do not edit the source database.
- **Fact-sheet generation:** Generate an illustrated PDF using disease context, optional organization information, and an AI service for content and design choices.
- **Layouts and illustrations:** The generator selects from PDF layouts and locally stored medical illustrations; rendering and fit checks are handled programmatically.
- **Version history:** Keep prior generated PDFs and metadata, regenerate with additional instructions, and mark individual versions as human-reviewed.
- **Local or containerized operation:** Run the web app with Python or use the included Docker Compose configuration.

## How it works

1. The web application serves the database viewer and reads disease records from the source SQLite database.
2. A visitor can submit a proposed correction. The app records it as a pending suggestion in a separate review store.
3. An administrator opens the protected review queue and records a decision, reviewer name, and optional note. Accepted suggestions remain suggestions; database changes must be applied separately.
4. A user can request a fact sheet for a disease. The generator gathers relevant disease context and, where available, organization-page text; an AI service supplies content and design choices.
5. The renderer combines that content with a PDF layout and local illustrations, then saves the PDF and version metadata in the fact-sheet store.
6. A reviewer can mark a particular generated version as human-reviewed. This records a review status; it does not verify reviewer identity or certify medical accuracy.

## Repository structure

| Path | Purpose |
| --- | --- |
| `webapp.py` | Web server, disease viewer integration, suggestion review API, fact-sheet workflow, and PDF delivery |
| `main.py` | AI-assisted fact-sheet content and design generation, template selection, PDF rendering, and standalone generator command |
| `scrape.py` | Retrieves and extracts readable text from organization source pages |
| `templates/` | PDF layouts used by the generator |
| `images/` | Local illustrations available to generated sheets |
| `alliance_data.csv` | Input records used by the standalone generator command |
| `share_v0/` | Expected location for the source SQLite database and HTML viewer; large data files are not committed |
| `fact_sheets/` | Runtime store for review metadata, generated PDFs, and the local admin-token file; excluded from Git |
| `test_layout.py` | Deterministic tests for PDF rendering and layout behavior |
| `Dockerfile`, `compose.yaml` | Single-container deployment configuration |
| `Caddyfile.example` | Example reverse-proxy configuration for remote access |

## Requirements

- Python 3.10 or newer
- Packages listed in `requirements.txt` (`pdfrw`, `Pillow`, and `reportlab`)
- The source SQLite database and its HTML viewer
- A compatible AI service and API key to generate fact sheets

The repository contains the application code, PDF templates, and image assets. It does not include the large data files `share_v0/data/rare_disease_db.sqlite` and `share_v0/RareDiseaseDB.html`. Obtain the project data separately and place those files in `share_v0/`, or set `RDC_DISEASE_DB` and `RDC_DATABASE_HTML` to their locations.

## Run locally

### macOS and Linux

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Add your AI service key to the local `.env` file. To use a fixed review token, set `RDC_REVIEW_ADMIN_TOKEN`; otherwise, the application creates a local token the first time it starts.

Start the web app:

```sh
python webapp.py
```

Open <http://127.0.0.1:8001/>. The database viewer provides the disease catalog, suggestion form, and fact-sheet controls. Use **Admin sign in** to open the suggestion review queue.

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Add the AI service key and, if desired, `RDC_REVIEW_ADMIN_TOKEN` to `.env`, then run:

```powershell
.\.venv\Scripts\python.exe webapp.py
```

Open <http://127.0.0.1:8001/> in a browser.

## Generate from the command line

The project also supports standalone generation from a row in `alliance_data.csv`:

```sh
python main.py --row 19
```

`--row` is a zero-based data-row index, excluding the CSV header. The command needs a configured AI service and a reachable organization source URL for that row.

## Configuration

Settings are read from the process environment and, for local development, the `.env` file.

| Variable | Default | Purpose |
| --- | --- | --- |
| `API_KEY` | Not set | API key for fact-sheet generation |
| `AI_SERVER_URL` | `https://ai.hackclub.com/proxy/v1` | OpenAI-compatible AI service endpoint |
| `AI_TEXT_MODEL` | Generator default | Model used for text generation |
| `AI_VISION_MODEL` | Generator default | Vision-capable model used for design selection |
| `AI_TIMEOUT_MS` | `120000` | AI request timeout in milliseconds |
| `RDC_DISEASE_DB` | `share_v0/data/rare_disease_db.sqlite` | Source SQLite database path |
| `RDC_DATABASE_HTML` | `share_v0/RareDiseaseDB.html` | HTML database viewer path |
| `RDC_FACT_SHEET_STORE` | `fact_sheets/store.sqlite` | SQLite store for suggestions and fact-sheet version metadata |
| `RDC_PDF_ROOT` | `fact_sheets/generated` | Directory for generated PDFs |
| `RDC_REVIEW_TOKEN_FILE` | `fact_sheets/.review_admin_token` | File used to persist the local admin token |
| `RDC_REVIEW_ADMIN_TOKEN` | Generated locally when unset | Admin token for the protected suggestion-review queue |
| `RDC_HOST` | `127.0.0.1` | Web server bind address |
| `RDC_PORT` | `8001` | Web server port |
| `RDC_ENV` | `development` | Set to `production` to enable production binding checks |
| `RDC_TRUSTED_PROXY` | Empty | Trusted proxy addresses for forwarded client IPs |

Keep `.env` private and out of Git. For non-localhost binding, set `RDC_ENV=production` and configure a review admin token of at least 32 characters. Use HTTPS through a reverse proxy for remote access.

## Data and review storage

- The source disease database is opened read-only by the web app.
- Suggested corrections, their review decisions, and fact-sheet version metadata are stored in the companion SQLite database configured by `RDC_FACT_SHEET_STORE`.
- Generated PDFs are written beneath `RDC_PDF_ROOT`.
- The source disease data is separate from this writable review and output storage. Back up the companion database and generated PDF directory to preserve suggestions, decisions, and sheet history.
- Fact sheets contain AI-generated medical information. Have a qualified human check a sheet before sharing it; the review flag is a record of status, not a clinical validation.

## Run with Docker Compose

The Compose configuration runs a single application container, binds the published port to host loopback (`127.0.0.1:8001`), mounts `share_v0/` read-only, and persists the review store and generated PDFs under `fact_sheets/`.

Configure `.env`, make sure the source database and viewer files are present, then start the service:

```sh
docker compose up -d --build
docker compose logs -f compendium
```

For remote access, place an HTTPS reverse proxy in front of the local service instead of exposing the application port directly. `Caddyfile.example` provides a starting point for Caddy.

## Tests

Run the deterministic renderer tests without calling the AI service:

```sh
python -m unittest discover -s . -p 'test_*.py' -v
```

The tests cover template rendering, image placement, long-word wrapping, and rejection of content that cannot fit safely.
