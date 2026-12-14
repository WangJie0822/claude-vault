"""收尾清理只处理已确认的 Git 工作树，使用临时仓库验证真实删除行为。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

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
    assert preview["status"] == "eligible", preview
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


def test_ssh_preview_and_apply_bind_endpoint(checkout, monkeypatch, capsys):
    repo, tree, *_ = checkout
    seen = []

    def ssh(args, *, input):
        seen.append(args)
        # 在独立解释器执行 SSH stdin；仓库及 Git 操作使用真实夹具。
        return subprocess.run([sys.executable, "-I", "-S", "-"],
                              cwd=repo, timeout=120, input=input, capture_output=True, encoding="utf-8")

    monkeypatch.setattr(cleanup, "run_ssh", ssh)
    preview = remote(checkout, "tester@device.example", capsys)
    assert preview["status"] == "eligible", preview.get("detail", preview)
    assert tree.is_dir()
    assert "StrictHostKeyChecking=yes" in seen[0]
    assert seen[0][-1] == "python3 -I -S -"
    assert str(tree) not in seen[0]
    assert Path(preview["temporary_path"]).parent == tree.parent
    if os.name == "nt":
        assert Path(preview["probe_path"]) == tree.with_name(f'.summary-cleanup-{preview["fingerprint"]}')
    result = remote(checkout, "tester@other.example", capsys, preview["fingerprint"])
    assert result.get("reason") == "preview_changed", result
    assert tree.is_dir()
    result = remote(checkout, "tester@device.example", capsys, preview["fingerprint"])
    assert result["status"] == "removed", result.get("detail", result)
    assert not tree.exists()
    assert git(repo, "branch", "--list", "session-branch") == ""


def remote(checkout, host, capsys, fingerprint=None):
    repo, tree, after, before, tip = checkout
    args = ["--repo", str(repo), "--worktree", str(tree), "--branch", "session-branch",
            "--created-after", str(after), "--created-before", str(before), "--initial-tip", tip,
            f"--ssh-host={host}"]
    if fingerprint is not None:
        args.extend(["--apply", fingerprint])
    exit_code = cleanup.main(args)
    result = json.loads(capsys.readouterr().out)
    assert exit_code == int(result["status"] in ("partial", "unknown"))
    return result


def test_untrusted_destination_is_rejected_before_ssh(checkout, monkeypatch, capsys):
    monkeypatch.setattr(cleanup, "run_ssh", lambda *a, **k: pytest.fail("unexpected SSH"))
    assert remote(checkout, "-oProxyCommand=false", capsys)["reason"] == "invalid_ssh_destination"


@pytest.mark.parametrize("returncode,stdout", [(255, ""), (0, '{"status":"removed"}')])
def test_lost_apply_response_has_unknown_outcome_and_is_not_retried(
    checkout, monkeypatch, capsys, returncode, stdout,
):
    calls = []

    def ssh(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, returncode, stdout, "")

    monkeypatch.setattr(cleanup, "run_ssh", ssh)
    assert remote(checkout, "tester@device.example", capsys, "1" * 64)["status"] == "unknown"
    assert len(calls) == 1


def test_remote_linux_registration_preserves_birthtime_nanoseconds(monkeypatch, tmp_path):
    path = tmp_path / "git worktree registration"
    monkeypatch.setattr(cleanup, "which_no_cwd", lambda name: f"/usr/bin/{name}")

    def stat_command(args, **kwargs):
        assert args == ["/usr/bin/stat", "-c", "%w", "--", str(path)]
        assert kwargs["env"]["TZ"] == "UTC0"
        return subprocess.CompletedProcess(args, 0, "1970-01-01 00:00:01.123456789 +0000\n", "")

    monkeypatch.setattr(cleanup.subprocess, "run", stat_command)
    info = SimpleNamespace(st_ctime_ns=4_000_000_000)
    assert cleanup.registration_birthtime(path, info, "remote") == 1_123_456_789
    assert cleanup.registration_birthtime(path, info, None) == 4_000_000_000


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_ssh_transport_stops_oversized_output(stream):
    cmd = [sys.executable, "-c", f"import sys; sys.{stream}.write('x' * 100000)"]
    with pytest.raises(ValueError, match="ssh_output_limit_exceeded"):
        cleanup.run_ssh(cmd, input="")


def test_preview_reports_ignored_residue_only_for_verified_candidate(checkout):
    repo, tree, after, before, tip = checkout
    (repo / ".git" / "info" / "exclude").write_text("target/\n", encoding="utf-8")
    output = tree / "target"
    output.mkdir()
    (output / "classes").write_text("generated", encoding="utf-8")
    result = run(checkout, "--expected-base", "base")
    assert result["status"] == "kept"
    assert result["reason"] == "ignored_worktree_entries"
    assert result["ignored_paths"] == ["target/"]
    assert "fingerprint" not in result
    assert run((repo, tree, after, before, "0000000"))["reason"] == "creation_evidence_mismatch"
    assert run(checkout, "--expected-base", "other")["reason"] == "unexpected_primary_branch"
    output.rename(tree.parent / "archived-target")
    preview = run(checkout, "--expected-base", "base")
    assert preview["status"] == "eligible"
    result = run(checkout, "--expected-base", "base", "--apply", preview["fingerprint"])
    assert result["status"] == "removed"
    assert (tree.parent / "archived-target" / "classes").is_file()


def test_ignored_report_stays_within_ssh_payload_budget():
    error = cleanup.IgnoredEntries(["中" * 140 + str(i) for i in range(1000)])
    assert error.count == 1000
    assert 0 < len(error.paths) < error.count
    assert len(json.dumps(error.paths)) <= 16 * 1024
