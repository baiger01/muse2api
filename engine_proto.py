"""Protocol engine: drop-in replacement for the Chromium/CDP MuseEngine.

It talks to muse.ai's noise gateway directly (see proto_client.py), so it needs
no browser at all.  Everything app.py uses on the engine object is kept with the
same signature / return shape.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import os
import threading
import time
import uuid
from urllib.parse import quote

import requests

from engine import (MuseAuthError, MuseEngine, MuseGenerationError, MuseProxyError,
                    MuseServiceBusyError, MuseSessionUnavailable)
from proxy import request_proxy_context
from proto_client import CAPS, GatewaySession
from fingerprint import random_browser_headers

log = logging.getLogger("muse2api.proto")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

_MIME_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
    "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "text/plain": ".txt",
    "application/octet-stream": ".bin",
}


def _cookie_header(cookies: dict) -> str:
    from store import EPHEMERAL_AUTH_COOKIES
    return "; ".join(f"{k}={v}" for k, v in (cookies or {}).items()
                     if v and k not in EPHEMERAL_AUTH_COOKIES)


_EXT_BY_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}


def _items_from_reference_images(refs) -> list[dict]:
    """Convert data URLs (data:<mime>;base64,<b64>) into muse chat items.

    The web client sends them as /chat/stream body["items"]:
      {"type": "image", "mime_type": ..., "data_base64": ..., "filename": ...}
    """
    items = []
    for i, ref in enumerate(refs or []):
        if not isinstance(ref, str) or not ref.startswith("data:"):
            raise MuseGenerationError("协议引擎只接受 data URL 形式的参考图")
        header, _, payload = ref.partition(",")
        meta = header[5:]
        mime = meta.split(";")[0] or "image/png"
        if ";base64" not in meta:
            raise MuseGenerationError("参考图 data URL 必须是 base64 编码")
        ext = _EXT_BY_MIME.get(mime, "bin")
        items.append({"type": "image", "mime_type": mime,
                      "data_base64": payload, "filename": f"image.{ext}"})
    return items


# Next.js server-action id of the Settings -> Usage panel (build-specific hash;
# override with MUSE2API_QUOTA_ACTION_ID if muse.ai ships a new build).
_QUOTA_ACTION_ID = os.environ.get("MUSE2API_QUOTA_ACTION_ID") or "40b8543b16fd341fb0eabb78dda06647b09e0e8472"
_QUOTA_ACTION_BODY = '[{"includeAgreement":true}]'


def _parse_quota_subscription(text: str):
    for line in (text or "").splitlines():
        i = line.find(":")
        if i <= 0:
            continue
        try:
            obj = json.loads(line[i + 1:])
        except Exception:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("subscription"), dict):
            return obj
    return None


def _quota_view_from_subscription(obj: dict) -> dict:
    sub = obj.get("subscription") if isinstance(obj.get("subscription"), dict) else {}
    usage = sub.get("usage") or {}
    tier = sub.get("tier") or {}
    out = {"found": False}
    pct = usage.get("percentUsed")
    if isinstance(pct, (int, float)):
        out["weekly_used_pct"] = int(pct) if float(pct).is_integer() else pct
    plan = tier.get("name") or tier.get("tierId") or tier.get("tierCode")
    if plan:
        out["plan"] = plan
    rs = usage.get("resetsAt")
    if isinstance(rs, (int, float)) and rs > 0:
        try:
            import datetime
            out["weekly_reset"] = datetime.datetime.fromtimestamp(rs).strftime("%m月%d日")
        except Exception:
            pass
    subtitle = sub.get("statusSubtitle")
    if isinstance(subtitle, str) and subtitle:
        out["weekly_reset_text"] = subtitle
    total = sub.get("topupTotal")
    bal = sub.get("topupBalance")
    if isinstance(total, (int, float)) and total > 0 and isinstance(bal, (int, float)):
        out["extra_used_pct"] = int(round((1 - bal / total) * 100))
        label = sub.get("topupRowValueLabel") or ""
        m = re.search(r"[（(]([^）)]+)[）)]", label)
        out["extra_left"] = m.group(1).strip() if m else str(bal)
        out["extra_balance"] = bal
        out["extra_total"] = total
        out["extra_expires"] = "never"
    if usage.get("quotaStatus"):
        out["quota_status"] = usage.get("quotaStatus")
    out["raw"] = json.dumps(sub, ensure_ascii=False)[:2000]
    out["found"] = "weekly_used_pct" in out
    return out


class ProtoEngine(MuseEngine):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.proc = None
        self._sess_lock = threading.Lock()
        self._sessions: dict[str, GatewaySession] = {}

    # ------------------------------------------------------------------ no-op browser surface
    def start(self):
        pass

    def stop(self):
        with self._sess_lock:
            for s in list(self._sessions.values()):
                s.close()
            self._sessions.clear()

    def ensure_page(self, cookies, expires=None, account_id=None):
        pass

    def _session_json(self, hdrs: dict, po: dict, proxy) -> dict:
        try:
            r = requests.get("https://muse.ai/api/session", headers=hdrs,
                             timeout=15, allow_redirects=False, **po)
        except requests.RequestException as exc:
            if proxy:
                raise MuseProxyError(f"账号代理请求失败 ({type(exc).__name__})") from None
            raise MuseGenerationError(f"/api/session 网络请求失败 ({type(exc).__name__})") from None
        if r.status_code == 401:
            raise MuseAuthError("会话认证失败 (/api/session HTTP 401)，请重新登录")
        if r.status_code != 200:
            raise MuseGenerationError(f"/api/session HTTP {r.status_code}")
        try:
            sj = r.json() or {}
        except ValueError:
            raise MuseGenerationError("/api/session 返回非 JSON") from None
        if not isinstance(sj, dict):
            raise MuseGenerationError("/api/session 返回非 JSON 对象")
        return sj

    def _ensure_workspace(self, sj: dict, hdrs: dict, po: dict, proxy) -> dict:
        """Ensure the account has a workspace VM.

        A freshly logged-in account may have a valid session but no workspace yet
        (/api/session -> {"status":"unavailable","vm_resolution_issue":...}).  Call
        lease-vm like the web app; if Meta requires a security checkpoint, surface
        its URL instead of the cryptic "no vm_id".
        """
        if sj.get("vm_id"):
            return sj
        status = sj.get("status")
        lease_status = None
        lease_detail = ""
        checkpoint_url = ""
        lease_err = ""
        try:
            r = requests.post("https://muse.ai/api/hatch/lease-vm",
                              headers={**hdrs, "Content-Type": "application/json"},
                              json={"vmType": "hatch_vm"}, timeout=30,
                              allow_redirects=False, **po)
            lease_status = r.status_code
            try:
                lj = r.json() or {}
            except ValueError:
                lj = {}
            if isinstance(lj, dict):
                checkpoint_url = str(lj.get("checkpoint_url") or "")
                lease_detail = str(lj.get("detail") or lj.get("type") or "")
            elif r.text:
                lease_detail = r.text[:120]
        except requests.RequestException as exc:
            lease_err = type(exc).__name__
            lease_detail = lease_err
        if lease_status in (200, 201, 202):
            sj = self._session_json(hdrs, po, proxy)
            if sj.get("vm_id"):
                return sj
        if checkpoint_url or lease_status == 403:
            msg = "该账号需要先在网页完成 Meta 安全验证 (checkpointRequired)"
            if checkpoint_url:
                msg += f"：{checkpoint_url}"
            err = MuseSessionUnavailable(msg + "；完成后点击「测试」重试")
            err.checkpoint_url = checkpoint_url
            raise err
        raise MuseSessionUnavailable(
            f"muse 会话未分配工作区 (status={status or 'unknown'}, lease-vm "
            f"{lease_status if lease_status is not None else lease_err}: {lease_detail[:100]})")

    def refresh(self, cookies, expires=None, account_id=None):
        """真实校验会话（/api/session），供 /admin/accounts/{id}/test 与导入后自动测试使用。"""
        proxy = self._account_proxy(account_id)
        hdrs = self._session_headers(cookies)
        with request_proxy_context(proxy) as po:
            sj = self._ensure_workspace(self._session_json(hdrs, po, proxy), hdrs, po, proxy)
        if str(sj.get("vm_state") or "").upper() == "DISABLED":
            raise MuseGenerationError("muse 工作区已被禁用 (vm_state=DISABLED)")
        return sj

    def close_current_page(self):
        pass

    def reset_thread(self, for_chat=False):
        pass

    def read_cookies(self):
        # protocol client never rotates browser cookies; _sync_cookies() gets an
        # empty answer and simply skips the merge.
        return {}

    def quota(self, cookies, expires=None, account_id=None):
        # The Settings -> Usage panel reads its data through a Next.js server action:
        # POST https://muse.ai/ with Next-Action header; the response is RSC flight
        # text whose second line is JSON {success, subscription:{usage, topup...}}.
        headers = {
            **random_browser_headers(),
            "Accept": "text/x-component",
            "Content-Type": "text/plain;charset=UTF-8",
            "Origin": "https://muse.ai",
            "Referer": "https://muse.ai/",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Next-Action": _QUOTA_ACTION_ID,
            "Cookie": _cookie_header(cookies),
        }
        proxy = self._account_proxy(account_id)
        try:
            with request_proxy_context(proxy) as po:
                r = requests.post("https://muse.ai/", headers=headers,
                                  data=_QUOTA_ACTION_BODY, timeout=20, **po)
        except requests.RequestException as exc:
            if proxy:
                raise MuseProxyError(f"账号代理请求额度接口失败 ({type(exc).__name__})") from None
            raise MuseGenerationError(f"额度查询请求失败 ({type(exc).__name__})") from None
        if r.status_code == 401:
            raise MuseAuthError("额度查询：会话已失效 (HTTP 401)")
        if r.status_code != 200:
            raise MuseGenerationError(f"额度查询 HTTP {r.status_code}")
        # text/x-component has no charset, requests would decode it as latin-1
        text = r.content.decode("utf-8", "replace")
        obj = _parse_quota_subscription(text)
        if not obj:
            raise MuseGenerationError("额度响应解析失败")
        return _quota_view_from_subscription(obj)

    # ------------------------------------------------------------------ gateway plumbing
    def _account_proxy(self, account_id):
        proxy = getattr(self._ensure_local(), "proxy_snapshot", None)
        if proxy is None and account_id and self.proxy_resolver:
            try:
                proxy = self.proxy_resolver(account_id)
            except Exception:
                proxy = None
        return proxy

    def _session_headers(self, cookies: dict) -> dict:
        return {**random_browser_headers(),
                "Origin": "https://muse.ai", "Referer": "https://muse.ai/",
                "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "Cookie": _cookie_header(cookies)}

    def _open_session(self, cookies: dict, account_id: str | None, timeout: float = 25.0) -> GatewaySession:
        proxy = self._account_proxy(account_id)
        hdrs = self._session_headers(cookies)
        with request_proxy_context(proxy) as po:
            sj = self._ensure_workspace(self._session_json(hdrs, po, proxy), hdrs, po, proxy)
            vm_id = sj.get("vm_id")
            endpoint = sj.get("endpoint_url") or ""
            if str(sj.get("vm_state") or "").upper() == "DISABLED":
                raise MuseGenerationError("muse 工作区已被禁用 (vm_state=DISABLED)")
            # The gateway only accepts a websocket once the workspace VM has been
            # woken; without this the upgrade is rejected with HTTP 502.
            try:
                requests.post("https://muse.ai/api/hatch/vm/wake", headers=hdrs,
                              json={"vm_id": vm_id, "retry_count": 0,
                                    "connect_attempt_id": str(uuid.uuid4())}, timeout=8,
                              allow_redirects=False, **po)
            except Exception:
                pass
            try:
                t = requests.post("https://muse.ai/api/hatch/token",
                                  headers={**hdrs, "Content-Type": "application/json"},
                                  json={"vmAddress": endpoint, "vmName": vm_id, "force_refresh": True},
                                  timeout=15, allow_redirects=False, **po)
            except requests.RequestException as exc:
                if proxy:
                    raise MuseProxyError(f"账号代理请求失败 ({type(exc).__name__})") from None
                raise MuseGenerationError(f"/api/hatch/token 网络请求失败 ({type(exc).__name__})") from None
            if t.status_code != 200:
                raise MuseGenerationError(f"/api/hatch/token HTTP {t.status_code}")
            try:
                tj = t.json()
            except ValueError:
                raise MuseGenerationError("/api/hatch/token 返回非 JSON") from None
            auth = tj.get("token")
            notary = tj.get("notary_token")
            if not auth or not notary:
                raise MuseGenerationError("muse gateway token 缺失 (token/notary_token)")

        url = ("wss://hatch.metaaivm.com/v1/noise?vm_id=" + quote(str(vm_id), safe="")
               + "&auth_token=" + quote(str(auth), safe="")
               + "&notary_token=" + quote(str(notary), safe="")
               + "&app_id=hatch-web&app_version=2&request_id=" + str(uuid.uuid4()))
        try:
            return GatewaySession(url, timeout=timeout)
        except Exception as exc:
            log.warning("gateway 连接失败 (%s)，尝试唤醒 VM 后重试", type(exc).__name__)
            try:
                with request_proxy_context(proxy) as po:
                    requests.post("https://muse.ai/api/hatch/vm/wake", headers=hdrs,
                                  json={"vm_id": vm_id, "retry_count": 0,
                                        "connect_attempt_id": str(uuid.uuid4())}, timeout=8, **po)
            except Exception:
                pass
            try:
                return GatewaySession(url, timeout=timeout)
            except Exception as exc2:
                raise MuseGenerationError(f"gateway 连接失败: {type(exc2).__name__}: {exc2}") from None

    # ------------------------------------------------------------------ chat streaming
    def chat_stream(self, cookies: dict, prompt: str, expires: dict | None = None,
                    timeout: int | None = None, account_id: str | None = None,
                    stop_event=None, reference_images: list[str] | None = None):
        timeout = int(timeout or getattr(self.cfg, "chat_timeout", 300))
        items = _items_from_reference_images(reference_images) if reference_images else None
        sess = self._open_session(cookies, account_id)
        try:
            yield from self._stream_turn(sess, prompt, timeout, stop_event, items)
        finally:
            sess.close()

    def _start_turn(self, sess: GatewaySession, prompt: str, items: list[dict] | None = None):
        """subscribe + register node + chat/stream; returns (sub_sid, chat_sid)."""
        sub_sid = sess.request("POST", "/chat/subscribe", {
            "after_stream_seq": 0, "after_chat_event_seq": 0, "capabilities": CAPS})
        node_id = str(uuid.uuid4())
        sess.request("POST", "/api/nodes/register", {
            "node_id": node_id, "display_name": "Chrome (Windows)", "platform": "windows",
            "commands_v2": {"ping": {"description": "Connection liveness check"}}})
        if items:
            # With attachments the text must be a {"type": "text"} item too;
            # the plain "message" field is ignored when items are present.
            all_items = ([{"type": "text", "text": prompt}] if prompt else []) + list(items)
            body = {"items": all_items, "node_id": node_id, "capabilities": CAPS,
                    "model": "auto/auto", "timezone": "Asia/Shanghai",
                    "metadata": {"thread_is_dictation_used": False}}
        else:
            body = {"message": prompt, "node_id": node_id, "capabilities": CAPS,
                    "timezone": "Asia/Shanghai", "metadata": {"thread_is_dictation_used": False}}
        chat_sid = sess.request("POST", "/chat/stream", body)
        return sub_sid, chat_sid

    @staticmethod
    def _iter_events(sess: GatewaySession, sub_sid: int, deadline: float):
        """Yield decoded NDJSON event dicts from the subscribe stream until deadline."""
        pos = 0
        buf = ""
        while time.monotonic() < deadline:
            sess.poll(timeout=0.5)
            sb = sess.bodies.get(sub_sid)
            if not sb:
                continue
            new = sb.text[pos:]
            pos = len(sb.text)
            if not new:
                continue
            buf += new
            lines = buf.split("\n")
            buf = lines[-1]
            for ln in lines[:-1]:
                if not ln.strip():
                    continue
                try:
                    ev = json.loads(ln)
                except ValueError:
                    continue
                if ev.get("type") == "event":
                    yield ev

    def _stream_turn(self, sess: GatewaySession, prompt: str, timeout: int, stop_event=None,
                     items=None):
        sub_sid, chat_sid = self._start_turn(sess, prompt, items)
        deadline = time.monotonic() + timeout
        session_id = None
        target_mid = None
        for ev in self._iter_events(sess, sub_sid, deadline):
            if stop_event is not None and stop_event.is_set():
                return
            if chat_sid in sess.resets:
                raise MuseGenerationError("chat/stream 被上游重置")
            if session_id is None:
                cb = sess.bodies.get(chat_sid)
                if cb and cb.text:
                    try:
                        j = json.loads(cb.text.strip().split("\n")[0])
                        session_id = j.get("session_id")
                        if j.get("ok") is False:
                            raise MuseGenerationError(f"chat/stream 失败: {j}")
                    except ValueError:
                        pass
            name = ev.get("event")
            p = ev.get("payload") or {}
            if name == "delta.message_start":
                if p.get("message_id"):
                    target_mid = p.get("message_id")
            elif name == "delta.text_append":
                if target_mid is not None and p.get("message_id") != target_mid:
                    continue
                if session_id is not None and p.get("session_id") not in (None, session_id):
                    continue
                target_mid = p.get("message_id")
                txt = p.get("text") or ""
                if txt:
                    yield txt
            elif name == "delta.message_done" and target_mid and p.get("message_id") == target_mid:
                return
        if stop_event is None or not stop_event.is_set():
            raise MuseGenerationError("chat 流超时，未收到完整回复")

    # ------------------------------------------------------------------ media generation
    def generate(self, cookies: dict, prompt: str, expect: str = "image",
                 timeout: int = 240, expires: dict | None = None, account_id: str | None = None,
                 on_progress=None, reference_image: str | None = None,
                 reference_images: list[str] | None = None, stop_event=None) -> dict:
        timeout = int(timeout or 240)
        refs = list(reference_images or [])
        if reference_image and reference_image not in refs:
            refs.insert(0, reference_image)
        items = _items_from_reference_images(refs) if refs else None
        sess = self._open_session(cookies, account_id)
        try:
            return self._generate_impl(sess, prompt, expect, timeout, on_progress, stop_event, items)
        finally:
            sess.close()

    def _download_over_tunnel(self, sess: GatewaySession, url: str, deadline: float) -> tuple[bytes, str]:
        """variants.original -> /media/raw/<path> URLs are fetched via /fs/raw/<path>."""
        path = url.split("://", 1)[-1]
        slash = path.find("/")
        path = path[slash:] if slash >= 0 else "/"
        if path.startswith("/media/raw/"):
            path = "/fs/raw/" + path[len("/media/raw/"):]
        elif not path.startswith("/fs/"):
            path = "/fs/raw/" + path.lstrip("/")
        sid = sess.request("GET", path)
        while time.monotonic() < deadline:
            sess.poll(timeout=0.5)
            if sid in sess.resets:
                raise MuseGenerationError(f"下载被重置: {sess.resets[sid]}")
            st = sess.bodies.get(sid)
            if st and st.done:
                return bytes(st.out), ""
        raise MuseGenerationError("下载生成结果超时")

    def _generate_impl(self, sess: GatewaySession, prompt: str, expect: str, timeout: int,
                       on_progress=None, stop_event=None, items=None) -> dict:
        sub_sid, chat_sid = self._start_turn(sess, prompt, items)
        deadline = time.monotonic() + timeout
        session_id = None
        target_mid = None
        in_turn = False
        found: list[dict] = []
        reply_text: list[str] = []
        turn_done = False
        for ev in self._iter_events(sess, sub_sid, deadline):
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("生成被取消")
            if chat_sid in sess.resets:
                raise MuseGenerationError("chat/stream 被上游重置")
            if session_id is None:
                cb = sess.bodies.get(chat_sid)
                if cb and cb.text:
                    try:
                        j = json.loads(cb.text.strip().split("\n")[0])
                        session_id = j.get("session_id")
                    except ValueError:
                        pass
            name = ev.get("event")
            p = ev.get("payload") or {}
            if name == "delta.message_start":
                if p.get("message_id"):
                    target_mid = p.get("message_id")
                    if not in_turn:
                        # 历史回放里的旧 message_done 不能算本轮结束
                        turn_done = False
                    in_turn = True
            elif name == "delta.presentation":
                # History replay emits old presentations before our turn starts;
                # accept only those after our turn's first message_start.
                if not in_turn:
                    continue
                data = p.get("data") or {}
                added = False
                for kind_key, media_kind in (("videos", "video"), ("images", "image")):
                    for item in (data.get(kind_key) or []):
                        variants = item.get("variants") or {}
                        url = variants.get("original") or variants.get("preview")
                        if url:
                            found.append({"kind": media_kind, "url": url, "mime": item.get("mime") or "",
                                          "local_path": item.get("path") or "", "label": item.get("label")})
                            added = True
                if added:
                    try:
                        if on_progress:
                            on_progress(50)
                    except Exception:
                        pass
                    # 助手可能先发一句「收到，正在生成…」并 message_done（turn_done 已置位），
                    # 随后才把真正的视频/图片 presentation 作为独立消息推过来。
                    if turn_done:
                        break
            elif name == "delta.message_done":
                # Muse 的媒体生成经常分两条消息：先文字回复（message_done），
                # 过一会儿再推 presentation（视频要 40–120 秒）。没有拿到预期媒体前
                # 不能因为第一条 message_done 就退出，否则必然 found=0。
                turn_done = True
                if found:
                    break
            elif name == "task.status":
                st = str(p.get("status") or "")
                if in_turn and st == "completed" and (found or turn_done):
                    break
            elif name == "delta.text_append":
                if target_mid is None or p.get("message_id") == target_mid:
                    reply_text.append(str(p.get("text") or ""))

        matches = [f for f in found if f["kind"] == expect] or []
        if not matches and expect == "image":
            matches = found + matches
        if not matches:
            snippet = " ".join("".join(reply_text).split())[:200]
            raise MuseGenerationError(
                f"未拿到生成结果 (expect={expect}, found={len(found)})"
                + (f" 回复：{snippet}" if snippet else ""))
        pick = matches[-1]
        try:
            if on_progress:
                on_progress(70)
        except Exception:
            pass
        data, _ = self._download_over_tunnel(sess, pick["url"], time.monotonic() + 120)
        mime = pick.get("mime") or ""
        ext = _MIME_EXT.get(mime) or os.path.splitext(pick["url"].split("?")[0])[1].lower() or ".bin"
        if not ext.startswith("."):
            ext = "." + ext
        kind = "video" if ext in (".mp4", ".webm", ".mov") else "image"
        if expect == "video" and kind != "video":
            raise MuseGenerationError(f"期望生成视频，但拿到的是图片 ({ext})")
        name = f"{uuid.uuid4().hex}{ext}"
        dst = os.path.join(self.cfg.media_dir, name)
        os.makedirs(self.cfg.media_dir, exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)
        try:
            if on_progress:
                on_progress(95)
        except Exception:
            pass
        return {"path": dst, "filename": name, "size": len(data), "ext": ext, "mime": mime,
                "kind": kind, "via": "proto", "attachment": None, "w": None, "h": None}
