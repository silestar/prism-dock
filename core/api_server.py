"""Local-only authenticated HTTP API server for PrismDock.

Architectural contract:
- Binds strictly to `127.0.0.1` on an ephemeral (or requested) local port.
- Protects all `/api/*` routes with a per-launch cryptographic session token
  sent via `X-Prism-Token`, preventing local CSRF / cross-origin tampering.
- Keeps UI (`ui/`) completely decoupled from the desktop shell (`desktop/app.py`),
  so swapping pywebview -> Electron / Tauri later requires zero core/UI rewrites.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import secrets
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from core import __version__
from core.catalog_meta import CATALOG_ICON_ROUTE
from core.cookie_parser import domain_matches_allowed, extract_root_domain, parse_and_filter_cookies
from core.engine_adapter import WebView2EmbeddedAdapter, resolve_network_bucket
from core.pin_lock import PIN_SETTING_KEY
from core.plugin_api import permission_catalog_payload
from core.profile_guard import LaunchBlockedError, ProfileRunningError
from core.runtime import PrismRuntime
from core.secrets_store import SecretsVault
from core.window_manager import WindowManager

BATCH_SKIP_RUNNING_REASON = "运行中，请先停止该身份再修改"


class _PrismThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer whose HTTP/1.1 worker threads never block process exit."""

    daemon_threads = True
    allow_reuse_address = True


