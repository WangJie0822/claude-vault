"""预览和移除一对已核验归属的工作树与本地分支。会话归属由调用方核验。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from _exe_search import which_no_cwd
from git_commit_vault import _clean_env


def git(repo, *args, check=True, timeout=15):
    """按参数数组执行 Git，不继承会重定向仓库的环境变量。"""
    executable = which_no_cwd("git")
    if executable is None:
        raise ValueError("git_unavailable")
    return subprocess.run(
        [executable, "-c", "core.fsmonitor=false", "-C", str(repo), *args],
        env={**_clean_env(), "GIT_OPTIONAL_LOCKS": "0"}, capture_output=True, encoding="utf-8",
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


def inspect(repo, tree, branch, created_after, created_before, initial_tip):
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
    if git(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
           "--ignored=matching", "--ignore-submodules=none").stdout:
        raise ValueError("worktree_has_changes_or_extra_files")
    if any(entry.startswith("160000 ") for entry in
           git(tree, "ls-files", "--stage", "-z").stdout.split("\0")):
        raise ValueError("contains_submodule")
    if any(entry and (entry[0].islower() or entry[0] == "S") for entry in
           git(tree, "ls-files", "-v", "-z").stdout.split("\0")):
        raise ValueError("worktree_has_hidden_index_entries")
    stat = admin.stat()
    # reflog 只有秒级时间，另用 Git 登记目录的高精度时间识别同秒重建。
    # 没有 birthtime 时使用 ctime。登记改动会使 ctime 更新，证据不足则保留。
    registration_time = getattr(stat, "st_birthtime_ns", stat.st_ctime_ns)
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
    base_tip = git(repo, "rev-parse", "--verify", base).stdout.strip()
    tip = git(repo, "rev-parse", "--verify", ref).stdout.strip()
    if tip != row["HEAD"] or git(repo, "merge-base", "--is-ancestor", tip, base_tip,
                                check=False).returncode != 0:
        raise ValueError("not_merged_into_primary")
    # 无 upstream 时，git branch -d 会以主检出的 HEAD 再次检查可达性。
    if git(repo, "for-each-ref", "--format=%(upstream)", ref).stdout.strip():
        raise ValueError("branch_has_upstream")
    snapshot = {
        "repo": str(repo), "worktree": str(tree), "ref": ref, "tip": tip,
        "base": base, "base_tip": base_tip, "admin": str(admin),
        "registration": [stat.st_dev, stat.st_ino, registration_time],
        "created_after": created_after, "created_before": created_before,
        "branch_created_at": branch_start, "worktree_created_at": tree_start,
        "initial_tip": tree_oid,
    }
    return {**snapshot, "fingerprint": hashlib.sha256(
        json.dumps(snapshot, sort_keys=True).encode("utf-8")).hexdigest()}


def remove(repo, tree, branch, preview):
    """重查预览、探测 Windows 目录占用，然后分步移除。"""
    if os.name == "nt":
        probe = tree.with_name(f".summary-cleanup-{uuid4().hex}")
        tree.rename(probe)
        try:
            probe.rename(tree)
        except OSError as exc:
            return {"status": "partial", "reason": str(exc), "renamed_to": str(probe)}
    current = inspect(repo, tree, branch, preview["created_after"],
                      preview["created_before"], preview["initial_tip"])
    if current["fingerprint"] != preview["fingerprint"]:
        raise ValueError("preview_changed")
    # 移到同一父目录下的唯一临时路径。旧路径上迟到的文件写入不会随工作树删除。
    holding = tree.with_name(f".summary-remove-{uuid4().hex}")
    try:
        git(repo, "worktree", "move", "--", str(tree), str(holding), timeout=None)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "partial", "reason": str(exc), "temporary_path": str(holding)}
    try:
        moved = inspect(repo, holding, branch, preview["created_after"],
                        preview["created_before"], preview["initial_tip"])
        identity = ("admin", "registration", "ref", "tip", "base", "base_tip")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="主检出绝对路径")
    parser.add_argument("--worktree", required=True, type=Path, help="待清理工作树绝对路径")
    parser.add_argument("--branch", required=True, help="会话新建的本地分支名")
    parser.add_argument("--created-after", required=True, type=int, help="已核验调用开始的 Unix 纳秒")
    parser.add_argument("--created-before", required=True, type=int, help="已核验成功回执的 Unix 纳秒")
    parser.add_argument("--initial-tip", required=True, help="创建成功回执中的 HEAD")
    parser.add_argument("--apply", metavar="FINGERPRINT", help="使用用户确认的预览指纹执行")
    args = parser.parse_args()
    try:
        preview = inspect(args.repo, args.worktree, args.branch, args.created_after,
                          args.created_before, args.initial_tip)
        if args.apply is None:
            result = {"status": "eligible", **preview}
        elif preview["fingerprint"] != args.apply:
            raise ValueError("preview_changed")
        else:
            result = {**preview, **remove(args.repo, args.worktree, args.branch, preview)}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"status": "kept", "reason": str(exc)}
    print(json.dumps(result))
    return int(result["status"] == "partial")


if __name__ == "__main__":
    from _exe_search import harden_exe_search

    harden_exe_search()
    raise SystemExit(main())
