"""冻结随工作树删除的忽略项。只读目录和文件，不执行嵌套仓库中的代码。"""

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


def check_mount_table(root, lines):
    """Linux 同设备绑定挂载无法仅用 st_dev 区分，检查整个工作树的挂载边界。"""
    seen = False
    for line in lines:
        fields = line.split()
        if len(fields) < 10 or "-" not in fields or not fields[4].startswith("/"):
            raise ValueError("mount_table_invalid")
        seen = True
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
        if mount == root or root in mount.parents:
            raise ValueError("worktree_contains_mount")
    if not seen:
        raise ValueError("mount_table_unavailable")


def _kind(info):
    if stat.S_ISLNK(info.st_mode):
        return "link"
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("unsupported_reparse_point")
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    if stat.S_ISREG(info.st_mode):
        return "file"
    raise ValueError("unsupported_special_file")


def _identity(info):
    return info.st_mode, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _hash_file(path, info):
    """以固定大小分块读取，拒绝打开时被换掉或读取期间发生改变的文件。"""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != _identity(info):
            raise ValueError("ignored_file_changed")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ignored_snapshot(tree, paths):
    """使用相对路径，保证 Git 移位前后的清单可比；绝不沿符号链接递归。"""
    if sys.platform.startswith("linux"):
        with open("/proc/self/mountinfo", encoding="utf8", errors="surrogateescape") as stream:
            check_mount_table(tree, stream)
    if len(json.dumps(paths)) > 32 * 1024:
        raise ValueError("ignored_manifest_too_large")
    roots = set()
    for raw in paths:
        rel = Path(raw)
        if (rel.anchor or not rel.parts or ".." in rel.parts or rel.as_posix() != raw.rstrip("/")
                or rel.parts[0].lower() == ".git" or rel in roots):
            raise ValueError("invalid_ignored_path")
        roots.add(rel)

    digest = hashlib.sha256()
    counts = dict(files=0, bytes=0, links=0, nested_git=0)
    device = tree.lstat().st_dev
    pending = [(tree, False)]
    found = set()
    while pending:
        path, inherited = pending.pop()
        info = path.lstat()
        kind = _kind(info)
        relative = path.relative_to(tree)
        if relative in roots:
            found.add(relative)
        ignored = inherited or relative in roots
        if info.st_dev != device or (kind == "dir" and os.path.ismount(path)):
            raise ValueError("worktree_contains_mount")
        if kind == "dir":
            # 也检查未被 Git 单列的父目录。Windows 的 junction 可能出现在任一层。
            with os.scandir(path) as children:
                names = sorted(c.name for c in children)
            # 裸仓或独立 Git 管理目录没有 .git 这一层，不能当作普通缓存删除。
            if ignored and path.name.lower() != ".git" and {"HEAD", "objects", "refs"} <= set(names):
                raise ValueError("ignored_git_repository")
            pending.extend((path / name, ignored) for name in names)
        if not ignored:
            continue
        if path.name.lower() == ".git":
            counts["nested_git"] += 1
        payload = ""
        if kind == "link":
            counts["links"] += 1
            payload = os.readlink(path)
        elif kind == "file":
            counts["files"] += 1
            counts["bytes"] += info.st_size
            payload = _hash_file(path, info)
        if _identity(path.lstat()) != _identity(info):
            raise ValueError("ignored_entry_changed")
        row = [relative.as_posix(), kind, _identity(info), payload]
        digest.update(json.dumps(row, ensure_ascii=True).encode("ascii") + b"\n")
    if found != roots:
        raise ValueError("ignored_manifest_incomplete")
    return dict(paths=paths, count=len(paths), digest=digest.hexdigest(), **counts)


def valid_ignored_report(report):
    """远端预览必须明确携带完整清单及其摘要。"""
    return (isinstance(report, dict) and isinstance(report.get("paths"), list)
            and all(isinstance(path, str) and path for path in report["paths"])
            and all(type(report.get(key)) is int and report[key] >= 0
                    for key in ("count", "files", "bytes", "links", "nested_git"))
            and report["count"] == len(report["paths"])
            and isinstance(report.get("digest"), str)
            and re.fullmatch("[0-9a-f]{64}", report["digest"]) is not None)
