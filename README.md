# Fact sheet automation

The generator keeps the existing scraping, AI content, template selection, and
PDF-template workflow, while treating layout as a constrained rendering step.

## Layout safeguards

- Every template has explicit text and image regions.
- Text regions include internal padding and a readable minimum font size.
- Wrapping splits unusually long medical terms instead of allowing them to
  escape a box.
- Content that cannot fit at the minimum size raises `LayoutError`, allowing
  generation to retry rather than silently producing unreadable output.
- Images preserve their source aspect ratio, are centered inside their slot,
  and are rejected if their calculated bounds escape the slot.
- A template rejects more images than it has assigned slots.

## Validation

Run the deterministic renderer tests without calling the AI services:

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```

The tests render every supported template family with representative content,
check that each output is a single-page PDF, exercise long-word wrapping, and
verify that unusable text is rejected instead of being shrunk indefinitely.

## Local database and fact-sheet viewer

Start the local website from this folder:

```powershell
python webapp.py --host 127.0.0.1 --port 8001
```

Open `http://127.0.0.1:8001/`. The database remains backed by the existing
`share_v0/data/rare_disease_db.sqlite` file. A disease detail page includes
**View generated fact sheet**; the first view creates a PDF, later views reuse
the saved version, and explicit regeneration creates a new version. Generated
PDFs and version/review metadata are kept under `fact_sheets/` in a companion
store, not in the source database. Human review is tracked independently from
the database's record review status.

Generation uses `API_KEY` and optional `AI_SERVER_URL`, `AI_TEXT_MODEL`,
`AI_VISION_MODEL`, and `AI_TIMEOUT_MS` environment settings. The generator
loads values from this folder's `.env` file at runtime without printing them.
