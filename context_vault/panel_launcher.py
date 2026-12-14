"""发现本机共享面板，登记单次启动票据；实例秘密只经私有文件和匿名管道传递。"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import threading
import time

from . import control
from .atomic import _windows_owner_alive, atomic_write_json, lease_lock

ROOT = Path(__file__).resolve().parents[1]
READY_TIMEOUT = 5


class _Retiring(Exception):
    """旧实例已停止接收新会话。"""


def _terminate(proc):
    if proc.poll() is not None:
        return
    for stop in (proc.terminate, proc.kill):
        try:
            stop()
            proc.wait(timeout=2)
            return
        except (OSError, subprocess.TimeoutExpired):
            continue


def _start(home):
    instance_key = secrets.token_hex(32)
    flags = ({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
             if os.name == "nt" else {"start_new_session": True})
    proc = subprocess.Popen([sys.executable, "-m", "context_vault.panel_hub"], cwd=str(ROOT),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **flags)
    ready = queue.Queue()

    def read_ready():
        try:
            ready.put(proc.stdout.readline(4096))
        except (OSError, ValueError):
            ready.put(b"")

    reader = threading.Thread(target=read_ready, daemon=True)
    reading_finished = False
    try:
        with proc.stdin:
            proc.stdin.write(json.dumps({"home": str(home), "secret": instance_key}).encode("utf-8"))
        reader.start()
        line = ready.get(timeout=READY_TIMEOUT)
        # 队列发布发生在 readline 返回后，管道缓冲锁此时已经释放。
        reading_finished = True
        info = json.loads(line)
        port = info["port"]
        if type(port) is not int or not 0 < port < 65536:
            raise ValueError("invalid port")
        return {"port": port, "pid": proc.pid, "secret": instance_key}, proc
    except Exception:
        _terminate(proc)
        raise
    finally:
        if reading_finished or not reader.is_alive():
            proc.stdout.close()


def _manage(instance, ref, codex_home, digest, *, cancel=False):
    """每次传输生成新挑战，重试保留票据摘要，响应仅承认带有效实例证明的登记。"""
    nonce = secrets.token_hex(24)
    payload = {"thread_id": ref.thread_id, "codex_home": str(codex_home),
               "transcript_path": str(ref.transcript_path),
               "ticket_digest": digest, "nonce": nonce, "ts": int(time.time())}
    if cancel:
        payload["action"] = "cancel"
    key = bytes.fromhex(instance["secret"])
    message = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
    payload["mac"] = hmac.new(key, message, hashlib.sha256).hexdigest()
    conn = http.client.HTTPConnection("127.0.0.1", instance["port"], timeout=3)
    try:
        conn.request("POST", "/cancel" if cancel else "/register", json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status not in (200, 503):
            raise ValueError("registration rejected")
        proof = json.loads(response.read(4096)).get("proof")
        state = "cancelled" if cancel else "registered"
        if response.status == 503:
            state = "retiring"
        expected = hmac.new(key, (state + ":" + nonce + ":" + digest).encode("ascii"), hashlib.sha256)
        if not isinstance(proof, str) or not hmac.compare_digest(expected.hexdigest(), proof):
            raise ValueError("invalid registration proof")
        if response.status == 503:
            raise _Retiring()
    finally:
        conn.close()


def _retry_management(instance, ref, codex_home, digest, *, cancel=False):
    for attempt in range(2):
        try:
            return _manage(instance, ref, codex_home, digest, cancel=cancel)
        except (TimeoutError, http.client.IncompleteRead, ConnectionResetError, http.client.RemoteDisconnected):
            if attempt:
                raise


def _owner_gone(pid):
    """确定原进程退出才跳过认证；权限不足或 PID 被复用时保持保守。"""
    if os.name == "nt":
        return not _windows_owner_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def _discover(path):
    if path.is_symlink():
        raise ValueError("linked instance record")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("invalid instance file")
    instance = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(instance, dict) or type(instance.get("pid")) is not int or not 0 < instance["pid"] <= 0xFFFFFFFF
            or type(instance.get("port")) is not int or not 0 < instance["port"] < 65536
            or not isinstance(instance.get("secret"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", instance["secret"])):
        raise ValueError("invalid instance record")
    return None if _owner_gone(instance["pid"]) else instance


def prepare_panel(ref, home):
    """返回当前会话的一次性链接。只有服务完成双向认证后才更新页面地址。"""
    try:
        codex_home = Path(os.environ.get("CODEX_HOME") or Path(home) / ".codex").resolve()
        # 同步验证线程、transcript 及目录链，并沿用控制状态的用户私有目录。
        path = control._ref_path(ref, home, codex_home=codex_home).with_name("panel-hub.json")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ticket = secrets.token_urlsafe(32)
        digest = hashlib.sha256(ticket.encode("ascii")).hexdigest()
        with lease_lock(path, timeout=25):
            instance = _discover(path)
            if instance:
                try:
                    _retry_management(instance, ref, codex_home, digest)
                except (ConnectionRefusedError, _Retiring):
                    instance = None
            proc = None
            if instance is None:
                instance, proc = _start(home)
                try:
                    _retry_management(instance, ref, codex_home, digest)
                except Exception:
                    _terminate(proc)
                    raise
            base = "http://127.0.0.1:{}/sessions/{}/".format(instance["port"], ref.thread_id)
            try:
                if proc is not None:
                    atomic_write_json(path, instance, private=True)
                control.set_panel_base_url(ref, base, home=home)
            except Exception:
                # 发现记录自身也可能写入失败，直接用本次已认证实例和摘要补偿。
                try:
                    _retry_management(instance, ref, codex_home, digest, cancel=True)
                finally:
                    if proc is not None:
                        _terminate(proc)
                raise
            return {"status": "prepared", "thread_id": ref.thread_id,
                    "url": base + "open/" + ticket, "pid": instance["pid"]}
    except Exception:
        raise ValueError("panel preparation failed") from None

def cancel_prepared(ref, home, prepared):
    """系统浏览器未能打开时，撤销准备结果对应的那次登记。"""
    try:
        codex_home = Path(os.environ.get("CODEX_HOME") or Path(home) / ".codex").resolve()
        path = control._ref_path(ref, home, codex_home=codex_home).with_name("panel-hub.json")
        with lease_lock(path, timeout=25):
            instance = _discover(path)
            if not instance or instance["pid"] != prepared["pid"]:
                return
            prefix = "http://127.0.0.1:{}/sessions/{}/open/".format(instance["port"], ref.thread_id)
            url = prepared["url"]
            if not url.startswith(prefix):
                return
            ticket = url[len(prefix):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
                raise ValueError("invalid panel ticket")
            digest = hashlib.sha256(ticket.encode("ascii")).hexdigest()
            try:
                _retry_management(instance, ref, codex_home, digest, cancel=True)
            except (ConnectionRefusedError, _Retiring):
                # 旧监听已关闭，不会通过另一个服务的地址撤销。
                return
    except Exception:
        raise ValueError("panel cancellation failed") from None
