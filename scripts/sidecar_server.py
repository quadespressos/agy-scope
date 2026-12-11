"""Lightweight HTTP sidecar server for AGY Scope aux-pane auto-follow UI."""

from __future__ import annotations

import errno
import hmac
import json
import os
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostics as diag  # noqa: E402
import mcp_server as ms  # noqa: E402

BIND_HOST = "127.0.0.1"
_MAX_BODY_BYTES = 256 * 1024
_REQUEST_TIMEOUT_S = 10
_VALID_CONV_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_ALLOWED_TOOLS = frozenset({
    "app_get_dashboard",
    "app_get_diagnostics",
    "app_prepare_clean_handoff",
    "app_get_ui_prefs",
    "app_set_ui_prefs",
    "get_latency_breakdown",
    "get_model_error_rates",
    "reset_killed_subagents_ledger",
})
# viewer.html relies on inline <script>/<style>; everything else is same-origin only.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "object-src 'none'"
)
_SCRIPT_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    " ": "\\u2028",
    " ": "\\u2029",
}


def _json_for_script(obj: Any) -> str:
    """json.dumps that is safe to embed inside an inline <script> block."""
    raw = json.dumps(obj, ensure_ascii=True)
    return re.sub("[<>&  ]", lambda m: _SCRIPT_ESCAPES[m.group(0)], raw)


