"""Isolated WebView2 CookieManager import/export & passive HTTP response listener."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from desktop.win32_helpers import SKIP_CONTENT_TYPE_PREFIXES, is_static_asset_url


def serialize_wv2_cookies(cookie_list: Any) -> list[dict[str, Any]]:
    """Serialize a WebView2 CoreWebView2CookieList into standard JSON-friendly dicts."""
    out: list[dict[str, Any]] = []
    if cookie_list is None:
        return out
    for c in cookie_list:
        try:
            name = str(c.Name or "").strip()
            domain = str(c.Domain or "").strip()
            if not name:
                continue
            same_raw = str(c.SameSite).lower()
            if "strict" in same_raw:
                same_site = "strict"
            elif "lax" in same_raw:
                same_site = "lax"
            else:
                same_site = "no_restriction"
            item: dict[str, Any] = {
                "name": name,
                "value": str(c.Value or ""),
                "domain": domain,
                "path": str(c.Path or "/"),
                "httpOnly": bool(c.IsHttpOnly),
                "secure": bool(c.IsSecure),
                "sameSite": same_site,
            }
            if not bool(c.IsSession):
                try:
                    exp_dt = c.Expires
                    if exp_dt is not None and 1971 <= int(exp_dt.Year) <= 9998:
                        dt = datetime(
                            int(exp_dt.Year),
                            int(exp_dt.Month),
                            int(exp_dt.Day),
                            int(exp_dt.Hour),
                            int(exp_dt.Minute),
                            int(exp_dt.Second),
                            tzinfo=timezone.utc,
                        )
                        item["expirationDate"] = int(dt.timestamp())
                except Exception:
                    pass
            out.append(item)
        except Exception:
            continue
    return out


def inject_wv2_cookies(net: dict[str, Any], core: Any, cookies: list[dict[str, Any]]) -> int:
    """Inject normalized cookies into a live CoreWebView2 CookieManager on the UI thread."""
    cm = core.CookieManager
    if cm is None:
        return 0
    dto = net["DateTimeOffset"]
    count = 0
    for item in cookies:
        try:
            name = str(item.get("name") or "").strip()
            domain = str(item.get("domain") or "").strip()
            if not name or not domain:
                continue
            value = str(item.get("value") or "")
            path = str(item.get("path") or "/")
            cookie = cm.CreateCookie(name, value, domain, path)
            cookie.IsHttpOnly = bool(item.get("http_only", False))
            cookie.IsSecure = bool(item.get("secure", True))
            exp = item.get("expires")
            if isinstance(exp, (int, float)) and exp > 0:
                try:
                    cookie.Expires = dto.FromUnixTimeSeconds(int(exp)).UtcDateTime
                except Exception:
                    pass
            cm.AddOrUpdateCookie(cookie)
            count += 1
        except Exception:
            continue
    return count


def export_container_cookies(
    shell: Any,
    profile_id: str,
    *,
    user_data_dir: str = "",
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Export cookies from a live or offline isolated WebView2 container via CookieManager."""
    done = threading.Event()
    box: dict[str, Any] = {"cookies": [], "source": "empty", "error": ""}

    def _start() -> None:
        try:
            entry = shell._embedded_controls.get(profile_id)
            if entry and entry.get("ready") and entry["wv"].CoreWebView2 is not None:
                was_suspended = bool(entry.get("suspended"))
                if was_suspended:
                    shell._resume_entry_on_ui(entry)
                cm = entry["wv"].CoreWebView2.CookieManager
                if cm is None:
                    box["error"] = "CookieManager 不可用"
                    done.set()
                    return
                task = cm.GetCookiesAsync("")

                def on_live_ok(t: Any) -> None:
                    try:
                        box["cookies"] = serialize_wv2_cookies(t.Result)
                        box["source"] = "live_session"
                    except Exception as exc:  # noqa: BLE001
                        box["error"] = str(exc)
                    finally:
                        if was_suspended and shell._active_profile_id != profile_id:
                            try:
                                shell._suspend_hidden_embedded_on_ui()
                            except Exception:
                                pass
                        done.set()

                def on_live_err(exc: Any) -> None:
                    box["error"] = str(exc)
                    done.set()

                shell._poll_net_task(task, on_live_ok, on_live_err)
                return

            # Offline container: read via temporary offscreen WebView2 (zero navigation, zero flicker)
            udd = Path(user_data_dir) if user_data_dir else None
            if udd is None or not (udd / "EBWebView").exists():
                box["source"] = "empty"
                done.set()
                return

            temp_wv = shell._net["WebView2"]()
            temp_wv.Location = shell._net["Point"](-200, -200)
            temp_wv.Size = shell._net["Size"](1, 1)
            temp_wv.Visible = True
            shell._form.Controls.Add(temp_wv)
            temp_wv.CreateControl()

            def _cleanup_temp() -> None:
                try:
                    shell._form.Controls.Remove(temp_wv)
                except Exception:
                    pass
                try:
                    if not temp_wv.IsDisposed:
                        temp_wv.Dispose()
                except Exception:
                    pass

            def on_fail(exc: Any) -> None:
                box["error"] = str(exc)
                _cleanup_temp()
                done.set()

            opts = shell._net["CoreWebView2EnvironmentOptions"]()
            env_task = shell._net["CoreWebView2Environment"].CreateAsync(None, str(udd), opts)

            def on_env(t_env: Any) -> None:
                if temp_wv.IsDisposed:
                    on_fail("临时容器已释放")
                    return
                init_task = temp_wv.EnsureCoreWebView2Async(t_env.Result)

                def on_init(_t_init: Any) -> None:
                    if temp_wv.IsDisposed or temp_wv.CoreWebView2 is None:
                        on_fail("CoreWebView2 初始化未完成")
                        return
                    cm = temp_wv.CoreWebView2.CookieManager
                    if cm is None:
                        on_fail("CookieManager 不可用")
                        return
                    ck_task = cm.GetCookiesAsync("")

                    def on_ck(t_ck: Any) -> None:
                        try:
                            box["cookies"] = serialize_wv2_cookies(t_ck.Result)
                            box["source"] = "offline_webview2"
                        except Exception as exc:  # noqa: BLE001
                            box["error"] = str(exc)
                        finally:
                            _cleanup_temp()
                            done.set()

                    shell._poll_net_task(ck_task, on_ck, on_fail)

                shell._poll_net_task(init_task, on_init, on_fail)

            shell._poll_net_task(env_task, on_env, on_fail)
        except Exception as exc:  # noqa: BLE001
            box["error"] = str(exc)
            done.set()

    shell._post_to_ui(_start)
    if not done.wait(timeout=max(2.0, float(timeout))):
        return {"cookies": [], "source": "timeout", "error": "读取容器 Cookie 超时，请稍后重试。"}
    return box


