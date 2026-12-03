"""Local web viewer for the SQLite rare-disease database and generated fact sheets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from main import generate_fact_sheet
from scrape import scrape_page

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("RDC_DISEASE_DB", ROOT / "share_v0" / "data" / "rare_disease_db.sqlite")).resolve()
STORE_PATH = Path(os.environ.get("RDC_FACT_SHEET_STORE", ROOT / "fact_sheets" / "store.sqlite")).resolve()
PDF_ROOT = Path(os.environ.get("RDC_PDF_ROOT", ROOT / "fact_sheets" / "generated")).resolve()
DB_HTML = Path(os.environ.get("RDC_DATABASE_HTML", ROOT / "share_v0" / "RareDiseaseDB.html")).resolve()
GENERATOR_VERSION = "2026-10-layout-2"
MAX_INSTRUCTIONS = 3000
MAX_REQUEST_BYTES = 16_384
REVIEW_TOKEN_PATH = Path(os.environ.get("RDC_REVIEW_TOKEN_FILE", ROOT / "fact_sheets" / ".review_admin_token")).resolve()
GENERATION_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fact-sheet")
GENERATION_SLOTS = threading.BoundedSemaphore(4)
SUGGESTION_LIMIT = 8
SUGGESTION_WINDOW_SECONDS = 15 * 60
GENERATION_LIMIT = 10
GENERATION_WINDOW_SECONDS = 60 * 60
_suggestion_requests: dict[str, list[float]] = {}
_generation_requests: dict[str, list[float]] = {}
_suggestion_requests_lock = threading.Lock()


class ServiceBusyError(RuntimeError):
    pass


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
    conn.execute("""CREATE TABLE IF NOT EXISTS review_suggestion (
        suggestion_id TEXT PRIMARY KEY,
        entity_type TEXT NOT NULL,
        entry_id TEXT NOT NULL,
        field TEXT NOT NULL,
        suggested_value TEXT NOT NULL,
        rationale TEXT NOT NULL,
        source_url TEXT NOT NULL DEFAULT '',
        submitter_email TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        admin_note TEXT NOT NULL DEFAULT '',
        reviewed_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        reviewed_at TEXT
    )""")
    review_columns = {row[1] for row in conn.execute("PRAGMA table_info(review_suggestion)")}
    if "reviewed_by" not in review_columns:
        conn.execute("ALTER TABLE review_suggestion ADD COLUMN reviewed_by TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_review_queue ON review_suggestion(status, created_at)")
    conn.commit()
    return conn


def review_admin_token() -> tuple[str, bool]:
    """Return the local admin token and whether it was just created."""
    configured = os.environ.get("RDC_REVIEW_ADMIN_TOKEN", "").strip()
    if configured:
        return configured, False
    REVIEW_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if REVIEW_TOKEN_PATH.is_file():
        return REVIEW_TOKEN_PATH.read_text(encoding="utf-8").strip(), False
    token = secrets.token_urlsafe(32)
    REVIEW_TOKEN_PATH.write_text(token, encoding="utf-8")
    return token, True


def load_runtime_env() -> None:
    """Load non-overriding key/value settings from the project .env file."""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def authorized_admin(handler: BaseHTTPRequestHandler) -> bool:
    supplied = handler.headers.get("Authorization", "")
    token = supplied.removeprefix("Bearer ").strip()
    expected, _ = review_admin_token()
    return bool(token) and secrets.compare_digest(token, expected)


def allow_suggestion_request(client_ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - SUGGESTION_WINDOW_SECONDS
    with _suggestion_requests_lock:
        recent = [value for value in _suggestion_requests.get(client_ip, []) if value > cutoff]
        if len(recent) >= SUGGESTION_LIMIT:
            _suggestion_requests[client_ip] = recent
            return False
        recent.append(now)
        _suggestion_requests[client_ip] = recent
        if len(_suggestion_requests) > 5000:
            for ip in [ip for ip, values in _suggestion_requests.items() if not values or values[-1] <= cutoff]:
                _suggestion_requests.pop(ip, None)
        return True


def allow_generation_request(client_ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - GENERATION_WINDOW_SECONDS
    with _suggestion_requests_lock:
        recent = [value for value in _generation_requests.get(client_ip, []) if value > cutoff]
        if len(recent) >= GENERATION_LIMIT:
            _generation_requests[client_ip] = recent
            return False
        recent.append(now)
        _generation_requests[client_ip] = recent
        if len(_generation_requests) > 5000:
            for ip in [ip for ip, values in _generation_requests.items() if not values or values[-1] <= cutoff]:
                _generation_requests.pop(ip, None)
        return True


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
    # Disease identifiers such as ``ORPHA:88673`` contain a colon. Colons are
    # invalid in Windows path components, so keep the on-disk name portable.
    safe_disease_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", row["disease_id"]).strip("._") or "entry"
    pdf_rel = Path("generated") / safe_disease_id / f"{row['version']}-{version_id[:8]}.pdf"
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
        if os.environ.get("RDC_ENV", "development").lower() == "production":
            print(f"Fact-sheet generation failed: {type(error).__name__}", flush=True)
            public_error = "Generation failed. Please contact the site administrator."
        else:
            public_error = f"{type(error).__name__}: {error}"[:1200]
        conn.execute("UPDATE fact_sheet_version SET state='error', error=?, completed_at=? WHERE version_id=?", (public_error, stamp(), version_id))
    conn.commit()
    conn.close()


def _run_generation_worker(version_id: str, record: dict, instructions: str) -> None:
    try:
        _generate_worker(version_id, record, instructions)
    except Exception as error:
        print(f"Fact-sheet worker failed: {type(error).__name__}", flush=True)
        try:
            conn = connect_store()
            conn.execute("UPDATE fact_sheet_version SET state='error', error='Generation failed. Please contact the site administrator.', completed_at=? WHERE version_id=? AND state='generating'", (stamp(), version_id))
            conn.commit()
            conn.close()
        except Exception as persistence_error:
            print(f"Could not record generation failure: {type(persistence_error).__name__}", flush=True)
    finally:
        GENERATION_SLOTS.release()


def start_version(record: dict, instructions: str, force: bool = False) -> dict:
    disease_id = record["disease_id"]
    key = cache_key(record, instructions)
    conn = connect_store()
    if not force:
        row = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? AND cache_key=? ORDER BY version DESC LIMIT 1", (disease_id, key)).fetchone()
        if row:
            conn.close()
            return public_version(row)
    if not GENERATION_SLOTS.acquire(blocking=False):
        conn.close()
        raise ServiceBusyError("The fact-sheet generation queue is full. Please retry in a few minutes.")
    version_id = uuid.uuid4().hex
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not force:
            cached = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? AND cache_key=? ORDER BY version DESC LIMIT 1", (disease_id, key)).fetchone()
            if cached:
                conn.commit()
                result = public_version(cached)
                conn.close()
                GENERATION_SLOTS.release()
                return result
        latest = conn.execute("SELECT COALESCE(MAX(version),0) FROM fact_sheet_version WHERE disease_id=?", (disease_id,)).fetchone()[0]
        conn.execute("""INSERT INTO fact_sheet_version(version_id,disease_id,disease_name,version,cache_key,instructions,state,created_at)
            VALUES(?,?,?,?,?,?,?,?)""", (version_id, disease_id, record["name"], latest + 1, key, instructions, "generating", stamp()))
        conn.commit()
        result = public_version(conn.execute("SELECT * FROM fact_sheet_version WHERE version_id=?", (version_id,)).fetchone())
    except Exception:
        conn.rollback()
        conn.close()
        GENERATION_SLOTS.release()
        raise
    conn.close()
    try:
        GENERATION_POOL.submit(_run_generation_worker, version_id, record, instructions)
    except RuntimeError as error:
        conn = connect_store()
        conn.execute("UPDATE fact_sheet_version SET state='error', error='Generation queue is unavailable.', completed_at=? WHERE version_id=?", (stamp(), version_id))
        conn.commit()
        conn.close()
        GENERATION_SLOTS.release()
        raise ServiceBusyError("The fact-sheet generation queue is unavailable. Please retry.") from error
    return result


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


REVIEW_ADMIN_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Review requests</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#22313a;font:15px/1.5 system-ui,"Segoe UI",sans-serif}header{padding:14px 22px;background:#fff;border-bottom:1px solid #d8e0e3}main{max-width:1000px;margin:26px auto;padding:0 16px}section,.request{background:#fff;border:1px solid #d8e0e3;border-radius:10px;padding:18px;margin:14px 0}h1{margin:0 0 6px;font-size:24px}h2{margin:0 0 8px;font-size:18px}.muted{color:#667780;font-size:13px}label{display:block;margin:12px 0 5px;font-weight:600}input,textarea{width:100%;padding:9px;border:1px solid #cbd5da;border-radius:6px;font:inherit}textarea{min-height:75px}button{border:0;border-radius:6px;padding:8px 12px;background:#176087;color:white;font:inherit;font-weight:600;cursor:pointer;margin:8px 6px 0 0}button.secondary{background:#e5f0f6;color:#176087}button.reject{background:#8a3c31}#queue{margin-top:18px}.request header{padding:0;background:none;border:0;display:flex;justify-content:space-between;gap:8px;align-items:start}.request p{margin:8px 0}.error{color:#a22}a{color:#176087;text-decoration:none}
</style></head><body><header><a href="/">← Back to database</a></header><main><h1>Review requests</h1><p class="muted">Review submitted suggestions. Decisions here do not update database records automatically.</p>
<section id="login"><h2>Admin sign in</h2><p class="muted">Enter the review admin token shown when the server starts.</p><label for="token">Admin token</label><input id="token" type="password" autocomplete="current-password"><button id="signin">Sign in</button><p id="loginMessage" class="error"></p></section>
<section id="panel" hidden><label for="reviewerName">Reviewer name (recorded with decisions)</label><input id="reviewerName" maxlength="100" autocomplete="name"><button id="signout" class="secondary">Sign out</button><button id="refresh" class="secondary">Refresh queue</button><div id="queue"></div></section></main>
<script>
const $=s=>document.querySelector(s), esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let token=localStorage.getItem("rdc-review-token")||"";
async function api(url,options={}){const r=await fetch(url,{...options,headers:{"Content-Type":"application/json","Authorization":"Bearer "+token,...options.headers}});const j=await r.json();if(!r.ok)throw Error(j.error||"Request failed");return j}
function signedIn(ok){$("#login").hidden=ok;$("#panel").hidden=!ok}
async function loadQueue(){try{const data=await api("/api/admin/suggestions");$("#queue").innerHTML=data.suggestions.map(s=>`<article class="request"><header><div><h2>${esc(s.entity_type)} · ${esc(s.entry_id)}</h2><span class="muted">${esc(s.created_at)} · ${esc(s.status)}${s.reviewed_by?` · reviewed by ${esc(s.reviewed_by)}`:""}</span></div></header><p><b>Requested change:</b> ${esc(s.field)}</p><p><b>Suggested value:</b><br>${esc(s.suggested_value)}</p><p><b>Reason:</b><br>${esc(s.rationale)}</p>${s.source_url?`<p><a href="${esc(s.source_url)}" target="_blank" rel="noopener">Source</a></p>`:""}${s.submitter_email?`<p><b>Submitter:</b> ${esc(s.submitter_email)}</p>`:""}<label>Reviewer note<textarea id="note-${esc(s.suggestion_id)}">${esc(s.admin_note)}</textarea></label><button data-action="accepted" data-id="${esc(s.suggestion_id)}">Mark reviewed</button><button class="reject" data-action="rejected" data-id="${esc(s.suggestion_id)}">Reject</button><button class="secondary" data-action="pending" data-id="${esc(s.suggestion_id)}">Return to pending</button></article>`).join("")||'<p class="muted">No requests in the queue.</p>'}catch(e){token="";localStorage.removeItem("rdc-review-token");signedIn(false);$("#loginMessage").textContent=e.message}}
$("#signin").onclick=async()=>{token=$("#token").value.trim();try{await api("/api/admin/suggestions");localStorage.setItem("rdc-review-token",token);$("#loginMessage").textContent="";signedIn(true);await loadQueue()}catch(e){token="";$("#loginMessage").textContent=e.message}};
$("#refresh").onclick=loadQueue;$("#signout").onclick=()=>{token="";localStorage.removeItem("rdc-review-token");signedIn(false)};
$("#reviewerName").value=localStorage.getItem("rdc-reviewer-name")||"";
$("#reviewerName").onchange=()=>localStorage.setItem("rdc-reviewer-name",$("#reviewerName").value.trim());
$("#queue").addEventListener("click",async e=>{const b=e.target.closest("button[data-action]");if(!b)return;const reviewer=$("#reviewerName").value.trim();if(b.dataset.action!=="pending"&&!reviewer){alert("Enter your name before recording a review decision.");return}try{await api(`/api/admin/suggestions/${encodeURIComponent(b.dataset.id)}`,{method:"POST",body:JSON.stringify({status:b.dataset.action,admin_note:$("#note-"+CSS.escape(b.dataset.id)).value,reviewed_by:reviewer})});await loadQueue()}catch(err){alert(err.message)}});
signedIn(false);if(token){signedIn(true);loadQueue()}
</script></body></html>"""


