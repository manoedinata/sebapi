"""Client for the SEB Server admin + exam APIs.

Built to drive the local test stack started by ``make serve`` (see
``scripts/serve-local-test.sh``), so the defaults match that stack: the server
listens on ``http://127.0.0.1:18080`` and the mock exam on
``http://127.0.0.1:18180``.

Reuses the exact flow of ``scripts/provision-local-exam.py`` and
``scripts/export-local-client-config.py`` but returns structured data instead of
shelling out.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from urllib import error, parse, request

from .exceptions import SebServerError

# Backwards-compatible alias: the module historically raised ``APIError``.
APIError = SebServerError

DEFAULT_SERVER_BASE_URL = "http://127.0.0.1:18080"
DEFAULT_EXAM_BASE_URL = "http://127.0.0.1:18180"

INSTITUTION_ID = 1
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin"
GUI_CLIENT_ID = "guiClient"
GUI_CLIENT_SECRET = "admin"

CLIENT_CONFIG_NAME = "Local Test Client Config"
EXAM_CONFIG_NAME = "Local Test Exam Config"
EXAM_NAME = "Local Test Exam"
EXAM_EXTERNAL_ID = "local-test-exam"
EXAM_DESCRIPTION = "A local mock exam page for testing the SEB Linux client against seb-server."


class SebServer:
    def __init__(
        self,
        server_base_url: str = DEFAULT_SERVER_BASE_URL,
        *,
        username: str = ADMIN_USERNAME,
        password: str = ADMIN_PASSWORD,
        client_id: str = GUI_CLIENT_ID,
        client_secret: str = GUI_CLIENT_SECRET,
        institution_id: int = INSTITUTION_ID,
        timeout: float = 30.0,
    ) -> None:
        self.server_base_url = server_base_url.rstrip("/")
        self.admin_base = f"{self.server_base_url}/admin-api/v1"
        self.username = username
        self.password = password
        self.client_id = client_id
        self.client_secret = client_secret
        self.institution_id = institution_id
        self.timeout = timeout
        self.token: str | None = None

    # -- low level ---------------------------------------------------------- #

    def _raw_request(
        self,
        url_or_path: str,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        content_type: str | None = "application/x-www-form-urlencoded",
        admin: bool = True,
    ) -> bytes:
        url = (
            url_or_path
            if url_or_path.startswith(("http://", "https://"))
            else f"{self.server_base_url}{url_or_path}"
        )
        req = request.Request(url, data=data, method=method)
        if admin:
            if not self.token:
                raise APIError("Admin API requested before login")
            req.add_header("Authorization", f"Bearer {self.token}")
        if content_type:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise APIError(f"{method} {url} failed with {exc.code}: {body}") from exc
        except error.URLError as exc:
            raise APIError(f"{method} {url} failed: {exc}") from exc

    def _json_request(self, url, method="GET", data=None, headers=None, content_type=None) -> dict:
        body = self._raw_request(url, method=method, data=data, headers=headers, content_type=content_type)
        if not body:
            return {}
        try:
            return json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise APIError(f"Expected JSON from {url} but got: {body[:120]!r}") from exc

    def _form_post(self, path: str, form: dict) -> dict:
        payload = parse.urlencode(form, doseq=True).encode("utf-8")
        return self._json_request(
            f"{self.admin_base}{path}",
            method="POST",
            data=payload,
            content_type="application/x-www-form-urlencoded",
        )

    # -- discovery / auth --------------------------------------------------- #

    def health(self) -> dict:
        """Probe the public discovery endpoint; never raises for a down server."""
        url = f"{self.server_base_url}/exam-api/discovery"
        try:
            req = request.Request(url, headers={"Content-Type": "application/json"})
            with request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                payload = json.loads(body) if body else {}
                return {"reachable": True, "status": resp.status, "discovery": payload}
        except error.HTTPError as exc:
            return {"reachable": True, "status": exc.code, "discovery": None,
                    "error": exc.read().decode("utf-8", "replace")}
        except Exception as exc:  # noqa: BLE001
            return {"reachable": False, "status": None, "discovery": None, "error": str(exc)}

    def wait_until_ready(self, timeout_seconds: int = 180, poll: float = 2.0) -> None:
        deadline = time.time() + timeout_seconds
        last: Exception | None = None
        while time.time() < deadline:
            if self.health().get("reachable"):
                return
            time.sleep(poll)
            last = APIError("discovery not reachable")
        raise APIError(f"SEB Server did not become ready in time: {last}")

    def login(self) -> None:
        auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode("utf-8")).decode("ascii")
        payload = parse.urlencode(
            {"grant_type": "password", "username": self.username, "password": self.password}
        ).encode("utf-8")
        body = self._raw_request(
            "/oauth/token",
            method="POST",
            data=payload,
            headers={"Authorization": f"Basic {auth}"},
            admin=False,
        )
        self.token = json.loads(body.decode("utf-8"))["access_token"]

    def login_with_retry(self, timeout_seconds: int = 120, poll: float = 2.0) -> None:
        deadline = time.time() + timeout_seconds
        last: Exception | None = None
        while time.time() < deadline:
            try:
                self.login()
                return
            except (APIError, KeyError, json.JSONDecodeError) as exc:
                last = exc
                time.sleep(poll)
        raise APIError(f"Admin OAuth login did not become ready in time: {last}")

    # -- provisioning flow -------------------------------------------------- #

    def create_client_config(self, name: str = CLIENT_CONFIG_NAME) -> dict:
        return self._form_post(
            "/client_configuration",
            {
                "institutionId": str(self.institution_id),
                "name": name,
                "sebConfigPurpose": "START_EXAM",
            },
        )

    def activate_client_config(self, client_config_id: int) -> dict:
        return self._form_post(f"/client_configuration/{client_config_id}/active", {})

    def import_exam_config(self, config_name: str, xml_bytes: bytes, filename: str = "local-exam-template.seb") -> dict:
        return self._json_request(
            f"{self.admin_base}/configuration-node/import?institutionId={self.institution_id}",
            method="POST",
            data=xml_bytes,
            headers={
                "name": config_name,
                "description": EXAM_DESCRIPTION,
                "importFile": filename,
            },
            content_type="application/octet-stream",
        )

    def publish_exam_config(self, configuration_node_id: int, name: str = EXAM_CONFIG_NAME) -> dict:
        payload = {
            "id": configuration_node_id,
            "institutionId": self.institution_id,
            "templateId": 0,
            "name": name,
            "description": EXAM_DESCRIPTION,
            "type": "EXAM_CONFIG",
            "owner": self.username,
            "status": "READY_TO_USE",
        }
        return self._json_request(
            f"{self.admin_base}/configuration-node",
            method="PUT",
            data=json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )

    def create_exam(self, exam_start_url: str, *, window_before: int = 300, window_after: int = 4 * 3600) -> dict:
        now = int(time.time())
        start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - window_before))
        end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + window_after))
        return self._form_post(
            "/exam",
            {
                "institutionId": str(self.institution_id),
                "externalId": EXAM_EXTERNAL_ID,
                "quizName": EXAM_NAME,
                "quizStartTime": start,
                "quizEndTime": end,
                "type": "BYOD",
                "status": "TEST_RUN",
                "active": "true",
                "quiz_start_url": exam_start_url,
                "quiz_description": EXAM_DESCRIPTION,
                "supporter": self.username,
            },
        )

    def attach_exam_config(self, exam_id: int, configuration_node_id: int) -> dict:
        return self._form_post(
            "/exam-configuration-map",
            {
                "institutionId": str(self.institution_id),
                "examId": str(exam_id),
                "configurationNodeId": str(configuration_node_id),
            },
        )

    def download_client_config(self, client_config_id: int, exam_id: int) -> bytes:
        path = (
            f"/client_configuration/download/{client_config_id}"
            f"?institutionId={self.institution_id}&examId={exam_id}"
        )
        return self._raw_request(path, content_type="application/octet-stream")

    def wait_for_client_config(
        self, client_config_id: int, exam_id: int, timeout_seconds: int = 60, poll: float = 2.0
    ) -> bytes:
        deadline = time.time() + timeout_seconds
        last: Exception | None = None
        while time.time() < deadline:
            try:
                data = self.download_client_config(client_config_id, exam_id)
                if _is_valid_client_config(data):
                    return data
                last = APIError(f"Downloaded payload is not a valid .seb export: {data[:80]!r}")
            except APIError as exc:
                last = exc
            time.sleep(poll)
        raise APIError(f"Client config download did not become ready in time: {last}")

    # -- high level --------------------------------------------------------- #

    def provision(
        self,
        exam_base_url: str = DEFAULT_EXAM_BASE_URL,
        config_template: str | Path | None = None,
        *,
        wait_ready: bool = True,
        ready_timeout: int = 180,
    ) -> dict:
        """Full provisioning flow. Returns the metadata dict the shell script writes."""
        if wait_ready:
            self.wait_until_ready(timeout_seconds=ready_timeout)
        self.login_with_retry()

        build_exam_config(config_template, exam_base_url)  # validate template early
        client_config = self.create_client_config()
        self.activate_client_config(int(client_config["id"]))
        exam_config = self.import_exam_config(
            EXAM_CONFIG_NAME, build_exam_config(config_template, exam_base_url)
        )
        self.publish_exam_config(int(exam_config["configurationNodeId"]))
        exam = self.create_exam(exam_base_url.rstrip("/") + "/")
        self.attach_exam_config(int(exam["id"]), int(exam_config["configurationNodeId"]))

        return {
            "serverBaseUrl": self.server_base_url,
            "examBaseUrl": exam_base_url,
            "clientConfigId": int(client_config["id"]),
            "examId": int(exam["id"]),
            "configurationNodeId": int(exam_config["configurationNodeId"]),
        }


def build_exam_config(template_path: str | Path | None, exam_base_url: str) -> bytes:
    """Render the local exam template, substituting ``__EXAM_URL__``."""
    if template_path is None:
        raise APIError("config_template is required to build an exam config")
    p = Path(template_path).expanduser()
    if not p.is_file():
        raise APIError(f"Config template not found: {p}")
    template = p.read_text(encoding="utf-8")
    return template.replace("__EXAM_URL__", exam_base_url.rstrip("/") + "/").encode("utf-8")


def _is_valid_client_config(data: bytes) -> bool:
    return data.startswith(b"\x1f\x8b") or data.lstrip().startswith(b"<?xml")
