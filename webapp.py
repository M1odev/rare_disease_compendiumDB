"""Serve the bundled rare-disease viewer and its record-review workflow."""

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
    """Load optional local settings without overriding process environment."""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_runtime_env()
DB_HTML = Path(os.environ.get("RDC_DATABASE_HTML", ROOT / "share_v1" / "RareDiseaseDB.html")).resolve()
STORE_PATH = Path(os.environ.get("RDC_REVIEW_STORE", ROOT / "review_data" / "review.sqlite")).resolve()
REVIEW_TOKEN_PATH = Path(
    os.environ.get("RDC_REVIEW_TOKEN_FILE", ROOT / "review_data" / ".review_admin_token")
).resolve()
MAX_REQUEST_BYTES = 16_384
SUGGESTION_LIMIT = 8
SUGGESTION_WINDOW_SECONDS = 15 * 60
_suggestion_requests: dict[str, list[float]] = {}
_suggestion_requests_lock = threading.Lock()


def connect_store() -> sqlite3.Connection:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STORE_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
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
    columns = {row[1] for row in conn.execute("PRAGMA table_info(review_suggestion)")}
    if "reviewed_by" not in columns:
        conn.execute("ALTER TABLE review_suggestion ADD COLUMN reviewed_by TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_review_queue ON review_suggestion(status, created_at)")
    conn.commit()
    return conn


def review_admin_token() -> tuple[str, bool]:
    """Return the configured token and whether it was just created locally."""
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
            for ip, values in list(_suggestion_requests.items()):
                if not values or values[-1] <= cutoff:
                    _suggestion_requests.pop(ip, None)
        return True


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
        path = unquote(urlparse(self.path).path)
        if path in {"/", "/database"}:
            if not DB_HTML.is_file():
                return self.send_json({"error": f"Database viewer not found: {DB_HTML}"}, 404)
            html = DB_HTML.read_text(encoding="utf-8")
            admin_link = (
                '<a href="/review-admin" style="position:fixed;right:18px;bottom:18px;z-index:9999;'
                'padding:10px 14px;border-radius:999px;background:#176087;color:white;'
                'font:600 14px system-ui,sans-serif;text-decoration:none;box-shadow:0 2px 10px #0003">'
                'Admin review</a>'
            )
            html = html.replace("</body>", admin_link + DATABASE_PRESENTATION_SCRIPT + "</body>")
            return self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/review-admin":
            return self.send_bytes(REVIEW_ADMIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/healthz":
            try:
                store = connect_store()
                store.execute("SELECT 1").fetchone()
                store.close()
                return self.send_json({"status": "ok"})
            except (sqlite3.Error, OSError):
                return self.send_json({"status": "unavailable"}, 503)
        try:
            if path == "/api/admin/suggestions":
                if not authorized_admin(self):
                    return self.send_json({"error": "Invalid admin token"}, 401)
                conn = connect_store()
                rows = conn.execute(
                    "SELECT * FROM review_suggestion ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC"
                ).fetchall()
                conn.close()
                return self.send_json({"suggestions": [dict(row) for row in rows]})
            return self.send_json({"error": "Not found"}, 404)
        except Exception as error:
            if os.environ.get("RDC_ENV", "development").lower() == "production":
                print(f"Request failed: {type(error).__name__}: {error}", flush=True)
                return self.send_json({"error": "The server could not complete the request."}, 500)
            return self.send_json({"error": f"{type(error).__name__}: {error}"}, 500)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        parts = [unquote(part) for part in path.split("/") if part]
        try:
            payload = self.body()
            if path == "/api/suggestions":
                if not allow_suggestion_request(self.client_ip()):
                    return self.send_json({"error": "Too many suggestions from this address. Try again later."}, 429)
                if str(payload.get("website", "")).strip():
                    return self.send_json({"error": "Suggestion rejected"}, 400)
                entity_type = str(payload.get("entity_type") or "other").strip().lower()[:30]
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
                conn.execute("""INSERT INTO review_suggestion
                    (suggestion_id,entity_type,entry_id,field,suggested_value,rationale,source_url,submitter_email,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (
                    suggestion_id, entity_type, entry_id, field, suggested_value, rationale,
                    source_url, str(payload.get("submitter_email", "")).strip()[:320], stamp(),
                ))
                conn.commit()
                conn.close()
                return self.send_json({"suggestion_id": suggestion_id, "status": "pending"}, 201)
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
                cur = conn.execute(
                    "UPDATE review_suggestion SET status=?, admin_note=?, reviewed_by=?, reviewed_at=? WHERE suggestion_id=?",
                    (status, str(payload.get("admin_note", "")).strip()[:3000], reviewed_by if status != "pending" else "", stamp() if status != "pending" else None, suggestion_id),
                )
                conn.commit()
                conn.close()
                if not cur.rowcount:
                    return self.send_json({"error": "Suggestion not found."}, 404)
                return self.send_json({"suggestion_id": suggestion_id, "status": status})
            return self.send_json({"error": "Not found"}, 404)
        except ValueError as error:
            return self.send_json({"error": str(error)}, 400)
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

    parser = argparse.ArgumentParser(description="Serve the rare-disease viewer and suggestion review queue")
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
    if not DB_HTML.is_file():
        raise SystemExit(f"Database viewer does not exist: {DB_HTML}")
    store = connect_store()
    store.close()
    admin_token, token_created = review_admin_token()
    server = AppHTTPServer((args.host, args.port), Handler)
    print(f"Rare Disease Compendium viewer and review queue available at http://{args.host}:{args.port}/", flush=True)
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


if __name__ == "__main__":
    main()