DATABASE_PRESENTATION_SCRIPT = r"""<style>
.designation-details{margin-top:5px}
.designation-details>summary,.designation-item>summary{color:var(--accent);cursor:pointer;font-size:13px}
.designation-details ol{margin:6px 0 6px 18px;padding:0}
.designation-details li{margin:6px 0}
.designation-item{background:var(--surface-2);border-radius:6px;padding:5px 8px}
.designation-item p{margin:6px 0 0;font-size:13px;overflow-wrap:anywhere;white-space:pre-wrap}
</style><script>
(() => {
  const compactDesignations = () => {
    for (const label of document.querySelectorAll('#app dl.kv dt')) {
      if (label.textContent.trim() !== 'Designated, not yet approved') continue;
      const value = label.nextElementSibling;
      if (!value || value.dataset.designationsCompact === 'true') continue;
      const names = Array.from(value.childNodes)
        .filter(node => node.nodeType === Node.TEXT_NODE)
        .map(node => node.textContent).join('').trim().split('; ').filter(Boolean);
      if (!names.length) continue;
      const records = Array.from(value.querySelectorAll('a.src')).map(link => link.cloneNode(true));
      value.dataset.designationsCompact = 'true';
      value.replaceChildren();

      const count = document.createElement('span');
      count.textContent = `${names.length} designated ${names.length === 1 ? 'substance' : 'substances'} · not approved`;
      value.append(count);

      const disclosure = document.createElement('details');
      disclosure.className = 'designation-details';
      const disclosureLabel = document.createElement('summary');
      disclosureLabel.textContent = 'View substance details';
      disclosure.append(disclosureLabel);

      const list = document.createElement('ol');
      names.forEach((name, index) => {
        const item = document.createElement('li');
        const detail = document.createElement('details');
        detail.className = 'designation-item';
        const itemLabel = document.createElement('summary');
        itemLabel.textContent = `Substance ${index + 1} · show full name`;
        const fullName = document.createElement('p');
        const caption = document.createElement('b');
        caption.textContent = 'Full recorded name: ';
        fullName.append(caption, document.createTextNode(name));
        detail.append(itemLabel, fullName);
        item.append(detail);
        list.append(item);
      });
      disclosure.append(list);

      if (records.length) {
        const sources = document.createElement('p');
        sources.className = 'small';
        const caption = document.createElement('b');
        caption.textContent = 'Designation records: ';
        sources.append(caption);
        records.forEach(link => sources.append(link));
        disclosure.append(sources);
      }
      value.append(disclosure);
    }
  };
  const app = document.getElementById('app');
  if (!app) return;
  new MutationObserver(compactDesignations).observe(app, {childList: true, subtree: true});
  compactDesignations();
})();
</script>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "RareDiseaseCompendium"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    def send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value: dict, status: int = 200) -> None:
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise ValueError("Request body is too large.")
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("Request body must be valid JSON") from error
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    def client_ip(self) -> str:
        peer = self.client_address[0]
        trusted = {value.strip() for value in os.environ.get("RDC_TRUSTED_PROXY", "").split(",") if value.strip()}
        forwarded = self.headers.get("X-Forwarded-For", "")
        if peer in trusted and forwarded:
            return forwarded.split(",", 1)[0].strip()
        return peer

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path in {"/", "/database"}:
            if not DB_HTML.exists():
                return self.send_json({"error": f"Database HTML not found: {DB_HTML}"}, 404)
            html = DB_HTML.read_text(encoding="utf-8")
            html = html.replace('<a class="btn" href="/review-admin">Admin sign in</a>', '<a href="/review-admin">Admin sign in</a>')
            html = html.replace("</body>", DATABASE_PRESENTATION_SCRIPT + "</body>")
            return self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/review-admin":
            return self.send_bytes(REVIEW_ADMIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/healthz":
            try:
                with sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5) as conn:
                    conn.execute("SELECT 1 FROM disease LIMIT 1").fetchone()
                store = connect_store()
                store.execute("SELECT 1").fetchone()
                store.close()
                return self.send_json({"status": "ok"})
            except (sqlite3.Error, OSError):
                return self.send_json({"status": "unavailable"}, 503)
        if path.startswith("/fact-sheets/"):
            return self.send_bytes(VIEWER_HTML.encode("utf-8"), "text/html; charset=utf-8")
        parts = [p for p in path.split("/") if p]
        try:
            if path == "/api/admin/suggestions":
                if not authorized_admin(self):
                    return self.send_json({"error": "Invalid admin token"}, 401)
                conn = connect_store()
                rows = conn.execute("SELECT * FROM review_suggestion ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC").fetchall()
                conn.close()
                return self.send_json({"suggestions": [dict(row) for row in rows]})
            if len(parts) == 3 and parts[:2] == ["api", "disease"]:
                record = disease_record(parts[2])
                if not record:
                    return self.send_json({"error": "Database entry not found"}, 404)
                return self.send_json({k: record.get(k) for k in ("disease_id", "name", "entity_level", "inheritance", "genes")})
            if len(parts) == 3 and parts[:2] == ["api", "fact-sheets"]:
                record = disease_record(parts[2])
                if not record:
                    return self.send_json({"error": "Database entry not found"}, 404)
                cache = cache_key(record, "")
                conn = connect_store()
                cached = conn.execute("SELECT * FROM fact_sheet_version WHERE disease_id=? AND cache_key=? ORDER BY version DESC LIMIT 1", (parts[2], cache)).fetchone()
                conn.close()
                if cached:
                    return self.send_json(public_version(cached))
                if not allow_generation_request(self.client_ip()):
                    return self.send_json({"error": "Generation limit reached for this address. Try again later."}, 429)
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
        except ServiceBusyError as error:
            return self.send_json({"error": str(error)}, 503)
        except Exception as error:
            if os.environ.get("RDC_ENV", "development").lower() == "production":
                print(f"Request failed: {type(error).__name__}: {error}", flush=True)
                return self.send_json({"error": "The server could not complete the request."}, 500)
            return self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)

    def do_POST(self) -> None:
        parts = [unquote(p) for p in urlparse(self.path).path.split("/") if p]
        try:
            payload = self.body()
            if urlparse(self.path).path == "/api/suggestions":
                client_ip = self.client_ip()
                if not allow_suggestion_request(client_ip):
                    return self.send_json({"error": "Too many suggestions from this address. Try again later."}, 429)
                if str(payload.get("website", "")).strip():
                    return self.send_json({"error": "Suggestion rejected"}, 400)
                entity_type = str(payload.get("entity_type") or ("disease" if payload.get("disease_id") else "other")).strip().lower()[:30]
                if entity_type not in {"disease", "drug", "company", "trial", "other"}:
                    return self.send_json({"error": "Choose a supported entry type."}, 400)
                entry_id = str(payload.get("entry_id") or payload.get("disease_id") or "").strip()[:200]
                field = str(payload.get("field", "")).strip()[:100]
                suggested_value = str(payload.get("suggested_value", "")).strip()[:5000]
                rationale = str(payload.get("rationale", "")).strip()[:3000]
                if not entry_id or not field or not suggested_value or not rationale:
                    return self.send_json({"error": "Entry, field, suggested value, and reason are required."}, 400)
                source_url = str(payload.get("source_url", "")).strip()[:2000]
                parsed_source = urlparse(source_url)
                if source_url and (parsed_source.scheme not in {"http", "https"} or not parsed_source.hostname):
                    return self.send_json({"error": "Source URL must start with http:// or https://."}, 400)
                suggestion_id = uuid.uuid4().hex[:12]
                conn = connect_store()
                conn.execute("""INSERT INTO review_suggestion
                    (suggestion_id,entity_type,entry_id,field,suggested_value,rationale,source_url,submitter_email,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (
                    suggestion_id, entity_type, entry_id, field, suggested_value, rationale,
                    source_url, str(payload.get("submitter_email", "")).strip()[:320], stamp(),
                ))
                conn.commit()
                conn.close()
                return self.send_json({"suggestion_id": suggestion_id, "status": "pending"}, 201)
            if len(parts) == 3 and parts[:2] == ["api", "admin"] and parts[2] == "suggestions":
                if not authorized_admin(self):
                    return self.send_json({"error": "Invalid admin token"}, 401)
                return self.send_json({"error": "Use the review queue endpoint."}, 404)
            if len(parts) == 4 and parts[:3] == ["api", "admin", "suggestions"]:
                if not authorized_admin(self):
                    return self.send_json({"error": "Invalid admin token"}, 401)
                suggestion_id = parts[3]
                status = str(payload.get("status", "")).strip()
                if status not in {"pending", "accepted", "rejected"}:
                    return self.send_json({"error": "Status must be pending, accepted, or rejected."}, 400)
                reviewed_by = str(payload.get("reviewed_by", "")).strip()[:100]
                if status != "pending" and not reviewed_by:
                    return self.send_json({"error": "Reviewer name is required for a review decision."}, 400)
                conn = connect_store()
                cur = conn.execute("UPDATE review_suggestion SET status=?, admin_note=?, reviewed_by=?, reviewed_at=? WHERE suggestion_id=?", (
                    status, str(payload.get("admin_note", "")).strip()[:3000], reviewed_by if status != "pending" else "", stamp() if status != "pending" else None, suggestion_id,
                ))
                conn.commit()
                conn.close()
                if not cur.rowcount:
                    return self.send_json({"error": "Suggestion not found."}, 404)
                return self.send_json({"suggestion_id": suggestion_id, "status": status})
            if len(parts) == 4 and parts[:2] == ["api", "fact-sheets"] and parts[3] == "regenerate":
                instructions = str(payload.get("instructions", "")).strip()
                if len(instructions) > MAX_INSTRUCTIONS:
                    return self.send_json({"error": f"Instructions must be {MAX_INSTRUCTIONS} characters or fewer."}, 400)
                if not allow_generation_request(self.client_ip()):
                    return self.send_json({"error": "Generation limit reached for this address. Try again later."}, 429)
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
        except ServiceBusyError as error:
            return self.send_json({"error": str(error)}, 503)
        except Exception as error:
            if os.environ.get("RDC_ENV", "development").lower() == "production":
                print(f"Request failed: {type(error).__name__}: {error}", flush=True)
                return self.send_json({"error": "The server could not complete the request."}, 500)
            return self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)


class AppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True


def main() -> None:
    import argparse
    load_runtime_env()
    parser = argparse.ArgumentParser(description="Serve the rare-disease database with generated fact sheets")
    parser.add_argument("--host", default=os.environ.get("RDC_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RDC_PORT", "8001")))
    args = parser.parse_args()
    production = os.environ.get("RDC_ENV", "development").lower() == "production"
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    admin_secret = os.environ.get("RDC_REVIEW_ADMIN_TOKEN", "").strip()
    if production and len(admin_secret) < 32:
        raise SystemExit("Production requires RDC_REVIEW_ADMIN_TOKEN to be set to at least 32 characters.")
    if args.host not in local_hosts and (not production or len(admin_secret) < 32):
        raise SystemExit("Binding beyond localhost requires RDC_ENV=production and a 32-character RDC_REVIEW_ADMIN_TOKEN.")
    if not DB_PATH.is_file():
        raise SystemExit(f"Disease database does not exist: {DB_PATH}")
    store = connect_store()
    store.execute("UPDATE fact_sheet_version SET state='error', error='Generation was interrupted when the backend restarted.', completed_at=? WHERE state='generating'", (stamp(),))
    store.commit()
    store.close()
    admin_token, token_created = review_admin_token()
    server = AppHTTPServer((args.host, args.port), Handler)
    print(f"Database, fact-sheet viewer, and review queue available at http://{args.host}:{args.port}/", flush=True)
    if token_created:
        print(f"Review admin token (save this): {admin_token}", flush=True)
    elif os.environ.get("RDC_REVIEW_ADMIN_TOKEN"):
        print("Review admin token loaded from RDC_REVIEW_ADMIN_TOKEN.", flush=True)
    else:
        print(f"Review admin token is saved in {REVIEW_TOKEN_PATH}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        GENERATION_POOL.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
