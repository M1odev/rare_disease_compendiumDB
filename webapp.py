"""Local web viewer for the SQLite rare-disease database and generated fact sheets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from main import generate_fact_sheet
from scrape import scrape_page

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("RDC_DISEASE_DB", ROOT / "share_v0" / "data" / "rare_disease_db.sqlite"))
STORE_PATH = Path(os.environ.get("RDC_FACT_SHEET_STORE", ROOT / "fact_sheets" / "store.sqlite"))
PDF_ROOT = ROOT / "fact_sheets" / "generated"
DB_HTML = ROOT / "share_v0" / "RareDiseaseDB.html"
GENERATOR_VERSION = "2026-10-layout-2"
MAX_INSTRUCTIONS = 3000


def connect_store() -> sqlite3.Connection:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STORE_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS fact_sheet_version (
        version_id TEXT PRIMARY KEY,
        disease_id TEXT NOT NULL,
        disease_name TEXT NOT NULL,
        version INTEGER NOT NULL,
        cache_key TEXT NOT NULL,
        instructions TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL,
        pdf_relpath TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        completed_at TEXT,
        human_reviewed INTEGER NOT NULL DEFAULT 0,
        human_reviewer TEXT,
        human_reviewed_at TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_fact_sheet_lookup ON fact_sheet_version(disease_id, cache_key, state)")
    conn.commit()
    return conn


def disease_record(disease_id: str) -> dict | None:
    uri = f"file:{DB_PATH.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM disease WHERE disease_id = ?", (disease_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        orgs = conn.execute("""SELECT o.org_name, o.url, o.country, o.scope, o.note
            FROM advocacy_link l JOIN advocacy_org o ON o.org_id=l.org_id
            WHERE l.disease_id=? ORDER BY o.org_name LIMIT 5""", (disease_id,)).fetchall()
        result["organizations"] = [dict(o) for o in orgs]
        genes = conn.execute("SELECT gene_symbol, gene_name, association FROM disease_gene WHERE disease_id=? LIMIT 12", (disease_id,)).fetchall()
        result["gene_records"] = [dict(g) for g in genes]
        return result


def fact_context(record: dict) -> str:
    keys = (
        "disease_id", "name", "entity_level", "parent_name", "disorder_type", "inheritance", "genes",
        "prevalence_class", "prevalence_type", "age_of_onset", "approved_drugs", "designated_drugs",
        "pipeline_interventions", "advocacy_orgs", "orphanet_url", "gard_url", "pubmed_url",
    )
    data = {key: record.get(key) for key in keys if record.get(key) not in (None, "")}
    data["gene_records"] = record.get("gene_records", [])
    data["patient_organizations"] = record.get("organizations", [])
    data["source_caution"] = "Database fields are source-linked leads; avoid adding unsupported clinical claims."
    return json.dumps(data, ensure_ascii=False)


def cache_key(record: dict, instructions: str) -> str:
    relevant = fact_context(record)
    raw = json.dumps([GENERATOR_VERSION, relevant, instructions.strip()], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def public_version(row: sqlite3.Row | dict) -> dict:
    item = dict(row)
    return {
        "version_id": item["version_id"], "disease_id": item["disease_id"], "disease_name": item["disease_name"],
        "version": item["version"], "instructions": item["instructions"], "state": item["state"],
        "error": item["error"], "created_at": item["created_at"], "completed_at": item["completed_at"],
        "human_reviewed": bool(item["human_reviewed"]), "human_reviewer": item["human_reviewer"],
        "human_reviewed_at": item["human_reviewed_at"],
        "pdf_url": f"/api/fact-sheets/{item['disease_id']}/pdf/{item['version_id']}" if item["state"] == "ready" else None,
    }


def _generate_worker(version_id: str, record: dict, instructions: str) -> None:
    conn = connect_store()
    row = conn.execute("SELECT version, disease_id FROM fact_sheet_version WHERE version_id=?", (version_id,)).fetchone()
    if not row:
        conn.close()
        return
    pdf_rel = Path("generated") / re.sub(r"[^A-Za-z0-9_.:-]+", "_", row["disease_id"]) / f"{row['version']}-{version_id[:8]}.pdf"
    pdf_path = PDF_ROOT.parent / pdf_rel
    org_data = ""
    for organization in record.get("organizations", []):
        url = str(organization.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            try:
                org_data = scrape_page(url)
            except Exception:
                org_data = ""
            if org_data:
                break
    member_org = "; ".join(o["org_name"] for o in record.get("organizations", []) if o.get("org_name"))
    try:
        generate_fact_sheet(
            disease=record["name"], member_org=member_org, org_data=org_data,
            output_path=pdf_path, instructions=instructions, source_context=fact_context(record),
        )
        conn.execute("UPDATE fact_sheet_version SET state='ready', pdf_relpath=?, completed_at=? WHERE version_id=?", (str(pdf_rel), stamp(), version_id))
    except Exception as error:
        # Keep the error useful for the local operator without leaking environment variables.
        conn.execute("UPDATE fact_sheet_version SET state='error', error=?, completed_at=? WHERE version_id=?", (f"{type(error).__name__}: {error}"[:1200], stamp(), version_id))
    conn.commit()
    conn.close()


def start_version(record: dict, instructions: str, force: bool = False) -> dict:
    disease_id = record["disease_id"]
    key = cache_key(record, instructions)
    conn = connect_store()
    if not force:
        row = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? AND cache_key=? ORDER BY version DESC LIMIT 1", (disease_id, key)).fetchone()
        if row:
            conn.close()
            return public_version(row)
    latest = conn.execute("SELECT COALESCE(MAX(version),0) FROM fact_sheet_version WHERE disease_id=?", (disease_id,)).fetchone()[0]
    version_id = uuid.uuid4().hex
    conn.execute("""INSERT INTO fact_sheet_version(version_id,disease_id,disease_name,version,cache_key,instructions,state,created_at)
        VALUES(?,?,?,?,?,?,?,?)""", (version_id, disease_id, record["name"], latest + 1, key, instructions, "generating", stamp()))
    conn.commit()
    result = public_version(conn.execute("SELECT * FROM fact_sheet_version WHERE version_id=?", (version_id,)).fetchone())
    conn.close()
    threading.Thread(target=_generate_worker, args=(version_id, record, instructions), daemon=True).start()
    return result


DATABASE_BUTTON_SCRIPT = r"""<script>
(() => {
  function attachFactSheetLink() {
    const m = location.hash.match(/^#\/disease\/([^?]+)/);
    const app = document.getElementById('app');
    if (!m || !app) return;
    const heading = app.querySelector('h1');
    if (!heading || app.querySelector('.generated-factsheet-link')) return;
    const id = decodeURIComponent(m[1]);
    const link = document.createElement('a');
    link.className = 'btn generated-factsheet-link';
    link.href = '/fact-sheets/' + encodeURIComponent(id);
    link.textContent = 'View generated fact sheet';
    link.style.display = 'inline-block'; link.style.margin = '10px 0 4px';
    heading.insertAdjacentElement('afterend', link);
  }
  addEventListener('hashchange', () => setTimeout(attachFactSheetLink, 0));
  const observer = new MutationObserver(attachFactSheetLink);
  addEventListener('DOMContentLoaded', () => { const app = document.getElementById('app'); if(app) observer.observe(app,{childList:true,subtree:true}); attachFactSheetLink(); });
})();
</script>"""


VIEWER_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Generated fact sheet</title><style>
:root{font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:#1e2932;background:#f4f6f7}*{box-sizing:border-box}body{margin:0}
header{display:flex;gap:12px;align-items:center;padding:12px 20px;background:#fff;border-bottom:1px solid #d7dfe3}a{color:#176087;text-decoration:none}main{max-width:1450px;margin:auto;padding:18px;display:grid;grid-template-columns:minmax(280px,350px) 1fr;gap:16px}.panel,.viewer{background:#fff;border:1px solid #d7dfe3;border-radius:12px;padding:16px}.viewer{min-height:78vh;display:flex;flex-direction:column}h1{font-size:21px;line-height:1.25;margin:0 0 8px}.muted{color:#687780;font-size:13px}.status{padding:4px 9px;border-radius:999px;background:#edf1f2;display:inline-flex;align-items:center;gap:7px;font-size:12px;font-weight:650}.loading-state::before{content:"";width:12px;height:12px;border:2px solid #b9cbd4;border-top-color:#176087;border-radius:50%;animation:spin .8s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}.ready{background:#e2f4e9;color:#176239}.error{background:#fce6e2;color:#8c2e20}textarea,input{font:inherit;width:100%;padding:9px 10px;border:1px solid #cbd5da;border-radius:7px;background:#fff}textarea{min-height:130px;resize:vertical}label{display:block;font-size:13px;font-weight:600;margin:14px 0 5px}button{border:0;border-radius:7px;background:#176087;color:white;padding:9px 13px;font:inherit;font-weight:600;cursor:pointer;margin:10px 0}button.secondary{color:#176087;background:#e5f0f6}.review{margin-top:15px;padding-top:12px;border-top:1px solid #e1e7e9}.review label{display:flex;gap:8px;align-items:center;font-weight:500}.review input[type=checkbox]{width:auto}.pdf{width:100%;height:calc(78vh - 95px);min-height:540px;border:1px solid #d7dfe3;border-radius:6px}.versions{padding-left:18px}.versions button{margin:3px;padding:5px 8px;font-size:12px}#message{min-height:22px;font-size:13px;color:#42545d}.toplink{margin-left:auto}@media(max-width:850px){main{grid-template-columns:1fr}.pdf{height:65vh;min-height:420px}}
</style></head><body><header><a href="/">← Back to database</a><span class="toplink muted">Generated fact sheet · version review is separate from database review</span></header>
<main><aside class="panel"><h1 id="name">Loading entry…</h1><div id="id" class="muted"></div><p id="summary" class="muted"></p><div id="state" class="status loading-state">Loading database entry…</div><button id="retryLoad" class="secondary" hidden>Retry loading</button>
<label for="instructions">Instructions for a regenerated sheet</label><textarea id="instructions" maxlength="3000" placeholder="For example: emphasize inheritance and early symptoms; keep the treatment section concise."></textarea>
<button id="regenerate">Regenerate fact sheet</button><p id="message"></p>
<section class="review"><label><input id="reviewed" type="checkbox"> I have human-reviewed this fact sheet</label><label for="reviewer">Reviewer name (optional)</label><input id="reviewer" maxlength="100" placeholder="Name"><button class="secondary" id="saveReview">Save human review status</button></section>
<h2 style="font-size:15px;margin:22px 0 4px">Previous versions</h2><ol class="versions" id="versions"></ol></aside>
<section class="viewer"><div id="pdfHint" class="muted">Loading the database entry and fact-sheet status…</div><iframe class="pdf" id="pdf" title="Generated fact sheet PDF" hidden></iframe></section></main>
<script>
const diseaseId=decodeURIComponent(location.pathname.split('/').filter(Boolean).pop());let current=null;let timer=null;let loading=false;
const $=s=>document.querySelector(s);const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,body){const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),20000);try{const options={signal:controller.signal};if(body){options.method='POST';options.headers={'Content-Type':'application/json'};options.body=JSON.stringify(body)}const r=await fetch(path,options);const j=await r.json();if(!r.ok)throw Error(j.error||`Request failed (${r.status})`);return j}catch(e){if(e.name==='AbortError')throw Error('The backend request timed out.');throw e}finally{clearTimeout(timeout)}}
function setLoading(message){const state=$('#state'),pdf=$('#pdf'),hint=$('#pdfHint'),retry=$('#retryLoad');if(state){state.textContent=message;state.className='status loading-state'}if(pdf)pdf.hidden=true;if(hint){hint.hidden=false;hint.textContent=message}if(retry)retry.hidden=true}
function setLoadFailure(error){loading=false;const state=$('#state'),message=$('#message'),hint=$('#pdfHint'),retry=$('#retryLoad');if(state){state.textContent='Could not load';state.className='status error'}if(message)message.textContent=error;if(hint)hint.textContent='The server did not respond successfully. Check that the backend is running, then retry.';if(retry)retry.hidden=false}
function show(v){
  current=v;
  const state=$('#state'),reviewed=$('#reviewed'),reviewer=$('#reviewer'),message=$('#message'),pdf=$('#pdf'),hint=$('#pdfHint'),instructions=$('#instructions');
  if(state){state.textContent=v.state==='generating'?'Generating…':v.state==='ready'?(v.human_reviewed?'Human reviewed':'Generated · not human-reviewed'):'Generation failed';state.className='status '+(v.state==='ready'?'ready':v.state==='error'?'error':'loading-state')}
  if(reviewed)reviewed.checked=!!v.human_reviewed;if(reviewer)reviewer.value=v.human_reviewer||'';if(message)message.textContent=v.error||'';
  if(pdf&&hint){if(v.state==='ready'&&v.pdf_url){pdf.src=v.pdf_url+'?v='+encodeURIComponent(v.version_id);pdf.hidden=false;hint.hidden=true}else{pdf.hidden=true;hint.hidden=false;hint.textContent=v.state==='generating'?'Creating the fact sheet from the database entry…':v.error||'The PDF will appear here after it is generated.'}}
  if(instructions)instructions.value=v.instructions||'';
}
async function history(){const j=await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}/history`);$('#versions').innerHTML=j.versions.map(v=>`<li><button class="secondary" data-version="${esc(v.version_id)}">v${v.version} · ${esc(v.state)}${v.human_reviewed?' · reviewed':''}</button></li>`).join('')||'<li class="muted">No versions yet</li>';$('#versions').querySelectorAll('[data-version]').forEach(b=>b.onclick=async()=>{try{show(await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}/version/${encodeURIComponent(b.dataset.version)}`));poll()}catch(e){$('#message').textContent=e.message}})}
async function poll(){if(!current)return;if(timer)clearTimeout(timer);if(current.state==='generating'){timer=setTimeout(async()=>{try{current=await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}`);show(current);await history();poll()}catch(e){$('#message').textContent=e.message}},1800)}}
async function init(){
  if(loading)return;
  loading=true;$('#name').textContent='Loading entry…';$('#message').textContent='';$('#retryLoad').hidden=true;
  const delays=[0,1000,2000,4000,7000,10000];let lastError='The backend did not respond.';let disease=null;
  for(let attempt=0;attempt<delays.length;attempt++){
    if(delays[attempt])await new Promise(resolve=>setTimeout(resolve,delays[attempt]));
    setLoading(attempt?`Still loading database entry… retry ${attempt} of ${delays.length-1}`:'Loading database entry…');
    try{disease=await api(`/api/disease/${encodeURIComponent(diseaseId)}`);break}catch(e){lastError=e.message}
  }
  if(!disease){setLoadFailure(lastError);return}
  $('#name').textContent=disease.name;$('#id').textContent=disease.disease_id;
  $('#summary').textContent=[disease.entity_level,disease.inheritance?`Inheritance: ${disease.inheritance}`:'',disease.genes?`Genes: ${disease.genes}`:''].filter(Boolean).join(' · ');
  setLoading('Loading fact-sheet status…');
  try{
    current=await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}`);
    loading=false;show(current);
    try{await history()}catch(e){$('#message').textContent=e.message}
    poll();
  }catch(e){setLoadFailure(e.message)}
}
$('#regenerate').onclick=async()=>{try{$('#message').textContent='Starting a new version…';current=await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}/regenerate`,{instructions:$('#instructions').value});show(current);await history();poll()}catch(e){$('#message').textContent=e.message}};
$('#saveReview').onclick=async()=>{try{if(!current)throw Error('No fact sheet version is selected.');current=await api(`/api/fact-sheets/${encodeURIComponent(diseaseId)}/review`,{version_id:current.version_id,human_reviewed:$('#reviewed').checked,reviewer:$('#reviewer').value});show(current);await history();$('#message').textContent='Human review status saved.'}catch(e){$('#message').textContent=e.message}};
 $('#retryLoad').onclick=init;
 init();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "RareDiseaseFactSheets/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    def send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value: dict, status: int = 200) -> None:
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def body(self) -> dict:
        length = min(int(self.headers.get("Content-Length", "0")), 10000)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as error:
            raise ValueError("Request body must be valid JSON") from error

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path in {"/", "/database"}:
            if not DB_HTML.exists():
                return self.send_json({"error": f"Database HTML not found: {DB_HTML}"}, 404)
            html = DB_HTML.read_text(encoding="utf-8").replace("</body>", DATABASE_BUTTON_SCRIPT + "</body>")
            return self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
        if path.startswith("/fact-sheets/"):
            return self.send_bytes(VIEWER_HTML.encode("utf-8"), "text/html; charset=utf-8")
        parts = [p for p in path.split("/") if p]
        try:
            if len(parts) == 3 and parts[:2] == ["api", "disease"]:
                record = disease_record(parts[2])
                if not record:
                    return self.send_json({"error": "Database entry not found"}, 404)
                return self.send_json({k: record.get(k) for k in ("disease_id", "name", "entity_level", "inheritance", "genes")})
            if len(parts) == 3 and parts[:2] == ["api", "fact-sheets"]:
                record = disease_record(parts[2])
                if not record:
                    return self.send_json({"error": "Database entry not found"}, 404)
                return self.send_json(start_version(record, ""))
            if len(parts) == 4 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "history":
                conn = connect_store()
                rows = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? ORDER BY version DESC", (parts[2],)).fetchall()
                conn.close()
                return self.send_json({"versions": [public_version(r) for r in rows]})
            if len(parts) == 5 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "version":
                conn = connect_store()
                row = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? AND version_id=?", (parts[2], parts[4])).fetchone()
                conn.close()
                return self.send_json(public_version(row) if row else {"error": "Version not found"}, 200 if row else 404)
            if len(parts) == 5 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "pdf":
                conn = connect_store()
                row = conn.execute("SELECT pdf_relpath,state FROM fact_sheet_version WHERE disease_id=? AND version_id=?", (parts[2], parts[4])).fetchone()
                conn.close()
                if not row or row["state"] != "ready" or not row["pdf_relpath"]:
                    return self.send_json({"error": "PDF is not ready"}, 404)
                pdf_path = (PDF_ROOT.parent / row["pdf_relpath"]).resolve()
                if not pdf_path.is_relative_to(PDF_ROOT.resolve()) or not pdf_path.is_file():
                    return self.send_json({"error": "PDF file is missing"}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", f'inline; filename="{pdf_path.name}"')
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(pdf_path.stat().st_size))
                self.end_headers()
                with pdf_path.open("rb") as f:
                    while chunk := f.read(1024 * 1024):
                        self.wfile.write(chunk)
                return
            return self.send_json({"error": "Not found"}, 404)
        except Exception as error:
            return self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)

    def do_POST(self) -> None:
        parts = [unquote(p) for p in urlparse(self.path).path.split("/") if p]
        try:
            payload = self.body()
            if len(parts) == 4 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "regenerate":
                instructions = str(payload.get("instructions", "")).strip()
                if len(instructions) > MAX_INSTRUCTIONS:
                    return self.send_json({"error": f"Instructions must be {MAX_INSTRUCTIONS} characters or fewer."}, 400)
                record = disease_record(parts[2])
                if not record:
                    return self.send_json({"error": "Database entry not found"}, 404)
                return self.send_json(start_version(record, instructions, force=True), 202)
            if len(parts) == 4 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "review":
                version_id = str(payload.get("version_id", ""))
                reviewed = bool(payload.get("human_reviewed"))
                reviewer = str(payload.get("reviewer", "")).strip()[:100] or None
                conn = connect_store()
                row = conn.execute("SELECT state FROM fact_sheet_version WHERE disease_id=? AND version_id=?", (parts[2], version_id)).fetchone()
                if not row:
                    conn.close()
                    return self.send_json({"error": "Fact sheet version not found"}, 404)
                if row["state"] != "ready":
                    conn.close()
                    return self.send_json({"error": "Only a generated fact sheet can be marked human-reviewed."}, 409)
                conn.execute("UPDATE fact_sheet_version SET human_reviewed=?, human_reviewer=?, human_reviewed_at=? WHERE version_id=?", (int(reviewed), reviewer if reviewed else None, stamp() if reviewed else None, version_id))
                conn.commit()
                result = public_version(conn.execute("SELECT * FROM fact_sheet_version WHERE version_id=?", (version_id,)).fetchone())
                conn.close()
                return self.send_json(result)
            return self.send_json({"error": "Not found"}, 404)
        except ValueError as error:
            return self.send_json({"error": str(error)}, 400)
        except Exception as error:
            return self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Serve the rare-disease database with generated fact sheets")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    if not DB_PATH.is_file():
        raise SystemExit(f"Disease database does not exist: {DB_PATH}")
    store = connect_store()
    store.execute("UPDATE fact_sheet_version SET state='error', error='Generation was interrupted when the backend restarted.', completed_at=? WHERE state='generating'", (stamp(),))
    store.commit()
    store.close()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Database and fact sheet viewer available at http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
