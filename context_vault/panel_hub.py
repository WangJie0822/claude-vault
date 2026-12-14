"""多线程面板共用的本机监听器。管理端认证与浏览器凭据独立。"""
from __future__ import annotations

import hmac
import json
import math
from pathlib import Path
import re
import sys
import threading
import time

from . import control
from .panel_server import Handler, PanelServer, IDLE_SECONDS, LAUNCH_TICKET_TTL
from .session_source import resolve_current_session


AUTH_WINDOW = 30
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def _mac(key, data):
    return hmac.digest(key, data, "sha256").hex()


class SessionPanel:
    """同一线程的登记、兑换和浏览器操作按顺序执行。"""
    def __init__(self, home, thread_id):
        self.home = home
        self.thread_id = thread_id
        self.lock = threading.RLock()
        self.ticket_lock = self.lock
        self.ticket_digest = None
        self.last_activity = time.monotonic()


class Hub(PanelServer):
    def __init__(self, home, secret):
        super().__init__(("127.0.0.1", 0), HubHandler)
        self.home = home
        self.secret = secret
        self.lock = threading.Lock()
        self.sessions = {}
        self.nonces = {}
        self.stopping = False
        self.created = time.monotonic()

    def authenticate(self, data, *, cancel=False):
        fields = {"thread_id", "codex_home", "transcript_path", "ticket_digest", "nonce", "ts", "mac"}
        if cancel:
            fields.add("action")
        if not isinstance(data, dict) or set(data) != fields or (cancel and data["action"] != "cancel"):
            return False
        signature = data.pop("mac")
        if not isinstance(signature, str) or not HEX_DIGEST.fullmatch(signature):
            return False
        wire = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if not hmac.compare_digest(signature, _mac(self.secret, wire)):
            return False
        nonce, timestamp = data["nonce"], data["ts"]
        now = time.time()
        if (not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", nonce)
                or type(timestamp) not in (int, float) or not math.isfinite(timestamp)
                or abs(now - timestamp) > AUTH_WINDOW):
            return False
        with self.lock:
            self.nonces = {key: end for key, end in self.nonces.items() if end >= now}
            if nonce in self.nonces:
                return False
            self.nonces[nonce] = timestamp + AUTH_WINDOW
        return True

    def register(self, data):
        tid, root, digest = data["thread_id"], data["codex_home"], data["ticket_digest"]
        if (not isinstance(tid, str) or not THREAD_ID.fullmatch(tid)
                or not isinstance(root, str) or not Path(root).is_absolute()
                or not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest)):
            raise ValueError("invalid registration")
        # 精确路径仍由 resolver 核验归属、元数据和线程，避免在启动锁内重复遍历历史目录。
        transcript = data["transcript_path"]
        if not isinstance(transcript, str) or not Path(transcript).is_absolute():
            raise ValueError("invalid transcript path")
        ref = resolve_current_session(host="codex", context={"thread_id": tid, "codex_home": root,
            "transcript_path": transcript}, home=self.home)
        if ref.actor_kind != "main":
            raise ValueError("main thread required")
        while True:
            with self.lock:
                if self.stopping:
                    return False
                panel = self.sessions.setdefault(tid, SessionPanel(self.home, tid))
            with panel.lock:
                with self.lock:
                    if self.sessions.get(tid) is not panel:
                        continue
                if panel.ticket_digest != digest:
                    panel.capability = control.attach(ref, home=self.home, codex_home=Path(root))["capability"]
                    panel.ticket_digest = digest
                    panel.ticket_used = False
                    panel.last_activity = time.monotonic()
                    panel.ticket_deadline = panel.last_activity + LAUNCH_TICKET_TTL
            return True

    def cancel(self, data):
        """仅撤销匹配的登记。晚到的打开失败回调不会关闭同线程的新面板。"""
        tid, digest = data["thread_id"], data["ticket_digest"]
        if (not isinstance(tid, str) or not THREAD_ID.fullmatch(tid)
                or not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest)):
            raise ValueError("invalid cancellation")
        with self.lock:
            panel = self.sessions.get(tid)
        if panel is None:
            return
        with panel.lock:
            with self.lock:
                if self.sessions.get(tid) is not panel:
                    return
            if panel.ticket_digest != digest:
                return
            try:
                control.detach(panel.capability, home=self.home)
            except ValueError:
                # 过期或已被新凭证取代的旧租约已经无法续租。
                pass
            self.remove(panel)

    def remove(self, panel):
        """调用方持有线程锁。删除最后一项与新登记在同一把注册表锁下裁决。"""
        with self.lock:
            if self.sessions.get(panel.thread_id) is not panel:
                return
            del self.sessions[panel.thread_id]
            if not self.sessions:
                self.stopping = True

    def reap(self):
        while True:
            with self.lock:
                panels = list(self.sessions.values())
                if not panels and time.monotonic() - self.created >= IDLE_SECONDS:
                    self.stopping = True
                if self.stopping:
                    break
            for panel in panels:
                if not panel.lock.acquire(blocking=False):
                    continue
                try:
                    if time.monotonic() - panel.last_activity >= IDLE_SECONDS:
                        if panel.ticket_digest is not None:
                            try:
                                control.detach(panel.capability, home=self.home)
                            except (ValueError, OSError):
                                pass
                        self.remove(panel)
                finally:
                    panel.lock.release()
            time.sleep(.25)
        self.shutdown()


