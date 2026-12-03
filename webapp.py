"""Small review inbox for public suggestions about rare-disease records.

This audit-only server stores suggestions and reviewer decisions. It does not
edit the source database or generate fact sheets.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent


def load_runtime_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


# Load file-based settings before deriving paths from environment variables.
load_runtime_env()
STORE_PATH = Path(os.environ.get("RDC_REVIEW_STORE", ROOT / "fact_sheets" / "store.sqlite")).resolve()
REVIEW_TOKEN_PATH = Path(
    os.environ.get("RDC_REVIEW_TOKEN_FILE", ROOT / "fact_sheets" / ".review_admin_token")
).resolve()
MAX_REQUEST_BYTES = 16_384
SUGGESTION_LIMIT = 8
SUGGESTION_WINDOW_SECONDS = 15 * 60
_suggestion_requests: dict[str, list[float]] = {}
_suggestion_requests_lock = threading.Lock()

SUBMISSION_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Suggest a database correction</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#22313a;font:16px/1.5 system-ui,"Segoe UI",sans-serif}
main{max-width:760px;margin:36px auto;padding:24px;background:white;border:1px solid #d8e0e3;border-radius:12px}
h1{font-size:26px;margin:0 0 8px}p{color:#50616a}label{display:block;margin:14px 0 5px;font-weight:600}
input,select,textarea{width:100%;padding:10px;border:1px solid #bbc9cf;border-radius:6px;font:inherit}
textarea{min-height:105px;resize:vertical}button,.button{display:inline-block;margin-top:16px;padding:10px 15px;border:0;
border-radius:6px;background:#176087;color:white;font:inherit;font-weight:650;text-decoration:none;cursor:pointer}
#message{min-height:24px}.trap{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}
</style></head><body><main>
<h1>Suggest a database correction</h1>
<p>Send a correction or missing detail for review. Submissions are saved for a human reviewer and do not change database records automatically.</p>
<form id="suggestion">
<label for="entity_type">Entry type</label><select name="entity_type" id="entity_type">
<option value="disease">Disease</option><option value="drug">Drug</option><option value="company">Company</option>
<option value="trial">Clinical trial</option><option value="other">Other</option></select>
<label for="entry_id">Entry name or ID</label><input name="entry_id" id="entry_id" maxlength="200" required>
<label for="field">What should change?</label><input name="field" id="field" maxlength="100" required>
<label for="suggested_value">Suggested value</label><textarea name="suggested_value" id="suggested_value" maxlength="5000" required></textarea>
<label for="rationale">Reason or supporting context</label><textarea name="rationale" id="rationale" maxlength="3000" required></textarea>
<label for="source_url">Source URL (optional)</label><input name="source_url" id="source_url" type="url" maxlength="2000" placeholder="https://">
<label for="submitter_email">Email (optional)</label><input name="submitter_email" id="submitter_email" type="email" maxlength="320">
<label class="trap" aria-hidden="true">Leave this field empty<input name="website" tabindex="-1" autocomplete="off"></label>
<button type="submit">Send for review</button><p id="message" role="status" aria-live="polite"></p>
</form><a class="button" href="/review-admin">Admin sign in</a>
</main><script>
const form=document.querySelector("#suggestion"),message=document.querySelector("#message");
form.addEventListener("submit",async event=>{
  event.preventDefault();message.textContent="Sending…";
  const payload=Object.fromEntries(new FormData(form).entries());
  try{
    const response=await fetch("/api/suggestions",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    const result=await response.json();if(!response.ok)throw new Error(result.error||"Submission failed");
    message.textContent="Suggestion received. It will be reviewed before any change is made.";form.reset();
  }catch(error){message.textContent=error.message||"Could not send the suggestion."}
});
</script></body></html>"""

