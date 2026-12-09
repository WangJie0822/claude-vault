"""收尾清理只处理已确认的 Git 工作树，使用临时仓库验证真实删除行为。"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

import cleanup_session_worktree as cleanup


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_session_worktree.py"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True, timeout=30).stdout.strip()


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "仓库"
    repo.mkdir()
    git(repo, "init", "-b", "base")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "initial")
    tree = tmp_path / "本次 工作树"
    created_after = time.time_ns()
    git(repo, "worktree", "add", "-b", "session-branch", str(tree))
    created_before = time.time_ns()
    return repo, tree, created_after, created_before, git(tree, "rev-parse", "HEAD")


def run(checkout, *options, cwd=None):
    repo, tree, after, before, tip = checkout
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--worktree", str(tree),
         "--branch", "session-branch", "--created-after", str(after),
         "--created-before", str(before), "--initial-tip", tip, *options],
        cwd=cwd or repo, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.stdout, result.stderr
    return json.loads(result.stdout)


def test_preview_then_delete_only_confirmed_pair(checkout, tmp_path):
    repo, tree, *_ = checkout
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-b", "other-branch", str(other))
    preview = run(checkout)
    assert preview["status"] == "eligible"
    assert tree.is_dir()
    result = run(checkout, "--apply", preview["fingerprint"])
    assert result["status"] == "removed"
    assert not tree.exists()
    assert git(repo, "branch", "--list", "session-branch") == ""
    assert other.is_dir()
    assert git(repo, "branch", "--list", "other-branch")


@pytest.mark.parametrize("condition", ["ignored", "dirty", "locked", "current", "unmerged"])
def test_preserves_unsafe_candidate(checkout, condition):
    repo, tree, *_ = checkout
    if condition == "ignored":
        (repo / ".git" / "info" / "exclude").write_text("fixture\n", encoding="utf-8")
        (tree / "fixture").write_text("ignored", encoding="utf-8")
    elif condition == "dirty":
        (tree / "fixture").write_text("untracked", encoding="utf-8")
    elif condition == "locked":
        git(repo, "worktree", "lock", str(tree))
    elif condition == "unmerged":
        git(tree, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "--allow-empty", "-m", "outstanding")
    assert run(checkout, cwd=tree if condition == "current" else repo)["status"] == "kept"
    assert tree.is_dir()
    assert git(repo, "branch", "--list", "session-branch")


def test_rejects_changes_after_preview(checkout):
    repo, tree, *_ = checkout
    preview = run(checkout)
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "baseline advanced")
    assert run(checkout, "--apply", preview["fingerprint"])["status"] == "kept"
    assert tree.is_dir()


def test_requires_creation_evidence_matching_live_pair(checkout):
    repo, tree, after, before, tip = checkout
    result = run((repo, tree, after, before, "0000000"))
    assert result == {"status": "kept", "reason": "creation_evidence_mismatch"}
    assert tree.is_dir()


def test_worktree_replaced_after_recorded_creation_is_preserved(checkout, monkeypatch):
    repo, tree, after, before, tip = checkout
    git(repo, "worktree", "remove", str(tree))
    git(repo, "branch", "-d", "session-branch")
    # 让新旧 reflog 仍显示同一秒，隔离高精度登记时间的判别力。
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{after // 10**9} +0000")
    git(repo, "worktree", "add", "-b", "session-branch", str(tree), tip)
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    result = run(checkout)
    assert result == {"status": "kept", "reason": "registration_time_mismatch"}
    assert tree.is_dir()


def test_ignored_file_added_after_preview_is_preserved(checkout):
    repo, tree, *_ = checkout
    (repo / ".git" / "info" / "exclude").write_text("fixture\n", encoding="utf-8")
    preview = run(checkout)
    marker = tree / "fixture"
    marker.write_text("ignored", encoding="utf-8")
    assert run(checkout, "--apply", preview["fingerprint"]) == {
        "status": "kept", "reason": "worktree_has_changes_or_extra_files",
    }
    assert marker.read_text(encoding="utf-8") == "ignored"


def test_reads_branch_ref_even_when_delete_times_out(tmp_path, monkeypatch):
    tree = tmp_path / "checkout"
    tree.mkdir()
    preview = {
        "created_after": 0, "created_before": 1, "initial_tip": "initial",
        "base": "refs/heads/base", "base_tip": "tip", "ref": "refs/heads/feature",
        "tip": "tip", "fingerprint": "confirmed", "admin": "admin", "registration": [1, 2, 3],
    }
    monkeypatch.setattr(cleanup, "inspect", lambda *args: preview)
    monkeypatch.setattr(cleanup, "worktrees", lambda repo: [])
    branch_deleted = False

    def fake_git(repo, command, *args, check=True, timeout=15):
        nonlocal branch_deleted
        if command == "worktree" and args[0] == "move":
            Path(args[-2]).rename(args[-1])
        elif command == "worktree" and args[0] == "remove":
            Path(args[-1]).rmdir()
        elif command == "branch":
            branch_deleted = True
            raise subprocess.TimeoutExpired("git branch -d", 15)
        elif command == "show-ref":
            return subprocess.CompletedProcess(args, int(branch_deleted))
        stdout = {"symbolic-ref": preview["base"], "rev-parse": "tip"}.get(command, "")
        return subprocess.CompletedProcess(args, 0, stdout, "")

    monkeypatch.setattr(cleanup, "git", fake_git)
    result = cleanup.remove(tmp_path, tree, "feature", preview)
    assert result["status"] == "partial"
    assert result["worktree_removed"] is True
    assert result["branch_removed"] is True


def test_ignored_file_during_move_is_restored_with_worktree(checkout, monkeypatch):
    repo, tree, after, before, tip = checkout
    (repo / ".git" / "info" / "exclude").write_text("fixture\n", encoding="utf-8")
    preview = cleanup.inspect(repo, tree, "session-branch", after, before, tip)
    actual_git = cleanup.git

    def add_marker_during_move(repo, *args, **kwargs):
        if args[:2] == ("worktree", "move") and args[-2] == str(tree):
            (tree / "fixture").write_text("late ignored file", encoding="utf-8")
        return actual_git(repo, *args, **kwargs)

    monkeypatch.setattr(cleanup, "git", add_marker_during_move)
    result = cleanup.remove(repo, tree, "session-branch", preview)
    assert result["status"] == "kept"
    assert result["reason"] == "worktree_has_changes_or_extra_files"
    assert (tree / "fixture").read_text(encoding="utf-8") == "late ignored file"
    assert git(repo, "branch", "--list", "session-branch")
