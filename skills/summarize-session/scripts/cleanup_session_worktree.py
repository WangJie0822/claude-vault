"""预览和移除一对已核验归属的工作树与本地分支。会话归属由调用方核验。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from calendar import timegm
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

from _exe_search import which_no_cwd
from git_commit_vault import _clean_env
from _ignored_tree import ignored_snapshot, valid_ignored_report


class IgnoredEntries(ValueError):
    """归属及合入已核验，但仍有必须由用户处置的忽略项。"""

    def __init__(self, paths):
        super().__init__("worktree_has_changes_or_extra_files")
        self.count = len(paths)
        self.paths = []
        budget = 16 * 1024
        for path in paths[:100]:
            budget -= len(json.dumps(path)) + 2
            if budget < 0:
                break
            self.paths.append(path)


def git(repo, *args, check=True, timeout=15, binary=False):
    """按参数数组执行 Git，不继承会重定向仓库的环境变量。"""
    executable = which_no_cwd("git")
    if executable is None:
        raise ValueError("git_unavailable")
    return subprocess.run(
        [executable, "-c", "core.fsmonitor=false", "-C", str(repo), *args],
        env={**_clean_env(), "GIT_OPTIONAL_LOCKS": "0"}, capture_output=True, encoding=None if binary else "utf-8",
        timeout=timeout, check=check,
    )


def worktrees(repo):
    """用 NUL 分隔读取路径，避免空格、引号和非 ASCII 路径被改写。"""
    raw = git(repo, "worktree", "list", "--porcelain", "-z").stdout
    return [
        dict(field.partition(" ")[::2] for field in record.split("\0"))
        for record in raw.split("\0\0") if record
    ]


def canonical(path):
    """只接受能明确定位的真实绝对路径，拒绝链接或路径别名。"""
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("noncanonical_path")
    return path


def creation_record(repo, ref):
    """读取最早仍保留的 reflog 记录，交叉核对创建时间和起点。"""
    records = git(repo, "reflog", "show", "--date=unix", "--format=%gD%x00%H%x00%gs",
                  ref).stdout.splitlines()
    if not records:
        raise ValueError("creation_reflog_unavailable")
    selector, oid, action = records[-1].split("\0", 2)
    match = re.search(r"@\{(\d+)\}$", selector)
    if match is None:
        raise ValueError("creation_reflog_unavailable")
    return int(match[1]), oid, action


def registration_birthtime(admin, info, ssh_scope, *, require_birth=False):
    """获取 Git 登记目录的创建时间。Linux 的目录 ctime 会随 HEAD 日志写入而变。"""
    if ssh_scope is None and not require_birth:
        return info.st_birthtime_ns if hasattr(info, "st_birthtime_ns") else info.st_ctime_ns
    birth = getattr(info, "st_birthtime_ns", None)
    # Python 3.12 之前的 Windows 将创建时间放在 st_ctime_ns。
    if birth is None and os.name == "nt" and sys.version_info < (3, 12) and isinstance(info, os.stat_result):
        birth = info.st_ctime_ns
    if birth is None and sys.platform == "darwin" and hasattr(info, "st_birthtime"):
        birth = round(info.st_birthtime * 10**9)
    if birth is None:
        executable = which_no_cwd("stat")
        if executable is not None:
            output = subprocess.run(
                [executable, "-c", "%w", "--", str(admin)],
                env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"},
                capture_output=True, encoding="utf-8", timeout=15,
            )
            match = re.fullmatch(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.(\d{9}) \+0000",
                                 output.stdout.strip())
            if output.returncode == 0 and match:
                seconds = timegm(datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").timetuple())
                birth = seconds * 10**9 + int(match[2])
    # 拒绝缺失或仅精确到秒的时间，不能用可变的元数据时间证明归属。
    if not isinstance(birth, int) or birth <= 0 or birth % 10**9 == 0:
        raise ValueError("registration_birthtime_unavailable")
    return birth


def inspect(repo, tree, branch, created_after, created_before, initial_tip, ssh_scope=None, *, expected_base=None, include_ignored=False):
    """检查单个目标，并冻结用户预览所批准的身份和提交。"""
    canonical(repo)
    canonical(tree)
    cwd = Path.cwd().resolve()
    if tree == repo or tree in repo.parents or tree == cwd or tree in cwd.parents:
        raise ValueError("protected_checkout")
    if branch.startswith("-"):
        raise ValueError("invalid_branch")
    ref = f"refs/heads/{branch}"
    git(repo, "check-ref-format", ref)
    records = worktrees(repo)
    if not records or Path(records[0]["worktree"]) != repo:
        raise ValueError("repo_is_not_primary")
    matches = [row for row in records[1:] if Path(row["worktree"]) == tree]
    if len(matches) != 1 or matches[0].get("branch") != ref:
        raise ValueError("worktree_branch_mismatch")
    row = matches[0]
    if set(row) != {"worktree", "HEAD", "branch"}:
        raise ValueError("worktree_locked_or_unavailable")
    if any(tree in Path(record["worktree"]).resolve().parents for record in records):
        raise ValueError("contains_linked_worktree")
    admin = Path(git(tree, "rev-parse", "--absolute-git-dir").stdout.rstrip("\n"))
    common = Path(git(repo, "rev-parse", "--absolute-git-dir").stdout.rstrip("\n"))
    if admin.parent != common / "worktrees":
        raise ValueError("worktree_admin_mismatch")
    if any((admin / name).exists() for name in (
        "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD",
        "rebase-merge", "rebase-apply", "sequencer", "BISECT_START",
    )):
        raise ValueError("git_operation_in_progress")
    if any(entry.startswith("160000 ") for entry in
           git(tree, "ls-files", "--stage", "-z").stdout.split("\0")):
        raise ValueError("contains_submodule")
    if any(entry and (entry[0].islower() or entry[0] == "S") for entry in
           git(tree, "ls-files", "-v", "-z").stdout.split("\0")):
        raise ValueError("worktree_has_hidden_index_entries")
    stat = admin.stat()
    # reflog 只有秒级时间，另用 Git 登记目录的高精度时间识别同秒重建。
    # -c 也须使用稳定的本机登记出生时间，提交或移位都会改变 Linux 的 ctime。
    birth_options = {"require_birth": True} if include_ignored and ssh_scope is None else {}
    registration_time = registration_birthtime(admin, stat, ssh_scope, **birth_options)
    if not created_after <= registration_time <= created_before:
        raise ValueError("registration_time_mismatch")
    tree_start, tree_oid, _ = creation_record(tree, "HEAD")
    branch_start, branch_oid, action = creation_record(repo, ref)
    if (not re.fullmatch(r"[0-9a-f]{7,64}", initial_tip)
            or not action.startswith("branch: Created from ")
            or tree_oid != branch_oid or not tree_oid.startswith(initial_tip)
            or branch_start > tree_start
            or not created_after // 10**9 <= branch_start <= tree_start <= created_before // 10**9):
        raise ValueError("creation_evidence_mismatch")
    base = git(repo, "symbolic-ref", "HEAD").stdout.strip()
    if expected_base is not None and base != f"refs/heads/{expected_base}":
        raise ValueError("unexpected_primary_branch")
    base_tip = git(repo, "rev-parse", "--verify", base).stdout.strip()
    tip = git(repo, "rev-parse", "--verify", ref).stdout.strip()
    if tip != row["HEAD"] or git(repo, "merge-base", "--is-ancestor", tip, base_tip,
                                check=False).returncode != 0:
        raise ValueError("not_merged_into_primary")
    # 无 upstream 时，git branch -d 会以主检出的 HEAD 再次检查可达性。
    if git(repo, "for-each-ref", "--format=%(upstream)", ref).stdout.strip():
        raise ValueError("branch_has_upstream")
    status_args = ("status", "--porcelain=v1", "-z", "--untracked-files=all",
                   "--ignored=matching", "--ignore-submodules=none")
    changes = git(tree, *status_args, binary=True).stdout.decode("utf-8")
    ignored = []
    if changes:
        # 只有归属、合入及 Git 状态均核验后，才列出忽略项供只读预览。
        entries = changes.rstrip("\0").split("\0")
        if not all(entry.startswith("!! ") for entry in entries):
            raise ValueError("worktree_has_changes_or_extra_files")
        ignored = [entry[3:] for entry in entries]
        if not include_ignored:
            raise IgnoredEntries(ignored)
    snapshot = {
        "repo": str(repo), "worktree": str(tree), "ref": ref, "tip": tip,
        "base": base, "base_tip": base_tip, "admin": str(admin),
        "registration": [stat.st_dev, stat.st_ino, registration_time],
        "created_after": created_after, "created_before": created_before,
        "branch_created_at": branch_start, "worktree_created_at": tree_start,
        "initial_tip": tree_oid,
    }
    if include_ignored:
        # 即便预览为空也绑定启用状态，不能沿用另一种模式的确认。
        snapshot["ignored"] = ignored_snapshot(tree, ignored)
        # 遍历中新增的独立忽略根不在初始集合，须复读 Git 清单。
        if git(tree, *status_args, binary=True).stdout.decode("utf-8") != changes:
            raise ValueError("worktree_changed_during_scan")
    if ssh_scope is not None:
        snapshot["ssh_scope"] = ssh_scope
    return {**snapshot, "fingerprint": hashlib.sha256(
        json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest()}


def remove(repo, tree, branch, preview):
    """重查预览、探测 Windows 目录占用，然后分步移除。"""
    if os.name == "nt":
        probe = temporary_path(tree, preview, "cleanup")
        if os.path.lexists(probe):
            raise ValueError("probe_path_exists")
        tree.rename(probe)
        try:
            probe.rename(tree)
        except OSError as exc:
            return {"status": "partial", "reason": str(exc), "renamed_to": str(probe)}
    evidence = (preview["created_after"], preview["created_before"],
                preview["initial_tip"], preview.get("ssh_scope"))
    options = {"include_ignored": True} if "ignored" in preview else {}
    current = inspect(repo, tree, branch, *evidence, **options)
    if current["fingerprint"] != preview["fingerprint"]:
        raise ValueError("preview_changed")
    # 移到同一父目录下的唯一临时路径。旧路径上迟到的文件写入不会随工作树删除。
    holding = temporary_path(tree, preview, "remove")
    if os.path.lexists(holding):
        raise ValueError("holding_path_exists")
    try:
        git(repo, "worktree", "move", "--", str(tree), str(holding), timeout=None)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "partial", "reason": str(exc), "temporary_path": str(holding)}
    try:
        moved = inspect(repo, holding, branch, *evidence, **options)
        identity = ("admin", "registration", "ref", "tip", "base", "base_tip")
        if options:
            identity += ("ignored",)
        if any(moved[key] != preview[key] for key in identity):
            raise ValueError("worktree_changed_during_move")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # 发现新文件时让它们随工作树一起恢复。原路径被占用时保留临时检出。
        restored = False
        if not tree.exists():
            try:
                git(repo, "worktree", "move", "--", str(holding), str(tree), timeout=None)
                restored = tree.is_dir() and not holding.exists()
            except (OSError, subprocess.SubprocessError):
                pass
        return {
            "status": "kept" if restored else "partial", "reason": str(exc),
            "temporary_path": None if restored else str(holding),
        }
    error = ""
    try:
        deleted = git(repo, "worktree", "remove", "--", str(holding), check=False, timeout=None)
        if deleted.returncode:
            error = deleted.stderr.strip() or "git_worktree_remove_failed"
    except (OSError, subprocess.SubprocessError) as exc:
        error = str(exc)
    try:
        still_registered = any(Path(row["worktree"]) == holding for row in worktrees(repo))
    except (OSError, ValueError, subprocess.SubprocessError):
        still_registered = None
    if error or holding.exists() or still_registered is not False:
        return {
            "status": "partial", "reason": error or "remove_not_verified",
            "temporary_path": str(holding),
            "directory_exists": holding.exists(), "registered": still_registered,
        }
    error = ""
    try:
        if (git(repo, "symbolic-ref", "HEAD").stdout.strip() != preview["base"]
                or git(repo, "rev-parse", "--verify", "HEAD").stdout.strip() != preview["base_tip"]
                or git(repo, "rev-parse", "--verify", preview["ref"]).stdout.strip() != preview["tip"]
                or git(repo, "for-each-ref", "--format=%(upstream)", preview["ref"]).stdout.strip()):
            raise ValueError("branch_or_base_changed")
        git(repo, "branch", "-d", "--", branch, timeout=None)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = str(exc)
    try:
        branch_status = git(repo, "show-ref", "--verify", "--quiet",
                            preview["ref"], check=False).returncode
    except (OSError, subprocess.SubprocessError):
        branch_status = None
    if error or branch_status != 1:
        return {
            "status": "partial", "reason": error or "branch_remove_not_verified",
            "worktree_removed": True,
            "branch_removed": branch_status == 1 if branch_status in (0, 1) else None,
        }
    return {"status": "removed", "worktree_removed": True, "branch_removed": True}


def temporary_path(tree, preview, operation):
    """远端在预览时公布暂存及探测路径，供断线后只读回查。"""
    suffix = preview["fingerprint"] if "ssh_scope" in preview else uuid4().hex
    return tree.with_name(f".summary-{operation}-{suffix}")


# SSH 仅承载这一固定的隔离入口。会话记录中的命令不会在远端重放。
_SSH_BOOTSTRAP = """\
import hashlib
import json
import os
import runpy
import socket
import sys
import tempfile
import uuid
from pathlib import Path

