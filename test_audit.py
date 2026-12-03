from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import webapp


class AuditHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        webapp.STORE_PATH = root / "store.sqlite"
        webapp.REVIEW_TOKEN_PATH = root / ".review_admin_token"
        webapp._suggestion_requests.clear()
        self.server = webapp.AppHTTPServer(("127.0.0.1", 0), webapp.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.token, _ = webapp.review_admin_token()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temp_dir.cleanup()

    def request(self, path: str, payload: dict | None = None, token: str | None = None):
        headers = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(self.base_url + path, data=data, headers=headers)
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read()) if "json" in response.headers.get("Content-Type", "") else response.read().decode()
        except HTTPError as error:
            try:
                return error.code, json.loads(error.read())
            finally:
                error.close()

    def create_suggestion(self) -> str:
        status, result = self.request(
            "/api/suggestions",
            {
                "entity_type": "disease",
                "entry_id": "ORPHA:1",
                "field": "prevalence",
                "suggested_value": "Updated value",
                "rationale": "A source supports this correction.",
                "source_url": "https://example.org/source",
                "submitter_email": "person@example.org",
            },
        )
        self.assertEqual(status, 201)
        self.assertRegex(result["suggestion_id"], r"^[a-f0-9]{32}$")
        return result["suggestion_id"]

    def test_dotenv_storage_paths_are_loaded_before_path_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            shutil.copyfile(webapp.__file__, root / "webapp.py")
            store_path = root / "configured-store.sqlite"
            token_path = root / "private" / "review-token"
            (root / ".env").write_text(
                f"RDC_REVIEW_STORE={store_path}\nRDC_REVIEW_TOKEN_FILE={token_path}\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("RDC_REVIEW_STORE", None)
            env.pop("RDC_REVIEW_TOKEN_FILE", None)
            result = subprocess.run(
                [sys.executable, "-c", "import webapp; print(webapp.STORE_PATH); print(webapp.REVIEW_TOKEN_PATH)"],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            paths = [Path(line) for line in result.stdout.splitlines()]
            self.assertEqual(paths, [store_path.resolve(), token_path.resolve()])

    def test_public_submission_requires_fields_and_rejects_honeypot(self) -> None:
        status, _ = self.request("/api/suggestions", {"entry_id": "ORPHA:1"})
        self.assertEqual(status, 400)
        status, _ = self.request(
            "/api/suggestions",
            {
                "entity_type": "disease",
                "entry_id": "ORPHA:1",
                "field": "name",
                "suggested_value": "Name",
                "rationale": "Reason",
                "website": "filled-by-bot",
            },
        )
        self.assertEqual(status, 400)

    def test_review_flow_requires_auth_and_persists_decision(self) -> None:
        suggestion_id = self.create_suggestion()
        status, _ = self.request("/api/admin/suggestions")
        self.assertEqual(status, 401)
        status, queue = self.request("/api/admin/suggestions", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(queue["suggestions"][0]["suggestion_id"], suggestion_id)
        status, _ = self.request(
            f"/api/admin/suggestions/{suggestion_id}",
            {"status": "accepted", "reviewed_by": "", "admin_note": "Checked"},
            token=self.token,
        )
        self.assertEqual(status, 400)
        status, result = self.request(
            f"/api/admin/suggestions/{suggestion_id}",
            {"status": "accepted", "reviewed_by": "Reviewer", "admin_note": "Checked"},
            token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "accepted")
        status, queue = self.request("/api/admin/suggestions", token=self.token)
        self.assertEqual(status, 200)
        record = queue["suggestions"][0]
        self.assertEqual(record["reviewed_by"], "Reviewer")
        self.assertEqual(record["admin_note"], "Checked")
        self.assertIsNotNone(record["reviewed_at"])

    def test_status_cannot_be_changed_to_unknown_value(self) -> None:
        suggestion_id = self.create_suggestion()
        status, _ = self.request(
            f"/api/admin/suggestions/{suggestion_id}",
            {"status": "applied", "reviewed_by": "Reviewer"},
            token=self.token,
        )
        self.assertEqual(status, 400)

    def test_home_page_and_health_check_are_available(self) -> None:
        status, page = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("Suggest a database correction", page)
        status, health = self.request("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")


if __name__ == "__main__":
    unittest.main()