def _sanitize_conv_id(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if _VALID_CONV_ID_RE.match(s) else ""


def _sidecar_shim_script(token: str, conv_id: str) -> str:
    cfg = _json_for_script({"token": token, "conversationId": _sanitize_conv_id(conv_id)})
    return (
        "<script>\n"
        f"window.__AGY_SCOPE_SIDECAR__ = {cfg};\n"
        "(function(){\n"
        "  const cfg = window.__AGY_SCOPE_SIDECAR__ || {};\n"
        "  const origFetch = window.fetch.bind(window);\n"
        "  window.__agyScopeSidecarCall = async function(name, args) {\n"
        "    const hdrs = {'Content-Type': 'application/json'};\n"
        "    if (cfg.token) hdrs['x-sidecar-token'] = cfg.token;\n"
        "    const res = await origFetch('/api/tool', {\n"
        "      method: 'POST', headers: hdrs,\n"
        "      body: JSON.stringify({name, arguments: args || {}})\n"
        "    });\n"
        "    if (!res.ok) {\n"
        "      let msg = 'HTTP ' + res.status;\n"
        "      try {\n"
        "        const errBody = await res.json();\n"
        "        if (errBody && errBody.error) msg += ': ' + String(errBody.error);\n"
        "      } catch (_e) {}\n"
        "      throw new Error(msg);\n"
        "    }\n"
        "    return res.json();\n"
        "  };\n"
        "})();\n"
        "</script>\n"
    )


def render_sidecar_html(token: str = "", conv_id: str = "") -> str:
    override = os.environ.get("AGY_SCOPE_APP_HTML")
    html_path = Path(override).expanduser() if override else ms.VIEWER_HTML_PATH
    html = html_path.read_text(encoding="utf-8")
    shim = _sidecar_shim_script(token, conv_id)
    if "</head>" in html:
        return html.replace("</head>", shim + "</head>", 1)
    return shim + html


def _check_token(headers: Any, expected_token: str) -> bool:
    if not expected_token:
        return False
    got = (
        headers.get("x-sidecar-token")
        or headers.get("x-antigravity-sidecar-token")
        or ""
    ).strip()
    if not got:
        auth = str(headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
    return bool(got) and hmac.compare_digest(got.encode("utf-8"), expected_token.encode("utf-8"))


def _allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def make_handler(expected_token: str = "", default_conv_id: str = "") -> type[BaseHTTPRequestHandler]:
    class SidecarHandler(BaseHTTPRequestHandler):
        timeout = _REQUEST_TIMEOUT_S

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_body(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            self._send_body(status, body, "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            host = str(self.headers.get("Host") or "").strip().lower()
            return host in _allowed_hosts(self.server.server_address[1])

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            parsed = urlparse(str(origin).strip().lower())
            return parsed.scheme == "http" and parsed.netloc in _allowed_hosts(self.server.server_address[1])

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                self._send_json(403, {"error": "forbidden host"})
                return
            parsed = urlparse(self.path)
            if parsed.path == "/healthz":
                self._send_json(200, {"ok": True})
                return
            if parsed.path in ("/", "/ui.html"):
                qs = parse_qs(parsed.query)
                conv_id = _sanitize_conv_id((qs.get("conversationId") or [default_conv_id])[0])
                try:
                    html = render_sidecar_html(token=expected_token, conv_id=conv_id)
                except FileNotFoundError:
                    self._send_json(404, {"error": "viewer.html not found"})
                    return
                except (OSError, UnicodeDecodeError) as exc:
                    self._send_json(500, {"error": f"viewer.html unreadable: {type(exc).__name__}"})
                    return
                self._send_body(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                self._send_json(403, {"error": "forbidden host"})
                return
            if not self._origin_ok():
                self._send_json(403, {"error": "forbidden origin"})
                return
            if not _check_token(self.headers, expected_token):
                self._send_json(401, {"error": "unauthorized"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/api/tool":
                self._send_json(404, {"error": "not found"})
                return
            ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"error": "Content-Type must be application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"error": "invalid content-length"})
                return
            if length < 0 or length > _MAX_BODY_BYTES:
                self.close_connection = True
                self._send_json(413, {"error": "payload too large"})
                return
            try:
                raw = self.rfile.read(length) if length > 0 else b"{}"
            except OSError:
                self.close_connection = True
                return
            if len(raw) < length:
                self.close_connection = True
                self._send_json(400, {"error": "truncated body"})
                return
            try:
                req = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid json"})
                return
            if not isinstance(req, dict):
                self._send_json(400, {"error": "expected object"})
                return
            name = str(req.get("name") or "").strip()
            if name not in _ALLOWED_TOOLS:
                self._send_json(403, {"error": f"tool not allowed: {name[:64]}"})
                return
            args = req.get("arguments")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                self._send_json(400, {"error": "arguments must be an object"})
                return
            try:
                res = ms.call_tool(name, args)
                self._send_json(200, res)
            except Exception as exc:
                diag.record_error("sidecar:/api/tool", exc, name)
                self._send_json(500, {"error": str(exc)})

    return SidecarHandler


def create_server(host: str = BIND_HOST, port: int = 0) -> ThreadingHTTPServer:
    if host != BIND_HOST:
        raise ValueError(f"sidecar must bind to {BIND_HOST}")
    token = os.environ.get("ANTIGRAVITY_SIDECAR_UI_TOKEN", "").strip() or secrets.token_urlsafe(32)
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    srv = ThreadingHTTPServer((host, port), make_handler(expected_token=token, default_conv_id=conv_id))
    srv.daemon_threads = True
    return srv


def main() -> int:
    raw_port = os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT", "8765").strip()
    try:
        port = int(raw_port)
        if not (0 <= port <= 65535):
            port = 8765
    except ValueError:
        port = 8765
    try:
        srv = create_server(host=BIND_HOST, port=port)
    except OSError as exc:
        if exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1)):
            sys.stderr.write(
                f"agy-scope sidecar: port {BIND_HOST}:{port} is already in use "
                "(another AGY Scope sidecar or app?). Set ANTIGRAVITY_SIDECAR_WEB_PORT to a free port.\n"
            )
        else:
            sys.stderr.write(f"agy-scope sidecar: cannot bind {BIND_HOST}:{port}: {exc}\n")
        sys.stderr.flush()
        # Back off before exiting so a restart_policy=always supervisor does not hot-loop.
        try:
            backoff = float(os.environ.get("AGY_SCOPE_SIDECAR_BIND_BACKOFF_S", "15"))
        except ValueError:
            backoff = 15.0
        time.sleep(max(0.0, min(backoff, 300.0)))
        return 2
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