class LocalApiServer:
    """Thread-safe local REST API + static UI server for PrismDock."""

    def __init__(
        self,
        runtime: PrismRuntime,
        *,
        ui_dir: Path | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        window_mode_callback: Callable[[str], dict[str, Any]] | None = None,
        embedded_host: Any | None = None,
        exit_callback: Callable[[], None] | None = None,
        activate_token: str | None = None,
        activate_callback: Callable[[], None] | None = None,
    ) -> None:
        self.runtime = runtime
        self.ui_dir = (ui_dir or (runtime.paths.repo_root / "ui")).resolve()
        self.host = host
        self.requested_port = port
        self.token = secrets.token_urlsafe(24)
        self.window_manager = WindowManager()
        self.window_mode_callback = window_mode_callback
        self.embedded_host = embedded_host
        self.exit_callback = exit_callback
        self.activate_token = activate_token or ""
        self.activate_callback = activate_callback
        self._window_mode = "workbench"
        self._popover_mode = "quota"
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        # An open embedded WebView2 session counts as running for the edit guard
        self.runtime.profile_guard.add_running_probe(self._embedded_running)
        self.runtime.plugins.bind_runtime_callbacks(
            get_enriched_profiles=self.build_enriched_profiles,
            open_profile=self._open_profile_from_plugin,
        )

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self.requested_port
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> str:
        if self._httpd is not None:
            return self.base_url

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Keep desktop console spotless
                return

            def _send_bytes(
                self,
                status: int,
                body: bytes,
                content_type: str,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, body, "application/json; charset=utf-8")

            def _send_profile_running(self, exc: ProfileRunningError) -> None:
                payload: dict[str, Any] = {"error": str(exc), "code": exc.code, "profile_id": exc.profile_id}
                running_ids = getattr(exc, "running_ids", None)
                if running_ids:
                    payload["running_ids"] = list(running_ids)
                self._send_json(HTTPStatus.CONFLICT, payload)

            def _send_launch_blocked(self, exc: LaunchBlockedError) -> None:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": str(exc), "code": exc.code, "profile_id": exc.profile_id},
                )

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                max_body = (
                    32 * 1024 * 1024
                    if self.path.split("?", 1)[0]
                    in ("/api/backup/inspect", "/api/backup/restore", "/api/plugins/install", "/api/plugins/inspect")
                    else 2 * 1024 * 1024
                )
                raw = self.rfile.read(min(length, max_body))
                if not raw:
                    return {}
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}

            def _require_token(self) -> bool:
                provided = self.headers.get("X-Prism-Token", "")
                if secrets.compare_digest(provided, server_ref.token):
                    return True
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid_session_token"})
                return False

            def _serve_static(self, req_path: str) -> None:
                rel = req_path.lstrip("/") or "index.html"
                candidate = (server_ref.ui_dir / rel).resolve()
                try:
                    candidate.relative_to(server_ref.ui_dir)
                except ValueError:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden_path"})
                    return
                if not candidate.exists() or not candidate.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return

                if candidate.name in ("index.html", "topbar.html", "popover.html", "drawer.html", "tray_menu.html"):
                    html = candidate.read_text(encoding="utf-8")
                    meta_tag = f'<meta name="prism-token" content="{server_ref.token}">'
                    if "</head>" in html:
                        html = html.replace("</head>", f"  {meta_tag}\n</head>", 1)
                    else:
                        html = meta_tag + html
                    self._send_bytes(
                        HTTPStatus.OK,
                        html.encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                    return

                mime, _ = mimetypes.guess_type(str(candidate))
                ctype = mime or "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                    ctype += "; charset=utf-8"
                self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), ctype)

            def _serve_plugin_ui(self, req_path: str) -> None:
                # /plugin-ui/<plugin_id>/<relative_path...>
                rest = req_path[len("/plugin-ui/"):].lstrip("/")
                parts = rest.split("/", 1)
                plugin_id = parts[0] if parts else ""
                rel = parts[1] if len(parts) > 1 else ""
                asset = server_ref.runtime.plugins.get_plugin_ui_asset(plugin_id, rel)
                if asset is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "plugin_ui_not_found"})
                    return
                if asset.suffix.lower() in (".html", ".htm"):
                    html = asset.read_text(encoding="utf-8")
                    meta_tags = (
                        f'<meta name="prism-token" content="{server_ref.token}">\n'
                        f'  <meta name="prism-plugin-id" content="{plugin_id}">'
                    )
                    if "</head>" in html:
                        html = html.replace("</head>", f"  {meta_tags}\n</head>", 1)
                    else:
                        html = meta_tags + html
                    self._send_bytes(
                        HTTPStatus.OK,
                        html.encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                    return
                mime, _ = mimetypes.guess_type(str(asset))
                ctype = mime or {".webp": "image/webp", ".png": "image/png"}.get(
                    asset.suffix.lower(), "application/octet-stream"
                )
                if asset.suffix.lower() == ".svg":
                    # Plugin SVGs are images: no scripts or external loads even if opened directly
                    self._send_bytes(
                        HTTPStatus.OK,
                        asset.read_bytes(),
                        "image/svg+xml",
                        {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"},
                    )
                    return
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                    ctype += "; charset=utf-8"
                self._send_bytes(HTTPStatus.OK, asset.read_bytes(), ctype)

            def _serve_catalog_icon(self, req_path: str) -> None:
                # /catalog-icon/<token>: store icon fetched + validated by the host (P-11 #1).
                # Only tokens registered from the current catalog resolve; failures are 404 so
                # the UI falls back to the emoji.
                token = req_path[len(CATALOG_ICON_ROUTE):].strip("/")
                found = server_ref.runtime.plugin_installer.icon_cache.get(token)
                if found is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "icon_not_found"})
                    return
                data, ctype = found
                headers = {"X-Content-Type-Options": "nosniff"}
                if ctype == "image/svg+xml":
                    headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
                self._send_bytes(HTTPStatus.OK, data, ctype, headers)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if path.startswith("/plugin-ui/"):
                    self._serve_plugin_ui(path)
                    return
                if path.startswith(CATALOG_ICON_ROUTE):
                    self._serve_catalog_icon(path)
                    return
                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return
                if not self._require_token():
                    return
                query = parse_qs(parsed.query)
                try:
                    self._handle_api_get(path, query)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if path == "/api/internal/activate":
                    provided = self.headers.get("X-Prism-Activate", "")
                    if not server_ref.activate_token or not secrets.compare_digest(
                        provided, server_ref.activate_token
                    ):
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid_activate_token"})
                        return
                    if server_ref.activate_callback is not None:
                        try:
                            server_ref.activate_callback()
                        except Exception:
                            pass
                    self._send_json(HTTPStatus.OK, {"activated": True})
                    return
                if not path.startswith("/api/"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                if not self._require_token():
                    return
                try:
                    body = self._read_json()
                    self._handle_api_post(path, body)
                except ProfileRunningError as exc:
                    self._send_profile_running(exc)
                except LaunchBlockedError as exc:
                    self._send_launch_blocked(exc)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except (ValueError, PermissionError, FileNotFoundError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if not path.startswith("/api/"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                if not self._require_token():
                    return
                try:
                    body = self._read_json()
                    self._handle_api_put(path, body)
                except ProfileRunningError as exc:
                    self._send_profile_running(exc)
                except LaunchBlockedError as exc:
                    self._send_launch_blocked(exc)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

            def do_DELETE(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if not path.startswith("/api/"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                if not self._require_token():
                    return
                query = parse_qs(parsed.query)
                try:
                    self._handle_api_delete(path, query)
                except ProfileRunningError as exc:
                    self._send_profile_running(exc)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except PermissionError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

            # ---------------- API Route Dispatch ----------------

            def _handle_api_get(self, path: str, query: dict[str, list[str]]) -> None:
                if path == "/api/health":
                    self._send_json(HTTPStatus.OK, {"ok": True, "version": __version__})
                elif path == "/api/bootstrap":
                    self._send_json(HTTPStatus.OK, server_ref.build_bootstrap_payload())
                elif path == "/api/settings":
                    self._send_json(HTTPStatus.OK, server_ref.get_public_settings())
                elif path == "/api/updater/status":
                    self._send_json(HTTPStatus.OK, server_ref.runtime.updater.get_status())
                elif path == "/api/backup/list":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "backups": server_ref.runtime.backups.list_local_backups(),
                            "backups_dir": str(server_ref.runtime.backups.backups_dir),
                        },
                    )
                elif path == "/api/pin/status":
                    self._send_json(HTTPStatus.OK, server_ref.runtime.pin_lock.get_status())
                elif path == "/api/profiles":
                    self._send_json(HTTPStatus.OK, {"profiles": server_ref.build_enriched_profiles()})
                elif path.startswith("/api/profiles/") and path.endswith("/run-state"):
                    pid = path[len("/api/profiles/"):-len("/run-state")].strip("/")
                    if not pid or "/" in pid:
                        raise KeyError(f"unknown_route: {path}")
                    guard = server_ref.runtime.profile_guard
                    self._send_json(
                        HTTPStatus.OK,
                        {"profile_id": pid, "running": guard.is_running(pid), "starting": guard.is_starting(pid)},
                    )
                elif path == "/api/plugins/permission-catalog":
                    self._send_json(HTTPStatus.OK, permission_catalog_payload())
                elif path == "/api/relays":
                    rt = server_ref.runtime
                    nodes = (
                        rt.plugins.get_proxy_pool_nodes()
                        if rt.plugins.has_capability("proxy_provider")
                        else rt.relays.list_nodes()
                    )
                    self._send_json(HTTPStatus.OK, rt.relays.summarize_nodes(nodes))
                elif path == "/api/engines":
                    self._send_json(HTTPStatus.OK, {"engines": server_ref.runtime.engines.list_engines()})
                elif path == "/api/engines/install/status":
                    self._send_json(HTTPStatus.OK, server_ref.runtime.engine_installer.get_status())
                elif path == "/api/apps":
                    self._send_json(
                        HTTPStatus.OK,
                        {"apps": server_ref.runtime.plugins.list_app_providers(enabled_only=True)},
                    )
                elif path == "/api/embedded/state":
                    self._send_json(HTTPStatus.OK, server_ref.build_embedded_state())
                elif path == "/api/plugins":
                    scope = query.get("target_app", [None])[0]
                    self._send_json(HTTPStatus.OK, {"plugins": server_ref.runtime.plugins.list_plugins(scope)})
                elif path == "/api/plugins/registries":
                    self._send_json(
                        HTTPStatus.OK,
                        {"registries": server_ref.runtime.plugin_installer.list_registries()},
                    )
                elif path == "/api/plugins/panels":
                    pid = query.get("profile_id", [None])[0]
                    app_filter = str(query.get("app_id", [""])[0] or "").strip().lower()
                    view_scope = str(query.get("view_scope", [""])[0] or "").strip().lower()
                    raw_profile = server_ref.runtime.profiles.get_profile(pid) if pid else None
                    profile = server_ref.enrich_profile(raw_profile) if raw_profile else None
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "panels": server_ref.runtime.plugins.get_panels_for_profile(
                                profile,
                                app_filter=app_filter,
                                view_scope=view_scope,
                            )
                        },
                    )
                elif path == "/api/skills":
                    scope = query.get("scope", [None])[0]
                    q = query.get("q", [None])[0]
                    apps_raw = query.get("apps", [None])[0]
                    for_apps = [x for x in apps_raw.split(",") if x] if apps_raw else None
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "skills": server_ref.runtime.skills.list_skills(
                                scope=scope,
                                for_apps=for_apps,
                                query=q,
                            )
                        },
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown_route: {path}"})

            def _handle_api_post(self, path: str, body: dict[str, Any]) -> None:
                rt = server_ref.runtime

                if path == "/api/profiles":
                    created = rt.profiles.create_profile(
                        name=str(body.get("name", "")),
                        email=str(body.get("email", "")),
                        project=str(body.get("project", "默认空间")),
                        role=str(body.get("role", "general")),
                        app_id=str(body.get("app_id", "")),
                        apps=body.get("apps"),
                        tags=body.get("tags"),
                        relay_id=str(body.get("relay_id", "")),
                        custom_proxy=str(body.get("custom_proxy", "")),
                        home_url=str(body.get("home_url", "")),
                        start_urls=body.get("start_urls"),
                        engine_id=str(body.get("engine_id", "fingerprint-chromium")),
                        lang=str(body.get("lang", "en-US")),
                        accept_lang=body.get("accept_lang"),
                        custom_timezone=str(body.get("custom_timezone", "")),
                        notes=str(body.get("notes", "")),
                    )
                    server_ref._apply_profile_secrets(created["id"], body)
                    cookie_res = None
                    raw_cookies = str(body.get("raw_cookies") or "").strip()
                    if raw_cookies:
                        cookie_res = server_ref.import_cookies_for_profile(created["id"], raw_cookies)
                    self._send_json(
                        HTTPStatus.CREATED,
                        {
                            "profile": server_ref.enrich_profile(rt.profiles.get_profile(created["id"]) or created),
                            "cookie_import": cookie_res,
                        },
                    )
                    return

                if path == "/api/profiles/batch":
                    action = str(body.get("action") or "").strip().lower()
                    raw_ids = body.get("profile_ids")
                    if not isinstance(raw_ids, list) or not raw_ids:
                        raise ValueError("请先勾选至少一个身份档案。")
                    pids = [str(x).strip() for x in raw_ids if str(x).strip()]
                    if action not in ("launch", "close", "assign_relay", "assign_tag", "remove_tag"):
                        raise ValueError(f"不支持的批量操作：{action}")
                    ok_ids: list[str] = []
                    skipped: list[dict[str, str]] = []
                    if action == "launch":
                        for pid in pids:
                            if not rt.profiles.get_profile(pid):
                                continue
                            try:
                                # The engine is chosen inside the "starting" reservation, so a
                                # concurrent edit cannot flip engine_id between choice and launch
                                res = server_ref.start_profile(
                                    pid,
                                    preflight=bool(body.get("preflight", True)),
                                    dock_right=bool(body.get("dock_right", True)),
                                    sidebar_width=int(body.get("sidebar_width", 332)),
                                )
                            except LaunchBlockedError as exc:
                                skipped.append({"id": pid, "reason": str(exc)})
                                continue
                            if res.get("blocked"):
                                skipped.append({"id": pid, "reason": str(res.get("reason") or "被并发/插件规则拦截")})
                            else:
                                ok_ids.append(pid)
                    elif action == "close":
                        for pid in pids:
                            closed = False
                            if rt.sessions.is_running(pid):
                                closed = bool(rt.sessions.close_profile(pid))
                            if server_ref.embedded_host is not None and server_ref.embedded_host.is_running(pid):
                                closed = bool(server_ref.embedded_host.close_profile(pid)) or closed
                            if closed:
                                ok_ids.append(pid)
                    elif action == "assign_relay":
                        relay_id = str(body.get("relay_id") or "").strip()
                        custom_proxy = str(body.get("custom_proxy") or "").strip()
                        for pid in pids:
                            if not rt.profiles.get_profile(pid):
                                continue
                            # User-initiated batch edits are strict: running profiles are skipped
                            try:
                                rt.profiles.update_profile(
                                    pid,
                                    {"relay_id": relay_id, "custom_proxy": custom_proxy},
                                )
                            except ProfileRunningError:
                                skipped.append({"id": pid, "reason": BATCH_SKIP_RUNNING_REASON})
                                continue
                            ok_ids.append(pid)
                    elif action in ("assign_tag", "remove_tag"):
                        tag = str(body.get("tag") or "").strip().lstrip("#")
                        if not tag:
                            raise ValueError("请输入标签名称。")
                        for pid in pids:
                            prof = rt.profiles.get_profile(pid)
                            if not prof:
                                continue
                            cur_tags = [str(t).strip() for t in (prof.get("tags") or []) if str(t).strip()]
                            if action == "assign_tag":
                                next_tags = cur_tags if tag in cur_tags else [*cur_tags, tag]
                            else:
                                next_tags = [t for t in cur_tags if t != tag]
                            try:
                                rt.profiles.update_profile(pid, {"tags": next_tags})
                            except ProfileRunningError:
                                skipped.append({"id": pid, "reason": BATCH_SKIP_RUNNING_REASON})
                                continue
                            ok_ids.append(pid)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "action": action, "updated_count": len(ok_ids), "updated_ids": ok_ids, "skipped": skipped},
                    )
                    return

                if path == "/api/cookies/preview":
                    app_id = str(body.get("app_id", "")).strip().lower()
                    home_url = str(body.get("home_url", "")).strip()
                    raw_cookies = str(body.get("raw_cookies", ""))
                    self._send_json(
                        HTTPStatus.OK,
                        server_ref.preview_cookies_for_app(app_id, raw_cookies, home_url=home_url),
                    )
                    return

                if path == "/api/sessions/close-all":
                    closed = rt.sessions.close_all()
                    if server_ref.embedded_host is not None:
                        closed += int(server_ref.embedded_host.close_all())
                    self._send_json(HTTPStatus.OK, {"closed": closed})
                    return

                if path == "/api/embedded/open":
                    pid = str(body.get("profile_id", ""))
                    res = server_ref.open_embedded_with_preflight(
                        pid,
                        preflight=bool(body.get("preflight", True)),
                        url=body.get("url"),
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/close":
                    pid = str(body.get("profile_id", ""))
                    closed = (
                        bool(server_ref.embedded_host.close_profile(pid))
                        if server_ref.embedded_host is not None
                        else False
                    )
                    self._send_json(HTTPStatus.OK, {"closed": closed, "profile_id": pid})
                    return

                if path == "/api/embedded/navigate":
                    pid = str(body.get("profile_id", ""))
                    url = str(body.get("url", ""))
                    if not url:
                        raise ValueError("url is required")
                    if server_ref.embedded_host is None:
                        raise ValueError("当前未运行在单窗混合壳中，不支持内置导航。")
                    res = server_ref.embedded_host.navigate(pid, url)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/view":
                    show = bool(body.get("show", False))
                    if server_ref.embedded_host is not None:
                        res = server_ref.embedded_host.set_embedded_visible(show)
                    else:
                        res = {"ok": True, "visible": False}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/layout":
                    sb = body.get("sidebar_open") if "sidebar_open" in body else None
                    dr = body.get("drawer_open") if "drawer_open" in body else None
                    dp = body.get("drawer_pinned") if "drawer_pinned" in body else None
                    if sb is not None:
                        rt.db.set_setting("embedded_sidebar_open", bool(sb))
                    if dp is not None:
                        rt.db.set_setting("embedded_drawer_pinned", bool(dp))
                    if server_ref.embedded_host is not None and hasattr(server_ref.embedded_host, "set_split_panes"):
                        res = server_ref.embedded_host.set_split_panes(
                            sidebar_open=bool(sb) if sb is not None else None,
                            drawer_open=bool(dr) if dr is not None else None,
                            drawer_pinned=bool(dp) if dp is not None else None,
                        )
                    else:
                        res = {
                            "ok": True,
                            "sidebar_open": bool(rt.db.get_setting("embedded_sidebar_open", True)),
                            "drawer_open": bool(dr) if dr is not None else bool(rt.db.get_setting("embedded_drawer_pinned", False)),
                            "drawer_pinned": bool(rt.db.get_setting("embedded_drawer_pinned", False)),
                        }
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/plugins/open-workbench":
                    plugin_id = str(body.get("plugin_id") or "").strip()
                    params = body.get("params") if isinstance(body.get("params"), dict) else {}
                    if not plugin_id:
                        raise ValueError("plugin_id is required")
                    if server_ref.embedded_host is not None and hasattr(
                        server_ref.embedded_host, "open_plugin_workbench_in_ui"
                    ):
                        res = server_ref.embedded_host.open_plugin_workbench_in_ui(plugin_id, params)
                    else:
                        res = {"ok": True, "plugin_id": plugin_id}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/plugins/inspect":
                    expected_sha = str(body.get("sha256") or "").strip()
                    expected_sig = str(body.get("signature_ed25519") or "").strip()
                    zip_b64 = str(body.get("zip_base64") or "").strip()
                    if not zip_b64:
                        raise ValueError("请选择 .zip 插件包进行安全预检。")
                    if "," in zip_b64 and zip_b64.startswith("data:"):
                        zip_b64 = zip_b64.split(",", 1)[1]
                    try:
                        raw_bytes = base64.b64decode(zip_b64, validate=True)
                    except Exception as exc:
                        raise ValueError(f"无效的插件包 Base64 数据：{exc}") from exc
                    res = rt.plugin_installer.inspect_zip_bytes(
                        raw_bytes,
                        expected_sha256=expected_sha,
                        expected_signature=expected_sig,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/plugins/install":
                    expected_sha = str(body.get("sha256") or "").strip()
                    expected_sig = str(body.get("signature_ed25519") or "").strip()
                    zip_b64 = str(body.get("zip_base64") or "").strip()
                    local_path = str(body.get("local_path") or "").strip()
                    url = str(body.get("url") or "").strip()
                    proxy_id = body.get("proxy_id")
                    if zip_b64:
                        if "," in zip_b64 and zip_b64.startswith("data:"):
                            zip_b64 = zip_b64.split(",", 1)[1]
                        try:
                            raw_bytes = base64.b64decode(zip_b64, validate=True)
                        except Exception as exc:
                            raise ValueError(f"无效的插件包 Base64 数据：{exc}") from exc
                        res = rt.plugin_installer.install_from_zip_bytes(
                            raw_bytes,
                            expected_sha256=expected_sha,
                            expected_signature=expected_sig,
                            source_label=str(body.get("filename") or "upload.zip"),
                        )
                    elif local_path:
                        res = rt.plugin_installer.install_from_local_zip(
                            Path(local_path),
                            expected_sha256=expected_sha,
                            expected_signature=expected_sig,
                        )
                    elif url:
                        auth_hdr = str(body.get("auth_header") or "").strip()
                        reg_id = str(body.get("registry_id") or "").strip()
                        if not auth_hdr and reg_id:
                            for r_item in rt.plugin_installer.list_registries():
                                if r_item["id"] == reg_id and r_item.get("auth_header"):
                                    auth_hdr = r_item["auth_header"]
                                    break
                        res = rt.plugin_installer.install_from_url(
                            url,
                            expected_sha256=expected_sha,
                            expected_signature=expected_sig,
                            auth_header=auth_hdr,
                            proxy_id=str(proxy_id).strip() if proxy_id else None,
                        )
                    else:
                        raise ValueError("请上传 .zip 插件包或填写插件下载地址。")
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/plugins/check-updates":
                    proxy_id = body.get("proxy_id")
                    timeout = float(body.get("timeout", 12.0))
                    res = rt.plugin_installer.check_catalog_and_updates(
                        proxy_id=str(proxy_id).strip() if proxy_id else None,
                        timeout=timeout,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/action":
                    action = str(body.get("action", "")).strip().lower()
                    if action not in ("back", "forward", "reload", "hard_reload", "home"):
                        raise ValueError("action must be back, forward, reload, hard_reload, or home")
                    if server_ref.embedded_host is None:
                        raise ValueError("当前未运行在单窗混合壳中，不支持内置操作。")
                    pid = body.get("profile_id")
                    res = server_ref.embedded_host.nav_action(action, profile_id=pid)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/open-external":
                    url = str(body.get("url") or "").strip()
                    if not (url.startswith("https://") or url.startswith("http://")):
                        raise ValueError("仅支持在系统浏览器中打开 http:// 或 https:// 网址。")
                    webbrowser.open(url)
                    self._send_json(HTTPStatus.OK, {"ok": True, "url": url})
                    return

                if path == "/api/embedded/theme":
                    effective = str(body.get("theme", "dark"))
                    if server_ref.embedded_host is not None:
                        server_ref.embedded_host.apply_theme(effective)
                    self._send_json(HTTPStatus.OK, {"ok": True, "theme": effective})
                    return

                if path == "/api/embedded/release-background":
                    if server_ref.embedded_host is not None and hasattr(server_ref.embedded_host, "release_background"):
                        res = server_ref.embedded_host.release_background()
                    else:
                        res = {"released_count": 0, "released_ids": []}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/popover/fit":
                    host = server_ref.embedded_host
                    if host is not None and hasattr(host, "resize_popover"):
                        res = host.resize_popover(int(body.get("height", 0) or 0))
                    else:
                        res = {"ok": False, "visible": False}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/popover":
                    show = bool(body.get("show", False))
                    mode = str(body.get("mode") or "quota").strip().lower()
                    if mode not in ("quota", "switcher"):
                        mode = "quota"
                    if show:
                        server_ref._popover_mode = mode
                    if server_ref.embedded_host is not None and hasattr(server_ref.embedded_host, "set_popover"):
                        res = server_ref.embedded_host.set_popover(
                            show=show,
                            x=int(body.get("x", 160)),
                            width=int(body.get("width", 120)),
                            meter_count=int(body.get("meter_count", 1)),
                            mode=mode,
                            height=int(body.get("height", 0) or 0),
                        )
                    else:
                        res = {"ok": True, "visible": show, "mode": mode}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/embedded/tray-action":
                    action = str(body.get("action") or "").strip().lower()
                    if server_ref.embedded_host is not None and hasattr(server_ref.embedded_host, "handle_tray_action"):
                        res = server_ref.embedded_host.handle_tray_action(action)
                    else:
                        res = {"ok": True, "action": action}
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/storage/prune-all":
                    res = server_ref.prune_all_idle_caches()
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/backup/export":
                    password = str(body.get("password") or "")
                    include_cookies = bool(body.get("include_cookies", True))
                    include_plugins = bool(body.get("include_plugins", True))
                    include_skills = bool(body.get("include_skills", True))
                    res = rt.backups.export_backup(
                        password,
                        include_cookies=include_cookies,
                        include_plugins=include_plugins,
                        include_skills=include_skills,
                        export_cookies_fn=(
                            (lambda pid: server_ref.export_cookies_for_profile(pid, scope="app"))
                            if include_cookies
                            else None
                        ),
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/backup/inspect":
                    raw_b64 = str(body.get("data_base64") or "").strip()
                    if "," in raw_b64 and raw_b64.startswith("data:"):
                        raw_b64 = raw_b64.split(",", 1)[1]
                    if not raw_b64:
                        raise ValueError("请选择 .pdbackup 备份文件。")
                    raw_bytes = base64.b64decode(raw_b64)
                    res = rt.backups.inspect_backup(raw_bytes, str(body.get("password") or ""))
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/backup/restore":
                    raw_b64 = str(body.get("data_base64") or "").strip()
                    if "," in raw_b64 and raw_b64.startswith("data:"):
                        raw_b64 = raw_b64.split(",", 1)[1]
                    if not raw_b64:
                        raise ValueError("请选择 .pdbackup 备份文件。")
                    raw_bytes = base64.b64decode(raw_b64)
                    mode = str(body.get("mode") or "merge").strip().lower()
                    if mode == "replace":
                        rt.sessions.close_all()
                        if server_ref.embedded_host is not None:
                            for rp in list(rt.profiles.list_profiles()):
                                try:
                                    server_ref.embedded_host.close_profile(rp["id"])
                                except Exception:
                                    pass
                    res = rt.backups.restore_backup(
                        raw_bytes,
                        str(body.get("password") or ""),
                        mode=mode,
                        import_cookies_fn=server_ref.import_cookies_for_profile,
                    )
                    server_ref._sync_shell_settings()
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/backup/open-folder":
                    bdir = rt.backups.backups_dir
                    bdir.mkdir(parents=True, exist_ok=True)
                    try:
                        if sys.platform == "win32":
                            os.startfile(str(bdir))  # type: ignore[attr-defined]
                    except Exception:
                        pass
                    self._send_json(HTTPStatus.OK, {"ok": True, "path": str(bdir)})
                    return

                if path == "/api/engines/install":
                    res = rt.engine_installer.start_install(
                        version=body.get("version"),
                        proxy_id=body.get("proxy_id"),
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/engines/install/cancel":
                    self._send_json(HTTPStatus.OK, rt.engine_installer.cancel_install())
                    return

                if path == "/api/engines/register-path":
                    res = rt.engine_installer.register_local_executable(str(body.get("path", "")))
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/updater/check":
                    timeout = float(body.get("timeout", 8.0))
                    res = rt.updater.check_for_updates(timeout=timeout)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/updater/download":
                    kind = body.get("kind")
                    res = rt.updater.start_download(
                        preferred_kind=str(kind).strip().lower() if kind else None,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/updater/cancel":
                    self._send_json(HTTPStatus.OK, rt.updater.cancel_download())
                    return

                if path == "/api/updater/apply":
                    res = rt.updater.apply_update(
                        exit_callback=server_ref._graceful_exit_for_update,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/updater/open-release":
                    self._send_json(HTTPStatus.OK, rt.updater.open_release_page())
                    return

                if path == "/api/updater/open-folder":
                    self._send_json(HTTPStatus.OK, rt.updater.open_updates_folder())
                    return

                if path == "/api/pin/set":
                    st = rt.pin_lock.set_pin(
                        str(body.get("new_pin", "")),
                        current_pin=str(body.get("current_pin", "")),
                    )
                    server_ref._sync_shell_settings()
                    self._send_json(HTTPStatus.OK, st)
                    return

                if path == "/api/pin/disable":
                    st = rt.pin_lock.disable_pin(str(body.get("current_pin", "")))
                    server_ref._sync_shell_settings()
                    self._send_json(HTTPStatus.OK, st)
                    return

                if path == "/api/pin/lock":
                    st = server_ref.lock_workspace()
                    self._send_json(HTTPStatus.OK, st)
                    return

                if path == "/api/pin/unlock":
                    res = rt.pin_lock.unlock(str(body.get("pin", "")))
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/relays":
                    saved = rt.relays.save_node(
                        name=str(body.get("name", "")),
                        url=str(body.get("url", "")),
                        relay_id=body.get("id"),
                        provider=str(body.get("provider", "")),
                        is_main=bool(body.get("is_main", False)),
                    )
                    if body.get("probe", False):
                        saved = rt.relays.probe_node(saved["id"], timeout=float(body.get("timeout", 6.0)))
                    nodes = rt.relays.list_nodes()
                    self._send_json(
                        HTTPStatus.CREATED,
                        {"node": saved, **rt.relays.summarize_nodes(nodes)},
                    )
                    return

                if path == "/api/relays/batch":
                    res = rt.relays.add_nodes_from_text(str(body.get("text", "")))
                    if body.get("probe", False) and res["added"]:
                        for item in res["added"]:
                            try:
                                rt.relays.probe_node(item["id"], timeout=float(body.get("timeout", 6.0)))
                            except Exception:
                                pass
                    nodes = rt.relays.list_nodes()
                    self._send_json(
                        HTTPStatus.OK,
                        {**res, **rt.relays.summarize_nodes(nodes)},
                    )
                    return

                if path == "/api/relays/scan-local":
                    rs = body.get("range_start")
                    re_ = body.get("range_end")
                    found = rt.relays.scan_local_ports(
                        range_start=int(rs) if rs else None,
                        range_end=int(re_) if re_ else None,
                    )
                    self._send_json(HTTPStatus.OK, {"discovered": found})
                    return

                if path == "/api/relays/import":
                    nodes = rt.relays.import_from_config()
                    self._send_json(HTTPStatus.OK, rt.relays.summarize_nodes(nodes))
                    return

                if path == "/api/relays/probe":
                    timeout = float(body.get("timeout", 8.0))
                    self._send_json(HTTPStatus.OK, rt.relays.probe_all(timeout=timeout))
                    return

                if path == "/api/relays/test-url":
                    timeout = float(body.get("timeout", 8.0))
                    custom_proxy = str(body.get("custom_proxy") or "").strip()
                    relay_id = str(body.get("relay_id") or "").strip()
                    if custom_proxy:
                        res = rt.relays.probe_proxy_url(custom_proxy, timeout=timeout)
                        self._send_json(HTTPStatus.OK, {"result": res, "node": None})
                        return
                    if relay_id:
                        node = (
                            rt.plugins.probe_proxy_pool_node(relay_id, timeout=timeout)
                            if rt.plugins.has_capability("proxy_provider")
                            else rt.relays.probe_node(relay_id, timeout=timeout)
                        )
                        if not node:
                            raise KeyError(f"Proxy node not found: {relay_id}")
                        res = {
                            "url": node["url"],
                            "healthy": node["healthy"],
                            "latency_ms": node.get("latency_ms"),
                            "exit_ip": node.get("exit_ip"),
                            "country_code": node.get("country_code"),
                            "region": node.get("region"),
                            "timezone": node.get("timezone"),
                            "org": node.get("org"),
                            "last_checked_at": node.get("last_checked_at"),
                            "error": node.get("last_error"),
                        }
                        self._send_json(HTTPStatus.OK, {"result": res, "node": node})
                        return
                    raise ValueError("请先填写独立代理地址或选择代理池节点后再测试连接。")

                if path == "/api/skills":
                    created = rt.skills.save_user_skill(
                        trigger=str(body.get("trigger", "/custom")),
                        name=str(body.get("name", "自定义技能")),
                        target_app=str(body.get("target_app", "global")),
                        description=str(body.get("description", "")),
                        body=str(body.get("body", "")),
                    )
                    self._send_json(HTTPStatus.CREATED, {"skill": created})
                    return

                if path == "/api/window/mode":
                    mode = str(body.get("mode", "workbench"))
                    if mode not in ("workbench", "dock"):
                        raise ValueError("mode must be 'workbench' or 'dock'")
                    server_ref._window_mode = mode
                    cb_res: dict[str, Any] = {"ok": True, "mode": mode}
                    if server_ref.window_mode_callback:
                        cb_res = server_ref.window_mode_callback(mode)
                    self._send_json(HTTPStatus.OK, cb_res)
                    return

                if path == "/api/plugins/registries":
                    items = body.get("registries")
                    if not isinstance(items, list):
                        raise ValueError("registries must be a list")
                    saved = rt.plugin_installer.save_registries(items)
                    self._send_json(HTTPStatus.OK, {"registries": saved})
                    return

                parts = [p for p in path.split("/") if p]
                # /api/profiles/<id>/cookies/<preview|import>
                if len(parts) == 5 and parts[1] == "profiles" and parts[3] == "cookies":
                    pid, sub_action = parts[2], parts[4]
                    prof = rt.profiles.get_profile(pid)
                    if not prof:
                        raise KeyError(f"Profile not found: {pid}")
                    raw_cookies = str(body.get("raw_cookies", ""))
                    override_app = str(body.get("app_id") or prof.get("app_id") or "").strip().lower()
                    override_home = str(body.get("home_url") or prof.get("home_url") or "").strip()
                    if sub_action == "preview":
                        self._send_json(
                            HTTPStatus.OK,
                            server_ref.preview_cookies_for_app(
                                override_app,
                                raw_cookies,
                                home_url=override_home,
                            ),
                        )
                        return
                    if sub_action == "import":
                        res = server_ref.import_cookies_for_profile(
                            pid,
                            raw_cookies,
                            app_id_override=override_app,
                            home_url_override=override_home,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return
                    if sub_action == "export":
                        scope = str(body.get("scope") or "app").strip().lower()
                        res = server_ref.export_cookies_for_profile(pid, scope=scope)
                        self._send_json(HTTPStatus.OK, res)
                        return

                # /api/profiles/<id>/<action>
                if len(parts) == 4 and parts[1] == "profiles":
                    pid, action = parts[2], parts[3]
                    if action == "launch":
                        res = server_ref.launch_profile_with_preflight(
                            pid,
                            preflight=bool(body.get("preflight", True)),
                            dock_right=bool(body.get("dock_right", True)),
                            sidebar_width=int(body.get("sidebar_width", 332)),
                            start_urls=body.get("start_urls"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return
                    if action == "close":
                        ok = rt.sessions.close_profile(pid)
                        if server_ref.embedded_host is not None and server_ref.embedded_host.close_profile(pid):
                            ok = True
                        self._send_json(HTTPStatus.OK, {"closed": ok, "profile_id": pid})
                        return
                    if action == "focus":
                        sess = rt.sessions.get_session(pid)
                        if not sess:
                            raise KeyError(f"Profile is not running: {pid}")
                        other_pids = [
                            s["pid"]
                            for s in rt.sessions.list_running()
                            if s["profile_id"] != pid
                        ]
                        dock_right = bool(body.get("dock_right", server_ref._window_mode == "dock"))
                        if dock_right:
                            res = server_ref.window_manager.focus_and_dock_right(
                                sess.pid,
                                sidebar_width=int(body.get("sidebar_width", 332)),
                                other_pids=other_pids,
                                minimize_others=bool(body.get("minimize_others", True)),
                            )
                        else:
                            res = server_ref.window_manager.focus_only(sess.pid)
                        self._send_json(HTTPStatus.OK, res)
                        return
                    if action == "prune-cache":
                        # Checked (incl. "starting") and pruned under the profile lock
                        try:
                            with rt.profile_guard.editing(pid):
                                res = rt.profiles.prune_profile_cache(pid)
                        except ProfileRunningError as exc:
                            raise ProfileRunningError(
                                pid, "请先关闭该身份的浏览器窗口或内置会话后再执行缓存瘦身。"
                            ) from exc
                        self._send_json(HTTPStatus.OK, res)
                        return
                    if action == "secret":
                        secret_name = str(body.get("name", "openapi_key")).strip()
                        secret_val = str(body.get("value", "")).strip()
                        if not secret_name:
                            raise ValueError("secret name required")
                        if secret_val:
                            rt.profiles.set_secret(pid, secret_name, secret_val)
                            masked = SecretsVault.mask(secret_val)
                            self._send_json(HTTPStatus.OK, {"saved": True, "masked": masked})
                        else:
                            rt.secrets.delete(f"profile:{pid}:{secret_name}")
                            self._send_json(HTTPStatus.OK, {"saved": False, "deleted": True})
                        return

                # /api/relays/<id>/probe
                if len(parts) == 4 and parts[1] == "relays" and parts[3] == "probe":
                    rid = parts[2]
                    res = rt.relays.probe_node(rid, timeout=float(body.get("timeout", 8.0)))
                    self._send_json(HTTPStatus.OK, {"node": res})
                    return

                # /api/plugins/<id>/<action>
                if len(parts) == 4 and parts[1] == "plugins":
                    plugin_id, action = parts[2], parts[3]
                    if action == "toggle":
                        enabled = bool(body.get("enabled", True))
                        self._send_json(HTTPStatus.OK, {"plugin": rt.plugins.set_enabled(plugin_id, enabled)})
                        return
                    if action == "action":
                        act_id = str(body.get("action_id", ""))
                        pid = body.get("profile_id")
                        prof = rt.profiles.get_profile(pid) if pid else None
                        res = rt.plugins.dispatch_action(
                            plugin_id,
                            act_id,
                            body.get("payload") or {},
                            profile=prof,
                        )
                        self._send_json(HTTPStatus.OK, {"result": res})
                        return

                # /api/skills/<id>/toggle
                if len(parts) == 4 and parts[1] == "skills" and parts[3] == "toggle":
                    skill_id = parts[2]
                    enabled = bool(body.get("enabled", True))
                    rt.skills.set_enabled(skill_id, enabled)
                    self._send_json(HTTPStatus.OK, {"skill_id": skill_id, "enabled": enabled})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown_route: {path}"})

            def _handle_api_put(self, path: str, body: dict[str, Any]) -> None:
                rt = server_ref.runtime
                if path == "/api/settings":
                    has_close_action = "close_action" in body
                    for k, v in body.items():
                        key = str(k)
                        if key == PIN_SETTING_KEY:
                            continue
                        if key == "close_action":
                            norm = str(v or "").strip().lower()
                            if norm not in ("tray", "taskbar", "exit"):
                                raise ValueError("close_action must be 'tray', 'taskbar', or 'exit'")
                            rt.db.set_setting("close_action", norm)
                            rt.db.set_setting("minimize_to_tray", norm == "tray")
                            continue
                        if key == "plugin_permission_mode":
                            mode = str(v or "").strip().lower()
                            if mode not in ("warn", "enforce"):
                                raise ValueError("plugin_permission_mode must be 'warn' or 'enforce'")
                            rt.db.set_setting(key, mode)
                            continue
                        if key == "minimize_to_tray" and not has_close_action:
                            flag = bool(v)
                            rt.db.set_setting("minimize_to_tray", flag)
                            rt.db.set_setting("close_action", "tray" if flag else "exit")
                            continue
                        rt.db.set_setting(key, v)
                    server_ref._sync_shell_settings()
                    self._send_json(HTTPStatus.OK, {"settings": server_ref.get_public_settings()})
                    return

                if path == "/api/plugins/registries":
                    items = body.get("registries")
                    if not isinstance(items, list):
                        raise ValueError("registries must be a list")
                    saved = rt.plugin_installer.save_registries(items)
                    self._send_json(HTTPStatus.OK, {"registries": saved})
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[1] == "profiles":
                    pid = parts[2]
                    # Record + secrets + cookies are checked and written under one profile lock:
                    # a launch cannot start between the record update and the cookie write
                    with rt.profile_guard.editing(pid):
                        updated = rt.profiles.update_profile(pid, body)
                        server_ref._apply_profile_secrets(pid, body)
                        cookie_res = None
                        raw_cookies = str(body.get("raw_cookies") or "").strip()
                        if raw_cookies:
                            cookie_res = server_ref.import_cookies_for_profile(pid, raw_cookies)
                    if server_ref.embedded_host is not None and server_ref.embedded_host.is_running(pid):
                        try:
                            server_ref.embedded_host.notify_ui_refresh()
                        except Exception:
                            pass
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "profile": server_ref.enrich_profile(rt.profiles.get_profile(pid) or updated),
                            "cookie_import": cookie_res,
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown_route: {path}"})

            def _handle_api_delete(self, path: str, query: dict[str, list[str]]) -> None:
                rt = server_ref.runtime
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[1] == "profiles":
                    pid = parts[2]
                    # Running (or starting) profiles are refused with 409 instead of being
                    # closed implicitly: the user stops them first (P-11 #3).
                    delete_files = query.get("delete_files", ["false"])[0].lower() == "true"
                    deleted = rt.profiles.delete_profile(pid, delete_files=delete_files)
                    self._send_json(HTTPStatus.OK, {"deleted": deleted})
                    return
                if len(parts) == 3 and parts[1] == "skills":
                    skill_id = parts[2]
                    deleted = rt.skills.delete_user_skill(skill_id)
                    self._send_json(HTTPStatus.OK, {"deleted": deleted})
                    return
                if len(parts) == 3 and parts[1] == "relays":
                    rid = parts[2]
                    deleted = rt.relays.delete_node(rid)
                    nodes = rt.relays.list_nodes()
                    self._send_json(HTTPStatus.OK, {"deleted": deleted, **rt.relays.summarize_nodes(nodes)})
                    return
                if len(parts) == 3 and parts[1] == "plugins":
                    plugin_id = parts[2]
                    res = rt.plugin_installer.uninstall_plugin(plugin_id)
                    self._send_json(HTTPStatus.OK, res)
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown_route: {path}"})

        self._httpd = _PrismThreadingHTTPServer((self.host, self.requested_port), Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="prismdock-local-api",
            daemon=True,
        )
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        # Unregister this server's embedded-session probe (a new server registers its own)
        self.runtime.profile_guard.remove_running_probe(self._embedded_running)
        try:
            self.runtime.plugins.shutdown()
        except Exception:
            pass
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _embedded_running(self, profile_id: str) -> bool:
        # Bound method of this server: registered as a running probe in __init__, removed in stop()
        host = self.embedded_host
        return host is not None and bool(host.is_running(profile_id))

    def _open_profile_from_plugin(self, profile_id: str) -> dict[str, Any]:
        if not self.runtime.profiles.get_profile(profile_id):
            raise KeyError(f"Profile not found: {profile_id}")
        return self.start_profile(profile_id, preflight=True, embedded_fallback=True)

    def start_profile(
        self,
        profile_id: str,
        *,
        preflight: bool = True,
        dock_right: bool = True,
        sidebar_width: int = 332,
        embedded_fallback: bool = False,
    ) -> dict[str, Any]:
        """Launch a profile with the engine its record names, read inside the reservation.

        The "starting" reservation is taken first and the profile (engine_id included) is read
        afterwards, so an edit can no longer flip engine_id between engine choice and launch.
        `embedded_fallback` keeps the plugin behaviour: without the desktop shell an embedded
        profile falls back to the independent-browser launch path.
        """
        with self.runtime.profile_guard.launching(profile_id):
            prof = self.runtime.profiles.get_profile(profile_id)
            if not prof:
                raise KeyError(f"Profile not found: {profile_id}")
            if prof.get("engine_id") == "webview2-embedded":
                if self.embedded_host is not None:
                    return self._open_embedded_with_preflight_impl(profile_id, preflight=preflight)
                if not embedded_fallback:
                    return {"blocked": True, "reason": "非桌面混合壳环境", "profile_id": profile_id}
            return self._launch_profile_with_preflight_impl(
                profile_id,
                preflight=preflight,
                dock_right=dock_right,
                sidebar_width=sidebar_width,
            )

    # ---------------- Business Aggregation Helpers ----------------

    def get_public_settings(self) -> dict[str, Any]:
        raw = self.runtime.db.get_all_settings()
        raw.pop(PIN_SETTING_KEY, None)
        close_action = self.runtime.get_close_action()
        raw["close_action"] = close_action
        raw["minimize_to_tray"] = close_action == "tray"
        if "auto_check_update" not in raw:
            raw["auto_check_update"] = True
        if "update_proxy_id" not in raw:
            raw["update_proxy_id"] = "auto"
        raw["update_custom_proxy"] = str(raw.get("update_custom_proxy") or "")
        if "embedded_sidebar_open" not in raw:
            raw["embedded_sidebar_open"] = True
        if "embedded_drawer_pinned" not in raw:
            raw["embedded_drawer_pinned"] = False
        if raw.get("plugin_permission_mode") not in ("warn", "enforce"):
            raw["plugin_permission_mode"] = "warn"
        if not isinstance(raw.get("pinned_profile_ids"), list):
            raw["pinned_profile_ids"] = []
        return raw

    def _graceful_exit_for_update(self) -> None:
        try:
            self.runtime.sessions.close_all()
        except Exception:
            pass
        if self.exit_callback is not None:
            try:
                self.exit_callback()
            except Exception:
                pass
        # Failsafe: if COM/WebView2 teardown ever hangs in a frozen desktop process,
        # ensure the old process terminates so the external updater can replace files & relaunch.
        if getattr(sys, "frozen", False):
            def _force_terminate() -> None:
                try:
                    self.stop()
                except Exception:
                    pass
                os._exit(0)

            t = threading.Timer(3.5, _force_terminate)
            t.daemon = True
            t.start()

    def _sync_shell_settings(self) -> None:
        if self.embedded_host is not None and hasattr(self.embedded_host, "update_settings"):
            try:
                close_action = self.runtime.get_close_action()
                self.embedded_host.update_settings(
                    bg_suspend_enabled=bool(self.runtime.db.get_setting("bg_suspend_enabled", True)),
                    minimize_to_tray=(close_action == "tray"),
                    close_action=close_action,
                    pin_enabled=self.runtime.pin_lock.is_enabled(),
                    embedded_sidebar_open=bool(self.runtime.db.get_setting("embedded_sidebar_open", True)),
                    embedded_drawer_pinned=bool(self.runtime.db.get_setting("embedded_drawer_pinned", False)),
                )
            except Exception:
                pass

    def lock_workspace(self) -> dict[str, Any]:
        st = self.runtime.pin_lock.lock()
        if self.embedded_host is not None:
            try:
                if hasattr(self.embedded_host, "set_popover"):
                    self.embedded_host.set_popover(show=False)
                self.embedded_host.set_embedded_visible(False)
                self.embedded_host.notify_ui_refresh()
            except Exception:
                pass
        return st

    def prune_all_idle_caches(self) -> dict[str, Any]:
        rt = self.runtime
        pruned_profiles = 0
        skipped_running = 0
        freed_bytes = 0
        for prof in rt.profiles.list_profiles():
            pid = prof["id"]
            try:
                # Same guard as edits: running or starting profiles are skipped, and the
                # check + prune happen under the profile lock (no launch in between)
                with rt.profile_guard.editing(pid):
                    res = rt.profiles.prune_profile_cache(pid)
            except ProfileRunningError:
                skipped_running += 1
                continue
            freed_bytes += int(res.get("freed_bytes", 0))
            pruned_profiles += 1
        return {
            "pruned_profiles": pruned_profiles,
            "skipped_running": skipped_running,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        }

    def _apply_profile_secrets(self, profile_id: str, body: dict[str, Any]) -> None:
        rt = self.runtime
        if body.get("api_key"):
            rt.profiles.set_secret(profile_id, "openapi_key", str(body["api_key"]).strip())
        secrets_map = body.get("secrets")
        if isinstance(secrets_map, dict):
            for k, v in secrets_map.items():
                key_name = str(k).strip()
                if not key_name:
                    continue
                val_str = str(v or "").strip()
                if val_str:
                    rt.profiles.set_secret(profile_id, key_name, val_str)
        clear_list = body.get("clear_secrets")
        if isinstance(clear_list, list):
            for k in clear_list:
                key_name = str(k).strip()
                if key_name:
                    rt.secrets.delete(f"profile:{profile_id}:{key_name}")

    def _get_allowed_cookie_domains(self, app_id: str, home_url: str = "") -> list[str]:
        rec = self.runtime.plugins.get_app_provider(app_id)
        if rec and rec.manifest.cookie_domains:
            return list(rec.manifest.cookie_domains)
        if home_url:
            root = extract_root_domain(home_url)
            if root:
                return [root]
        return []

    def preview_cookies_for_app(
        self,
        app_id: str,
        raw_cookies: str,
        *,
        home_url: str = "",
    ) -> dict[str, Any]:
        allowed = self._get_allowed_cookie_domains(app_id, home_url=home_url)
        parsed = parse_and_filter_cookies(raw_cookies, allowed)
        return {
            "format": parsed["format"],
            "total_parsed": parsed["total_parsed"],
            "matched_count": parsed["matched_count"],
            "skipped_count": parsed["skipped_count"],
            "allowed_domains": parsed["allowed_domains"],
            "sample_names": [c["name"] for c in parsed["matched"][:8]],
        }

    def import_cookies_for_profile(
        self,
        profile_id: str,
        raw_cookies: str,
        *,
        app_id_override: str | None = None,
        home_url_override: str | None = None,
    ) -> dict[str, Any]:
        rt = self.runtime
        prof = rt.profiles.get_profile(profile_id)
        if not prof:
            raise KeyError(f"Profile not found: {profile_id}")
        app_id = (app_id_override if app_id_override is not None else (prof.get("app_id") or "")).strip().lower()
        home_url = (home_url_override if home_url_override is not None else (prof.get("home_url") or "")).strip()
        allowed = self._get_allowed_cookie_domains(app_id, home_url=home_url)
        parsed = parse_and_filter_cookies(raw_cookies, allowed)
        matched = parsed["matched"]

        applied_immediately = False
        if matched:
            if (
                self.embedded_host is not None
                and self.embedded_host.is_running(profile_id)
                and hasattr(self.embedded_host, "apply_cookies")
            ):
                applied_immediately = bool(self.embedded_host.apply_cookies(profile_id, matched))
            if not applied_immediately:
                rt.profiles.save_pending_cookies(profile_id, matched)
            else:
                rt.profiles.pop_pending_cookies(profile_id)

        return {
            "imported": len(matched) > 0,
            "format": parsed["format"],
            "total_parsed": parsed["total_parsed"],
            "matched_count": parsed["matched_count"],
            "skipped_count": parsed["skipped_count"],
            "allowed_domains": parsed["allowed_domains"],
            "applied_immediately": applied_immediately,
        }

    def export_cookies_for_profile(self, profile_id: str, *, scope: str = "app") -> dict[str, Any]:
        rt = self.runtime
        prof = rt.profiles.get_profile(profile_id)
        if not prof:
            raise KeyError(f"Profile not found: {profile_id}")

        app_id = (prof.get("app_id") or "").strip().lower()
        home_url = (prof.get("home_url") or "").strip()
        allowed_domains = self._get_allowed_cookie_domains(app_id, home_url=home_url)

        raw_cookies: list[dict[str, Any]] = []
        source = "empty"
        error_msg = ""

        if self.embedded_host is not None and hasattr(self.embedded_host, "export_cookies"):
            adapter = rt.engines.get("webview2-embedded")
            assert isinstance(adapter, WebView2EmbeddedAdapter)
            udd = adapter.resolve_user_data_dir(prof)
            res = self.embedded_host.export_cookies(profile_id, user_data_dir=str(udd))
            if isinstance(res, dict):
                raw_cookies = list(res.get("cookies") or [])
                source = str(res.get("source") or "empty")
                error_msg = str(res.get("error") or "")

        if not raw_cookies:
            pending = rt.profiles.get_pending_cookies(profile_id)
            if pending:
                raw_cookies = [
                    {
                        "name": c.get("name", ""),
                        "value": c.get("value", ""),
                        "domain": c.get("domain", ""),
                        "path": c.get("path", "/"),
                        "httpOnly": bool(c.get("http_only", False)),
                        "secure": bool(c.get("secure", True)),
                        **({"sameSite": c["same_site"]} if c.get("same_site") else {}),
                        **({"expirationDate": c["expires"]} if c.get("expires") else {}),
                    }
                    for c in pending
                ]
                source = "pending_dpapi"
                error_msg = ""

        total_count = len(raw_cookies)
        if scope == "app" and allowed_domains:
            exported = [c for c in raw_cookies if domain_matches_allowed(str(c.get("domain") or ""), allowed_domains)]
        else:
            exported = raw_cookies

        cookies_json = json.dumps(exported, ensure_ascii=False, indent=2) if exported else ""
        header_str = "; ".join(f"{c['name']}={c['value']}" for c in exported if c.get("name"))
        return {
            "cookies": exported,
            "cookies_json": cookies_json,
            "header_str": header_str,
            "count": len(exported),
            "total_count": total_count,
            "source": source,
            "allowed_domains": allowed_domains,
            "scope": scope if allowed_domains else "all",
            "error": error_msg,
        }

    def _enrich_profile_base(self, profile: dict[str, Any]) -> dict[str, Any]:
        rt = self.runtime
        pid = profile["id"]
        storage = rt.profiles.calculate_storage(pid).to_dict()
        session = rt.sessions.get_session(pid)
        embedded_running = (
            self.embedded_host is not None and bool(self.embedded_host.is_running(pid))
        )
        embedded_active = (
            self.embedded_host is not None
            and self.embedded_host.get_active_profile_id() == pid
        )
        emb_status = self.embedded_host.get_status() if self.embedded_host is not None else {}
        embedded_suspended = pid in (emb_status.get("suspended_ids") or [])
        quotas = {q["app_id"]: q for q in rt.db.get_latest_quotas(pid)}
        app_id = (profile.get("app_id") or "").strip().lower()
        app_rec = rt.plugins.get_app_provider(app_id) if app_id else None
        app_plugin = app_rec.to_dict() if (app_rec and app_rec.enabled) else None
        app_plugin_missing = bool(
            profile.get("engine_id") == "webview2-embedded"
            and app_id
            and (app_rec is None or not app_rec.enabled)
        )
        latest_quota = quotas.get(app_id) if app_id else (next(iter(quotas.values()), None))

        has_proxy_pool = rt.plugins.has_capability("proxy_provider")
        rid = (profile.get("relay_id") or "").strip()
        custom_proxy = (profile.get("custom_proxy") or "").strip()
        relay = rt.plugins.get_proxy_pool_node(rid) if (rid and has_proxy_pool) else None
        relay_plugin_missing = bool(rid and not has_proxy_pool and not custom_proxy)
        secret_val = rt.profiles.get_secret(pid, "openapi_key")

        secrets_meta: dict[str, dict[str, Any]] = {}
        if app_plugin:
            for field in app_plugin.get("custom_fields", []):
                if field.get("type") == "secret" and field.get("key"):
                    fkey = str(field["key"])
                    fval = rt.profiles.get_secret(pid, fkey)
                    secrets_meta[fkey] = {
                        "has_value": bool(fval),
                        "masked": SecretsVault.mask(fval) if fval else "",
                    }

        return {
            **profile,
            "running": (session is not None and session.is_alive()) or embedded_running,
            "embedded_running": embedded_running,
            # A launch is in flight (edit guard reservation); the UI treats it like running
            "starting": rt.profile_guard.is_starting(pid),
            "embedded_active": embedded_active,
            "embedded_suspended": embedded_suspended,
            "session": session.to_dict() if session else None,
            "storage": storage,
            "quotas": quotas,
            "latest_quota": latest_quota,
            "app_plugin": app_plugin,
            "app_plugin_missing": app_plugin_missing,
            "relay": relay,
            "relay_plugin_missing": relay_plugin_missing,
            "has_pending_cookies": rt.profiles.has_pending_cookies(pid),
            "secrets_meta": secrets_meta,
            "has_api_key": bool(secret_val),
            "api_key_masked": SecretsVault.mask(secret_val) if secret_val else "",
        }

    def enrich_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        item = self._enrich_profile_base(profile)
        pres_map = self.runtime.plugins.collect_profile_presentations([item])
        item["presentation"] = pres_map.get(
            item["id"],
            {
                "card_slot": None,
                "card_badges": [],
                "sort_values": {},
                "detail_sections": [],
                "topbar_status": None,
            },
        )
        return item

    def build_enriched_profiles(self) -> list[dict[str, Any]]:
        items = [self._enrich_profile_base(p) for p in self.runtime.profiles.list_profiles()]
        pres_map = self.runtime.plugins.collect_profile_presentations(items)
        empty_pres = {
            "card_slot": None,
            "card_badges": [],
            "sort_values": {},
            "detail_sections": [],
            "topbar_status": None,
        }
        for item in items:
            item["presentation"] = pres_map.get(item["id"], empty_pres)
        return items

    def build_embedded_state(self) -> dict[str, Any]:
        rt = self.runtime
        emb_status = (
            self.embedded_host.get_status()
            if self.embedded_host is not None
            else {"supported": False, "visible": False, "active_profile_id": None, "running_ids": []}
        )
        active_id = emb_status.get("active_profile_id")
        enriched_all = self.build_enriched_profiles()
        active_prof = next((p for p in enriched_all if p["id"] == active_id), None) if active_id else None
        embedded_profiles: list[dict[str, Any]] = []
        for p in enriched_all:
            if p.get("engine_id") != "webview2-embedded":
                continue
            plg = p.get("app_plugin") or {}
            tb_st = (p.get("presentation") or {}).get("topbar_status") or {}
            badges = (p.get("presentation") or {}).get("card_badges") or []
            embedded_profiles.append(
                {
                    "id": p["id"],
                    "name": p.get("name") or p["id"],
                    "email": p.get("email") or "",
                    "app_id": p.get("app_id") or "",
                    "home_url": p.get("home_url") or "",
                    "badge": plg.get("badge") or ((p.get("app_id") or "").upper() or "WEB"),
                    "color": plg.get("color") or "#3b82f6",
                    "running": bool(p.get("embedded_running")),
                    "active": bool(p.get("embedded_active")),
                    "suspended": bool(p.get("embedded_suspended")),
                    "app_plugin_missing": bool(p.get("app_plugin_missing")),
                    "pill_text": str(tb_st.get("pill_text") or ""),
                    "tone": str(tb_st.get("tone") or "muted"),
                    "has_danger_badge": any(b.get("tone") == "danger" for b in badges),
                }
            )
        nav_info: dict[str, Any] = {}
        if self.embedded_host is not None and hasattr(self.embedded_host, "get_active_nav_state"):
            try:
                nav_info = self.embedded_host.get_active_nav_state() or {}
            except Exception:
                nav_info = {}
        return {
            **emb_status,
            "theme": rt.db.get_setting("theme", "system"),
            "popover_mode": self._popover_mode,
            "profile": active_prof,
            "embedded_profiles": embedded_profiles,
            "current_url": nav_info.get("current_url", ""),
            "can_go_back": bool(nav_info.get("can_go_back", False)),
            "can_go_forward": bool(nav_info.get("can_go_forward", False)),
            "relay_label": nav_info.get("relay_label", ""),
            "timezone_id": nav_info.get("timezone_id", ""),
        }

    def build_bootstrap_payload(self) -> dict[str, Any]:
        rt = self.runtime
        has_proxy_pool = rt.plugins.has_capability("proxy_provider")
        has_skill_studio = rt.plugins.has_capability("skill_provider")
        relay_nodes = rt.plugins.get_proxy_pool_nodes() if has_proxy_pool else []
        emb_status = (
            self.embedded_host.get_status()
            if self.embedded_host is not None
            else {
                "supported": False,
                "visible": False,
                "active_profile_id": None,
                "running_ids": [],
                "suspended_ids": [],
            }
        )
        enriched_profiles = self.build_enriched_profiles()
        total_running = len(rt.sessions.list_running()) + len(emb_status.get("running_ids", []))
        total_reclaimable_mb = round(
            sum(
                float((p.get("storage") or {}).get("reclaimable_mb", 0))
                for p in enriched_profiles
                if not p.get("running")
            ),
            2,
        )
        return {
            "version": __version__,
            "window_mode": self._window_mode,
            "embedded": emb_status,
            "capabilities": {
                "proxy_pool": has_proxy_pool,
                "skill_studio": has_skill_studio,
            },
            "settings": self.get_public_settings(),
            "updater": rt.updater.get_status(),
            "pin_lock": rt.pin_lock.get_status(),
            "max_concurrent": rt.sessions.max_concurrent,
            "same_network_max_concurrent": rt.sessions.same_network_max_concurrent,
            "running_count": total_running,
            "total_reclaimable_mb": total_reclaimable_mb,
            "apps": rt.plugins.list_app_providers(enabled_only=True),
            "sort_metrics": rt.plugins.list_sort_metrics(),
            "profiles": enriched_profiles,
            "relays": rt.relays.summarize_nodes(relay_nodes),
            "engines": rt.engines.list_engines(),
            "engine_installer": rt.engine_installer.get_status(),
            "plugins": rt.plugins.list_plugins(),
            "plugin_permission_catalog": permission_catalog_payload(),
            "plugin_registries": rt.plugin_installer.list_registries(),
            "skills": rt.skills.list_skills() if has_skill_studio else [],
            "work_area": self.window_manager.get_work_area().to_dict(),
        }

    def _resolve_and_preflight_proxy(
        self,
        profile: dict[str, Any],
        *,
        preflight: bool,
        already_running: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve effective proxy for a profile and optionally preflight-probe it.

        Returns `(relay_node, blocked_response)`.
        """
        rt = self.runtime
        custom_proxy = (profile.get("custom_proxy") or "").strip()
        relay_id = (profile.get("relay_id") or "").strip()
        has_proxy_pool = rt.plugins.has_capability("proxy_provider")

        if custom_proxy:
            if preflight and not already_running:
                probe = rt.relays.probe_proxy_url(custom_proxy, timeout=6.0)
                if not probe.get("healthy"):
                    return None, {
                        "launched": False,
                        "blocked": True,
                        "reason": f"独立代理 {custom_proxy} 测活失败：{probe.get('error') or '不可达'}",
                        "relay": None,
                    }
                return (
                    {
                        "id": "",
                        "name": "独立代理",
                        "url": custom_proxy,
                        "healthy": True,
                        "exit_ip": probe.get("exit_ip"),
                        "region": probe.get("region"),
                        "timezone": probe.get("timezone"),
                    },
                    None,
                )
            return None, None

        if relay_id:
            if not has_proxy_pool:
                if preflight and not already_running:
                    return None, {
                        "launched": False,
                        "blocked": True,
                        "missing_plugin": "proxy-pool",
                        "reason": "该身份原绑定了代理池节点，但「代理配置与巡检」插件尚未安装或已停用。为防直连泄露本机 IP，请先在插件中心安装该插件，或在账号配置中改填独立代理。",
                        "relay": None,
                    }
                return None, None
            relay_node = rt.plugins.get_proxy_pool_node(relay_id)
            if relay_node and preflight and not already_running:
                probed = rt.plugins.probe_proxy_pool_node(relay_node["id"], timeout=6.0)
                if probed:
                    relay_node = probed
                if not relay_node.get("healthy"):
                    return None, {
                        "launched": False,
                        "blocked": True,
                        "reason": f"绑定代理 {relay_node['name']} 测活失败：{relay_node.get('last_error') or '不可达'}",
                        "relay": relay_node,
                    }
            return relay_node, None

        return None, None

    def open_embedded_with_preflight(
        self,
        profile_id: str,
        *,
        preflight: bool = True,
        url: str | None = None,
    ) -> dict[str, Any]:
        if self.embedded_host is None:
            raise ValueError("内置单窗模式需要在 PrismDock Windows 桌面壳中运行。")
        # "starting" reservation: edits are refused from here until the session is registered
        with self.runtime.profile_guard.launching(profile_id):
            return self._open_embedded_with_preflight_impl(profile_id, preflight=preflight, url=url)

    def _open_embedded_with_preflight_impl(
        self,
        profile_id: str,
        *,
        preflight: bool = True,
        url: str | None = None,
    ) -> dict[str, Any]:
        if self.embedded_host is None:
            raise ValueError("内置单窗模式需要在 PrismDock Windows 桌面壳中运行。")
        rt = self.runtime
        profile = rt.profiles.get_profile(profile_id)
        if not profile:
            raise KeyError(f"Profile not found: {profile_id}")

        adapter = rt.engines.get("webview2-embedded")
        assert isinstance(adapter, WebView2EmbeddedAdapter)

        custom_proxy = (profile.get("custom_proxy") or "").strip()
        relay_node, blocked = self._resolve_and_preflight_proxy(
            profile,
            preflight=preflight,
            already_running=bool(self.embedded_host.is_running(profile_id)),
        )
        if blocked is not None:
            return blocked

        app_id = (profile.get("app_id") or "").strip().lower()
        app_rec = rt.plugins.get_app_provider(app_id) if app_id else None
        if app_id and (app_rec is None or not app_rec.enabled):
            return {
                "launched": False,
                "blocked": True,
                "reason": f"该身份绑定的应用插件（{app_id}）尚未安装或已停用，请先前往「🧩 插件扩展中心」安装并启用后再打开。",
                "relay": relay_node,
            }
        app_plugin = app_rec.to_dict() if app_rec else None
        home_url = adapter.resolve_start_url(profile, app_plugin=app_plugin)
        target_url = url or home_url

        user_data_dir = adapter.resolve_user_data_dir(profile)
        user_data_dir.mkdir(parents=True, exist_ok=True)
        browser_args = adapter.build_browser_arguments(profile, relay_node=relay_node)
        tz = (profile.get("custom_timezone") or (relay_node or {}).get("timezone") or "").strip()

        quota_patterns = rt.plugins.get_response_patterns_for_app(app_id)
        pending_cookies = rt.profiles.get_pending_cookies(profile_id)

        def _on_passive_response(pid: str, aid: str, resp_url: str, status: int, body_text: str) -> bool:
            results = rt.plugins.dispatch_response(pid, [aid], resp_url, status, body_text)
            return bool(results)

        def _on_cookies_applied() -> None:
            rt.profiles.pop_pending_cookies(profile_id)

        relay_label = "直连/系统默认"
        if relay_node:
            ip_or_url = relay_node.get("exit_ip") or relay_node["url"]
            region = f" ({relay_node['region']})" if relay_node.get("region") else ""
            relay_label = f"{relay_node['name']} · {ip_or_url}{region}"
        elif custom_proxy:
            relay_label = f"自定义代理 · {custom_proxy}"

        network_bucket = resolve_network_bucket(profile, relay_node)
        res = self.embedded_host.open_profile(
            profile_id=profile_id,
            profile_name=profile["name"],
            app_id=app_id,
            home_url=home_url,
            user_data_dir=str(user_data_dir),
            browser_args=browser_args,
            url=target_url,
            lang=profile.get("lang") or "en-US",
            timezone_id=tz,
            relay_label=relay_label,
            network_bucket=network_bucket,
            quota_url_patterns=quota_patterns,
            pending_cookies=pending_cookies,
            on_passive_response=_on_passive_response,
            on_cookies_applied=_on_cookies_applied,
            max_concurrent=rt.sessions.max_concurrent,
            same_network_max=rt.sessions.same_network_max_concurrent,
        )
        rt.db.touch_profile_launched(profile_id)
        return {
            "launched": True,
            "blocked": False,
            **res,
            "relay": relay_node,
            "profile": self.enrich_profile(rt.profiles.get_profile(profile_id) or profile),
        }

    def launch_profile_with_preflight(
        self,
        profile_id: str,
        *,
        preflight: bool = True,
        dock_right: bool = True,
        sidebar_width: int = 332,
        start_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        # "starting" reservation: edits are refused from here until the session is registered
        with self.runtime.profile_guard.launching(profile_id):
            return self._launch_profile_with_preflight_impl(
                profile_id,
                preflight=preflight,
                dock_right=dock_right,
                sidebar_width=sidebar_width,
                start_urls=start_urls,
            )

    def _launch_profile_with_preflight_impl(
        self,
        profile_id: str,
        *,
        preflight: bool = True,
        dock_right: bool = True,
        sidebar_width: int = 332,
        start_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        rt = self.runtime
        profile = rt.profiles.get_profile(profile_id)
        if not profile:
            raise KeyError(f"Profile not found: {profile_id}")

        relay_node, blocked = self._resolve_and_preflight_proxy(
            profile,
            preflight=preflight,
            already_running=False,
        )
        if blocked is not None:
            return blocked

        result = rt.sessions.launch_profile(
            profile,
            relay_node=relay_node,
            start_urls=start_urls,
        )

        dock_info: dict[str, Any] | None = None
        if dock_right:
            sess_pid = result["session"]["pid"]
            other_pids = [
                s["pid"]
                for s in rt.sessions.list_running()
                if s["profile_id"] != profile_id
            ]
            dock_info = self.window_manager.focus_and_dock_right(
                sess_pid,
                sidebar_width=sidebar_width,
                other_pids=other_pids,
                minimize_others=True,
                wait_timeout=3.5,
            )

        return {
            "launched": True,
            "blocked": False,
            **result,
            "relay": relay_node,
            "dock": dock_info,
            "profile": self.enrich_profile(rt.profiles.get_profile(profile_id) or profile),
        }