class HubHandler(Handler):
    timeout = 3  # 慢连接读写不得一直占住线程锁。
    launch_redirect = "../#"

    @property
    def panel(self):
        return self._panel

    def close_panel(self):
        self.server.remove(self.panel)

    def _manage(self, *, cancel):
        expected = "127.0.0.1:" + str(self.server.server_port)
        if self.headers.get_all("Host") != [expected] or "Origin" in self.headers:
            self._reject_unread(403, {"error": "registration_denied"})
            return
        length = self.headers.get("Content-Length", "")
        if (not re.fullmatch(r"[0-9]{1,5}", length) or int(length) > 16384
                or self.headers.get_content_type() != "application/json"):
            self._reply(400, {"error": "invalid_registration"})
            return
        self.connection.settimeout(3)
        try:
            data = json.loads(self.rfile.read(int(length)))
            if not self.server.authenticate(data, cancel=cancel):
                self._reply(403, {"error": "registration_denied"})
                return
            status = 200
            if cancel:
                self.server.cancel(data)
                prefix = "cancelled:"
            elif self.server.register(data):
                prefix = "registered:"
            else:
                # 退出状态独立签名，防止错误监听器诱导启动器替换登记。
                prefix, status = "retiring:", 503
            proof = (prefix + data["nonce"] + ":" + data["ticket_digest"]).encode("ascii")
            self._reply(status, {"proof": _mac(self.server.secret, proof)})
        except (TypeError, ValueError, OSError, OverflowError, RecursionError):
            self._reply(400, {"error": "invalid_registration"})

    def _route(self, handler):
        match = re.fullmatch(r"/sessions/([A-Za-z0-9][A-Za-z0-9_-]{0,127})(/.*)", self.path)
        if not match:
            self._reject_unread(404, {"error": "not_found"})
            return
        tid, path = match.groups()
        with self.server.lock:
            panel = self.server.sessions.get(tid)
        if panel is not None:
            with panel.lock:
                with self.server.lock:
                    current = self.server.sessions.get(tid) is panel
                if current and panel.ticket_digest is not None:
                    self._panel = panel
                    self.path = path
                    handler(self)
                    return
        self._reject_unread(404, {"error": "not_found"})

    def do_GET(self):
        self._route(Handler.do_GET)

    def do_POST(self):
        if self.path in ("/register", "/cancel"):
            self._manage(cancel=self.path == "/cancel")
        else:
            self._route(Handler.do_POST)


def main():
    raw = sys.stdin.buffer.read(16385)
    if len(raw) > 16384:
        return 2
    data = json.loads(raw)
    home = Path(data["home"]).resolve()
    if home != Path.home().resolve() or not HEX_DIGEST.fullmatch(data["secret"]):
        return 2
    with Hub(home, bytes.fromhex(data["secret"])) as hub:
        print(json.dumps({"port": hub.server_port}), flush=True)
        threading.Thread(target=hub.reap, daemon=True).start()
        hub.serve_forever()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyError, ValueError, TypeError, OSError):
        raise SystemExit(2)
