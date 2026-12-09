"""Small cross-platform atomic JSON update primitives with a lease lock."""
from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator


def _windows_owner_alive(pid: int) -> bool:
    """只请求等待权限。打开失败仅在 PID 不存在时允许提前回收。"""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    synchronize = 0x00100000
    handle = kernel.OpenProcess(synchronize, False, pid)
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER
    try:
        # 退出后若仍有句柄，OpenProcess 可以成功。仅 WAIT_OBJECT_0 证明已退出。
        return kernel.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel.CloseHandle(handle)


def _owner_alive(lock: Path) -> bool:
    try:
        raw = lock.read_text(encoding="ascii", errors="replace").split()
        pid = int(raw[0])
        if not 0 < pid <= 0xFFFFFFFF:
            return True
        if os.name == "nt":
            return _windows_owner_alive(pid)
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (OSError, ValueError, IndexError, OverflowError):
        # 权限不足、锁内容损坏等不确定情况保留到硬租约过期。
        return True


@contextmanager
def lease_lock(target: Path, *, timeout: float = 2.0,
               stale_after: float = 30.0,
               hard_stale_after: float = 24 * 3600.0) -> Iterator[None]:
    lock = target.with_name(target.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    token = f"{os.getpid()} {time.time()} {secrets.token_hex(12)}"
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, token.encode("ascii"))
            finally:
                os.close(fd)
            break
        except (FileExistsError, PermissionError) as exc:
            # ⚠️ **Windows 上争用这把锁抛的不一定是 FileExistsError。** 当持有者
            # 刚 `unlink` 而句柄尚未全部关闭时，该文件进入 delete-pending 状态，
            # 此时 `os.open(O_CREAT|O_EXCL)` 抛的是 `PermissionError`
            # （winerror=5, ERROR_ACCESS_DENIED）而不是 `FileExistsError`。
            # 只捕 FileExistsError 时它**逃出整个重试循环**，再被上层的 fail-open
            # 吞掉 —— 表现为静默丢写。本机实测：8 进程 × 60 次写同一文件丢 5 条
            # （全部为 PermissionError），per-cwd 分散写 0 丢；N=16 时丢 3.1%。
            # 它也是 `test_concurrent_bumps_do_not_lose_updates` 在高负载下偶发
            # 转红的成因。
            #
            # POSIX 上没有 delete-pending 语义，`PermissionError` 就是真正的权限
            # 问题，继续原样抛出 —— 在那里重试只会白等到 timeout 再换个异常类型失败。
            if isinstance(exc, PermissionError) and os.name != "nt":
                raise
            try:
                age = time.time() - lock.stat().st_mtime
                if age > stale_after and not _owner_alive(lock):
                    lock.unlink(missing_ok=True)
                    continue
                if age > hard_stale_after:
                    # 无论存活探测说什么都强制接管。探测在若干场景下会恒判「活着」
                    # ——PID 复用、跨用户的 PermissionError、未预料到的 OSError
                    # 形态——那时锁就再没有出路了。一天前的租约不可能还在服务一个
                    # 秒级操作；给这道守卫留一条与探测结果无关的自愈路径。
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"lock timeout: {lock}")
            time.sleep(0.01)
    try:
        yield
    finally:
        try:
            # A stale-lock takeover may have replaced ownership while this
            # process was still alive. Never unlink another owner's lease.
            if lock.read_text(encoding="ascii", errors="replace") == token:
                lock.unlink(missing_ok=True)
        # 含 ValueError（UnicodeDecodeError 是其子类）：lock 内容不可解码时
        # 不得让异常从 finally 逃逸——那会掩盖 with 块里的原始异常。
        except (OSError, ValueError):
            pass


def atomic_write_json(path: Path, data: dict, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if private and os.name != 'nt':
        path.parent.chmod(0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if private:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(text)
        else:
            tmp.write_text(text, encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.02 * (2 ** attempt))
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def update_json(path: Path, mutate: Callable[[dict], dict], *,
                max_bytes: int | None = None) -> dict:
    """读-改-写一份 JSON，全程持锁。

    ⚠️ **超过 `max_bytes` 时 `current` 置空，`mutate({})` 的结果会整体覆盖原文件**
    ——包括本次调用不认识的键。这是**有意的**：调用方（`_state`）的语义就是
    「超出上限即视为损坏并重置」，且写端已在 90KB 提前裁剪、100KB 才判损坏，
    正常路径够不着。但代价要写明：真踩到时 `diag_ts` / `fallback_ts` 这类旁路
    字段会一起没掉，表现为诊断冷却被重置（多打一次提示），不是数据损坏。
    刻意不改成「超限也读入再让 mutate 裁剪」——那会把一个无界大小的文件读进内存，
    而这条路径本就是为「文件已经不正常」准备的。
    """
    with lease_lock(path):
        current: dict = {}
        try:
            if path.exists() and (max_bytes is None or path.stat().st_size <= max_bytes):
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current = loaded
        except (OSError, ValueError, json.JSONDecodeError):
            current = {}
        updated = mutate(dict(current))
        atomic_write_json(path, updated)
        return updated