REVIEW_ADMIN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Review suggestions</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#22313a;font:15px/1.5 system-ui,"Segoe UI",sans-serif}
header{padding:14px 22px;background:white;border-bottom:1px solid #d8e0e3}main{max-width:1000px;margin:26px auto;padding:0 16px}
section,.request{background:white;border:1px solid #d8e0e3;border-radius:10px;padding:18px;margin:14px 0}
h1{margin:0 0 6px;font-size:24px}h2{margin:0 0 8px;font-size:18px}.muted{color:#667780;font-size:13px}
label{display:block;margin:12px 0 5px;font-weight:600}input,textarea{width:100%;padding:9px;border:1px solid #cbd5da;
border-radius:6px;font:inherit}textarea{min-height:75px}button{border:0;border-radius:6px;padding:8px 12px;
background:#176087;color:white;font:inherit;font-weight:600;cursor:pointer;margin:8px 6px 0 0}
button.secondary{background:#e5f0f6;color:#176087}button.reject{background:#8a3c31}.request p{margin:8px 0}
.error{color:#a22}a{color:#176087;text-decoration:none}
</style></head><body><header><a href="/">← Back to suggestions</a></header><main>
<h1>Review suggestions</h1><p class="muted">Review submitted suggestions. Decisions here do not update database records automatically.</p>
<section id="login"><h2>Admin sign in</h2><p class="muted">Enter the review token shown when the server starts.</p>
<label for="token">Admin token</label><input id="token" type="password" autocomplete="current-password">
<button id="signin">Sign in</button><p id="loginMessage" class="error" role="status"></p></section>
<section id="panel" hidden><label for="reviewerName">Reviewer name</label><input id="reviewerName" maxlength="100">
<button id="signout" class="secondary">Sign out</button><button id="refresh" class="secondary">Refresh queue</button>
<div id="queue"></div></section></main><script>
const $=selector=>document.querySelector(selector);
const esc=value=>String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
let token=localStorage.getItem("rdc-review-token")||"";
async function api(url,options={}){
  const response=await fetch(url,{...options,headers:{"Content-Type":"application/json","Authorization":"Bearer "+token,...options.headers}});
  const result=await response.json();if(!response.ok)throw new Error(result.error||"Request failed");return result;
}
function signedIn(ok){$("#login").hidden=ok;$("#panel").hidden=!ok}
async function loadQueue(){
  try{
    const data=await api("/api/admin/suggestions");
    $("#queue").innerHTML=data.suggestions.map(item=>'<article class="request"><h2>'+esc(item.entity_type)+" · "+esc(item.entry_id)+
      '</h2><span class="muted">'+esc(item.created_at)+" · "+esc(item.status)+(item.reviewed_by?" · reviewed by "+esc(item.reviewed_by):"")+
      '</span><p><b>Requested change:</b> '+esc(item.field)+'</p><p><b>Suggested value:</b><br>'+esc(item.suggested_value)+
      '</p><p><b>Reason:</b><br>'+esc(item.rationale)+'</p>'+(item.source_url?'<p><a href="'+esc(item.source_url)+
      '" target="_blank" rel="noopener">Source</a></p>':"")+(item.submitter_email?'<p><b>Submitter:</b> '+esc(item.submitter_email)+'</p>':"")+
      '<label>Reviewer note<textarea id="note-'+esc(item.suggestion_id)+'">'+esc(item.admin_note)+'</textarea></label>'+
      '<button data-action="accepted" data-id="'+esc(item.suggestion_id)+'">Mark reviewed</button>'+
      '<button class="reject" data-action="rejected" data-id="'+esc(item.suggestion_id)+'">Reject</button>'+
      '<button class="secondary" data-action="pending" data-id="'+esc(item.suggestion_id)+'">Return to pending</button></article>').join("")||
      '<p class="muted">No requests in the queue.</p>';
  }catch(error){
    token="";localStorage.removeItem("rdc-review-token");signedIn(false);$("#loginMessage").textContent=error.message;
  }
}
$("#signin").onclick=async()=>{
  token=$("#token").value.trim();
  try{await api("/api/admin/suggestions");localStorage.setItem("rdc-review-token",token);$("#loginMessage").textContent="";signedIn(true);await loadQueue()}
  catch(error){token="";$("#loginMessage").textContent=error.message}
};
$("#refresh").onclick=loadQueue;
$("#signout").onclick=()=>{token="";localStorage.removeItem("rdc-review-token");signedIn(false)};
$("#queue").addEventListener("click",async event=>{
  const button=event.target.closest("button[data-action]");if(!button)return;
  const reviewer=$("#reviewerName").value.trim();
  if(button.dataset.action!=="pending"&&!reviewer){alert("Enter your name before recording a decision.");return}
  try{
    await api("/api/admin/suggestions/"+encodeURIComponent(button.dataset.id),{
      method:"POST",body:JSON.stringify({status:button.dataset.action,admin_note:$("#note-"+CSS.escape(button.dataset.id)).value,reviewed_by:reviewer})
    });await loadQueue();
  }catch(error){alert(error.message)}
});
signedIn(false);if(token){signedIn(true);loadQueue()}
</script></body></html>"""


def connect_store() -> sqlite3.Connection:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STORE_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS review_suggestion (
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
    )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_review_queue ON review_suggestion(status, created_at)")
    conn.commit()
    return conn


def review_admin_token() -> tuple[str, bool]:
    configured = os.environ.get("RDC_REVIEW_ADMIN_TOKEN", "").strip()
    if configured:
        return configured, False
    REVIEW_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if REVIEW_TOKEN_PATH.is_file():
        return REVIEW_TOKEN_PATH.read_text(encoding="utf-8").strip(), False
    token = secrets.token_urlsafe(32)
    REVIEW_TOKEN_PATH.write_text(token, encoding="utf-8")
    return token, True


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
            for address, values in list(_suggestion_requests.items()):
                if not values or values[-1] <= cutoff:
                    _suggestion_requests.pop(address, None)
        return True


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Handler(BaseHTTPRequestHandler):
    server_version = "RareDiseaseReview/1.0"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    def send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value: dict, status: int = 200) -> None:
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid request size.") from error
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise ValueError("Request body is too large.")
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("Request body must be valid JSON.") from error
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    def client_ip(self) -> str:
        peer = self.client_address[0]
        trusted = {item.strip() for item in os.environ.get("RDC_TRUSTED_PROXY", "").split(",") if item.strip()}
        forwarded = self.headers.get("X-Forwarded-For", "")
        if peer in trusted and forwarded:
            return forwarded.split(",", 1)[0].strip()
        return peer

    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path == "/":
            return self.send_bytes(SUBMISSION_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/review-admin":
            return self.send_bytes(REVIEW_ADMIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/healthz":
            conn = connect_store()
            conn.execute("SELECT 1").fetchone()
            conn.close()
            return self.send_json({"status": "ok"})
        if path == "/api/admin/suggestions":
            if not authorized_admin(self):
                return self.send_json({"error": "Invalid admin token."}, 401)
            conn = connect_store()
            rows = conn.execute(
                "SELECT * FROM review_suggestion ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
            conn.close()
            return self.send_json({"suggestions": [dict(row) for row in rows]})
        return self.send_json({"error": "Not found."}, 404)

    def do_POST(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            payload = self.body()
            if path == "/api/suggestions":
                if not allow_suggestion_request(self.client_ip()):
                    return self.send_json({"error": "Too many suggestions from this address. Try again later."}, 429)
                if str(payload.get("website", "")).strip():
                    return self.send_json({"error": "Suggestion rejected."}, 400)
                entity_type = str(payload.get("entity_type", "disease")).strip().lower()[:30]
                if entity_type not in {"disease", "drug", "company", "trial", "other"}:
                    return self.send_json({"error": "Choose a supported entry type."}, 400)
                entry_id = str(payload.get("entry_id", "")).strip()[:200]
                field = str(payload.get("field", "")).strip()[:100]
                suggested_value = str(payload.get("suggested_value", "")).strip()[:5000]
                rationale = str(payload.get("rationale", "")).strip()[:3000]
                if not entry_id or not field or not suggested_value or not rationale:
                    return self.send_json({"error": "Entry, field, suggested value, and reason are required."}, 400)
                source_url = str(payload.get("source_url", "")).strip()[:2000]
                parsed_source = urlparse(source_url)
                if source_url and (parsed_source.scheme not in {"http", "https"} or not parsed_source.hostname):
                    return self.send_json({"error": "Source URL must start with http:// or https://."}, 400)
                suggestion_id = uuid.uuid4().hex
                conn = connect_store()
                conn.execute(
                    """INSERT INTO review_suggestion
                    (suggestion_id,entity_type,entry_id,field,suggested_value,rationale,source_url,submitter_email,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        suggestion_id,
                        entity_type,
                        entry_id,
                        field,
                        suggested_value,
                        rationale,
                        source_url,
                        str(payload.get("submitter_email", "")).strip()[:320],
                        stamp(),
                    ),
                )
                conn.commit()
                conn.close()
                return self.send_json({"suggestion_id": suggestion_id, "status": "pending"}, 201)
            parts = [part for part in path.split("/") if part]
            if len(parts) == 4 and parts[:3] == ["api", "admin", "suggestions"]:
                if not authorized_admin(self):
                    return self.send_json({"error": "Invalid admin token."}, 401)
                status = str(payload.get("status", "")).strip()
                if status not in {"pending", "accepted", "rejected"}:
                    return self.send_json({"error": "Status must be pending, accepted, or rejected."}, 400)
                reviewer = str(payload.get("reviewed_by", "")).strip()[:100]
                if status != "pending" and not reviewer:
                    return self.send_json({"error": "Reviewer name is required for a decision."}, 400)
                conn = connect_store()
                cursor = conn.execute(
                    """UPDATE review_suggestion SET status=?, admin_note=?, reviewed_by=?, reviewed_at=?
                    WHERE suggestion_id=?""",
                    (
                        status,
                        str(payload.get("admin_note", "")).strip()[:3000],
                        reviewer if status != "pending" else "",
                        stamp() if status != "pending" else None,
                        parts[3],
                    ),
                )
                conn.commit()
                conn.close()
                if not cursor.rowcount:
                    return self.send_json({"error": "Suggestion not found."}, 404)
                return self.send_json({"suggestion_id": parts[3], "status": status})
            return self.send_json({"error": "Not found."}, 404)
        except ValueError as error:
            return self.send_json({"error": str(error)}, 400)
        except sqlite3.Error as error:
            print(f"Review storage failed: {type(error).__name__}", flush=True)
            return self.send_json({"error": "The review service could not save this request."}, 500)


class AppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True


def main() -> None:
    import argparse

    load_runtime_env()
    parser = argparse.ArgumentParser(description="Collect and review rare-disease database suggestions")
    parser.add_argument("--host", default=os.environ.get("RDC_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RDC_PORT", "8001")))
    args = parser.parse_args()
    production = os.environ.get("RDC_ENV", "development").lower() == "production"
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    admin_secret = os.environ.get("RDC_REVIEW_ADMIN_TOKEN", "").strip()
    if production and len(admin_secret) < 32:
        raise SystemExit("Production requires RDC_REVIEW_ADMIN_TOKEN to be at least 32 characters.")
    if args.host not in local_hosts and (not production or len(admin_secret) < 32):
        raise SystemExit("Binding beyond localhost requires production mode and a 32-character admin token.")
    store = connect_store()
    store.close()
    token, created = review_admin_token()
    server = AppHTTPServer((args.host, args.port), Handler)
    print(f"Suggestion form and review queue available at http://{args.host}:{args.port}/", flush=True)
    if created:
        print(f"Review admin token (save this): {token}", flush=True)
    elif admin_secret:
        print("Review admin token loaded from RDC_REVIEW_ADMIN_TOKEN.", flush=True)
    else:
        print(f"Review admin token is saved in {REVIEW_TOKEN_PATH}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