def attach_passive_quota_listener(shell: Any, core: Any, entry: dict[str, Any]) -> None:
    """Passively inspect strictly plugin-whitelisted HTTP responses for quota snapshots."""
    StreamReader = shell._net["StreamReader"]
    Encoding = shell._net["Encoding"]

    def on_response_received(_sender: Any, args: Any) -> None:
        try:
            patterns = entry.get("quota_url_patterns") or []
            callback = entry.get("on_passive_response")
            if not patterns or callback is None:
                return

            req_uri = str(args.Request.Uri or "")
            if not req_uri or is_static_asset_url(req_uri):
                return
            if not any(pat in req_uri for pat in patterns):
                return

            status = int(args.Response.StatusCode)
            if status < 200 or status >= 300:
                return

            try:
                headers = args.Response.Headers
                if headers.Contains("Content-Type"):
                    ctype = str(headers.GetHeader("Content-Type") or "").lower()
                    if ctype.startswith(SKIP_CONTENT_TYPE_PREFIXES):
                        return
            except Exception:
                pass

            content_task = args.Response.GetContentAsync()

            def on_stream_ready(completed_task: Any) -> None:
                stream = None
                reader = None
                try:
                    stream = completed_task.Result
                    if stream is None:
                        return
                    reader = StreamReader(stream, Encoding.UTF8)
                    body_text = str(reader.ReadToEnd())
                except Exception:
                    return
                finally:
                    try:
                        if reader is not None:
                            reader.Dispose()
                        elif stream is not None:
                            stream.Dispose()
                    except Exception:
                        pass

                if not body_text:
                    return

                pid = entry["profile_id"]
                aid = entry.get("app_id", "")

                def _dispatch_bg() -> None:
                    try:
                        updated = bool(callback(pid, aid, req_uri, status, body_text))
                        if updated:
                            shell.notify_ui_refresh()
                    except Exception:
                        pass

                threading.Thread(target=_dispatch_bg, daemon=True).start()

            shell._poll_net_task(content_task, on_stream_ready)
        except Exception:
            pass

    core.WebResourceResponseReceived += on_response_received