if sys.version_info < (3, 9):
    raise SystemExit('remote_python_requires_3_9')
with tempfile.TemporaryDirectory(prefix='summary-ssh-') as directory:
    for name, content in sources.items():
        (Path(directory) / name).write_text(content, encoding='utf-8')
    sys.path.insert(0, directory)
    from _exe_search import harden_exe_search
    harden_exe_search()
    node = uuid.getnode()
    if node & (1 << 40):
        print(json.dumps({'status': 'kept', 'reason': 'remote_identity_unavailable'}))
        raise SystemExit(0)
    identity = [endpoint, socket.gethostname(), node, getattr(os, 'getuid', lambda: None)()]
    scope = hashlib.sha256(json.dumps(identity).encode('utf-8')).hexdigest()
    module = runpy.run_path(str(Path(directory) / 'cleanup_session_worktree.py'))
    exit_code = module['main'](arguments, ssh_scope=scope)
raise SystemExit(exit_code)
"""
_SSH_SOURCES = ("cleanup_session_worktree.py", "_ignored_tree.py", "_exe_search.py", "git_commit_vault.py", "_fs.py")


def run_ssh(command, *, input):
    """限量接收两个流，防止远端输出挤占本地内存或让管道互相阻塞。"""
    limit = 64 * 1024
    # 固定负载先落临时句柄，主线程只等进程，远端不读 stdin 时超时仍生效。
    with TemporaryFile() as payload, ThreadPoolExecutor(max_workers=2) as readers:
        payload.write(input.encode("utf-8"))
        payload.seek(0)
        with subprocess.Popen(command, stdin=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            def read(stream):
                data = stream.read(limit + 1)
                if len(data) > limit:
                    process.kill()
                    raise ValueError("ssh_output_limit_exceeded")
                return data.decode("utf-8")

            stdout = readers.submit(read, process.stdout)
            stderr = readers.submit(read, process.stderr)
            try:
                code = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            return subprocess.CompletedProcess(command, code, stdout.result(), stderr.result())


def verified_ssh_result(result, returncode, confirmed):
    """只有清理助手的完整状态可以作为预览或删除回执。"""
    if not isinstance(result, dict):
        return False
    status = result.get("status")
    if status == "kept":
        return returncode == 0 and bool(result.get("reason"))
    fingerprint = result.get("fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        return False
    if confirmed is None:
        fields = ("repo", "worktree", "ref", "tip", "base", "base_tip", "ssh_scope", "temporary_path")
        return status == "eligible" and returncode == 0 and all(
            isinstance(result.get(field), str) and result[field] for field in fields
        )
    if fingerprint != confirmed:
        return False
    if status == "partial":
        return returncode == 1 and bool(result.get("reason"))
    return (status == "removed" and returncode == 0 and result.get("worktree_removed") is True
            and result.get("branch_removed") is True)


def remote_cleanup(host, port, arguments, confirmed):
    """在已识别的 SSH 端点运行同版本清理逻辑，仅接受结构化终态。"""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.\-]*", host):
        return {"status": "kept", "reason": "invalid_ssh_destination"}
    port = 22 if port is None else port
    if not 1 <= port <= 65535:
        return {"status": "kept", "reason": "invalid_ssh_port"}
    executable = which_no_cwd("ssh")
    if executable is None:
        return {"status": "kept", "reason": "ssh_unavailable"}
    directory = Path(__file__).resolve().parent
    try:
        sources = {name: (directory / name).read_text(encoding="utf-8") for name in _SSH_SOURCES}
    except OSError as exc:
        return {"status": "kept", "reason": "ssh_helper_unavailable", "detail": str(exc)}
    payload = {"sources": sources, "endpoint": [host, port], "arguments": arguments}
    # repr 只封装 JSON 字符串，路径和分支不会成为 Python 语句或 SSH 命令的一部分。
    program = f"import json\nglobals().update(json.loads({json.dumps(payload)!r}))\n" + _SSH_BOOTSTRAP
    command = [executable, "-T", "-F", "none", "-p", str(port),
               "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes",
               "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ControlPath=none",
               "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=10",
               "--", host, "python3 -I -S -"]
    try:
        response = run_ssh(command, input=program)
        try:
            result = json.loads(response.stdout)
        except ValueError:
            result = None
        if (verified_ssh_result(result, response.returncode, confirmed)
                and (result["status"] != "eligible" or "--include-ignored" not in arguments
                     or valid_ignored_report(result.get("ignored")))):
            return {**result, "ssh_host": host, "ssh_port": port}
        detail = response.stderr.strip()[:4096]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = str(exc) if not isinstance(exc, subprocess.TimeoutExpired) else "ssh_timeout"
    return {"status": "unknown" if confirmed is not None else "kept", "reason": "ssh_result_unverified",
            "ssh_host": host, "ssh_port": port, "detail": detail}


def main(argv=None, *, ssh_scope=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="主检出绝对路径")
    parser.add_argument("--worktree", required=True, help="待清理工作树绝对路径")
    parser.add_argument("--branch", required=True, help="会话新建的本地分支名")
    parser.add_argument("--created-after", required=True, type=int, help="已核验调用开始的 Unix 纳秒")
    parser.add_argument("--created-before", required=True, type=int, help="已核验成功回执的 Unix 纳秒")
    parser.add_argument("--initial-tip", required=True, help="创建成功回执中的 HEAD")
    parser.add_argument("--expected-base", help="由调用方核验的主检出基线分支")
    parser.add_argument("--include-ignored", action="store_true", help="预览并在确认后随工作树永久删除 Git 忽略项")
    parser.add_argument("--apply", metavar="FINGERPRINT", help="使用用户确认的预览指纹执行")
    if ssh_scope is None:
        parser.add_argument("--ssh-host", help="已核验的直连 SSH 账号和主机（user@host）")
        parser.add_argument("--ssh-port", type=int, help="创建时使用的 SSH 端口")
    args = parser.parse_args(argv)
    if ssh_scope is None and args.ssh_host is not None:
        # 以原始字符串重建参数，远端解释自己的路径；本机不调用 Path.resolve()。
        arguments = [f"--{name.replace('_', '-')}={value}" for name, value in vars(args).items()
                     if not name.startswith("ssh_") and name != "include_ignored" and value is not None]
        if args.include_ignored:
            arguments.append("--include-ignored")
        result = remote_cleanup(args.ssh_host, args.ssh_port, arguments, args.apply)
        print(json.dumps(result))
        return int(result["status"] in ("partial", "unknown"))
    if ssh_scope is None and args.ssh_port is not None:
        parser.error("--ssh-port requires --ssh-host")
    repo, tree = Path(args.repo), Path(args.worktree)
    try:
        preview = inspect(repo, tree, args.branch, args.created_after,
                          args.created_before, args.initial_tip, ssh_scope, expected_base=args.expected_base,
                          include_ignored=args.include_ignored)
        if args.apply is None:
            result = {"status": "eligible", **preview}
            if ssh_scope is not None:
                result["temporary_path"] = str(temporary_path(tree, preview, "remove"))
                if os.name == "nt":
                    result["probe_path"] = str(temporary_path(tree, preview, "cleanup"))
        elif preview["fingerprint"] != args.apply:
            raise ValueError("preview_changed")
        else:
            result = {**preview, **remove(repo, tree, args.branch, preview)}
    except IgnoredEntries as exc:
        result = {"status": "kept", "reason": str(exc)}
        if args.apply is None:
            result.update(reason="ignored_worktree_entries", ignored_paths=exc.paths,
                          ignored_count=exc.count, ignored_paths_truncated=len(exc.paths) < exc.count)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"status": "kept", "reason": str(exc)}
    print(json.dumps(result))
    return int(result["status"] == "partial")


if __name__ == "__main__":
    from _exe_search import harden_exe_search

    harden_exe_search()
    raise SystemExit(main())
