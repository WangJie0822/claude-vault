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


def ignored_fixture(checkout):
    repo, tree, *_ = checkout
    (repo / ".git/info/exclude").write_text("generated/\n", encoding="utf8")
    sub = tree / "generated" / "nested"
    sub.mkdir(parents=True)
    marker = sub / "报告.md"
    marker.write_bytes(b"alpha")
    return marker


def test_included_ignored_snapshot_and_delete(checkout):
    marker = ignored_fixture(checkout)
    preview = run(checkout, "--include-ignored")
    assert preview["status"] == "eligible"
    assert preview["ignored"]["paths"] == ["generated/"]
    assert preview["ignored"]["files"] == 1 and preview["ignored"]["bytes"] == 5
    assert marker.read_bytes() == b"alpha"
    assert run(checkout, "--apply", preview["fingerprint"])["status"] == "kept"
    marker.write_bytes(b"omega")
    assert run(checkout, "--include-ignored", "--apply", preview["fingerprint"])["reason"] == "preview_changed"
    preview = run(checkout, "--include-ignored")
    result = run(checkout, "--include-ignored", "--apply", preview["fingerprint"])
    assert result["status"] == "removed"
    assert not checkout[1].exists()
    assert not git(checkout[0], "branch", "--list", "session-branch")


def test_ignored_with_untracked_is_kept(checkout):
    marker = ignored_fixture(checkout)
    (checkout[1] / "user.txt").write_bytes(b"keep")
    assert run(checkout, "--include-ignored")["status"] == "kept"
    assert marker.exists()


@pytest.mark.parametrize("mutation", ["rewrite", "extra", "link"])
def test_ignored_changes_during_move(checkout, monkeypatch, mutation):
    repo, tree, after, before, tip = checkout
    marker = ignored_fixture(checkout)
    sentinel = repo.parent / "outside"
    sentinel.write_bytes(b"outside")
    if mutation == "link":
        try:
            (marker.parent / "link").symlink_to(marker)
        except OSError as exc:
            pytest.skip(str(exc))
    preview = cleanup.inspect(repo, tree, "session-branch", after, before, tip, include_ignored=True)
    original = cleanup.git

    def change(repo, *args, **kwargs):
        result = original(repo, *args, **kwargs)
        if args[:2] == ("worktree", "move") and args[-2] == str(tree):
            moved = Path(args[-1]) / marker.relative_to(tree)
            if mutation == "link":
                link = moved.parent / "link"
                link.unlink()
                link.symlink_to(sentinel)
            else:
                (moved if mutation == "rewrite" else moved.parent / "extra").write_bytes(b"omega")
        return result

    monkeypatch.setattr(cleanup, "git", change)
    assert cleanup.remove(repo, tree, "session-branch", preview)["status"] == "kept"
    assert marker.exists() and sentinel.read_bytes() == b"outside"
    assert git(repo, "branch", "--list", "session-branch")


def test_remote_include_ignored(checkout, monkeypatch, capsys):
    repo, tree, after, before, tip = checkout
    marker = ignored_fixture(checkout)

    def transport(command, *, input):
        return subprocess.run([sys.executable, "-I", "-S", "-"], input=input, cwd=repo,
                              timeout=120, capture_output=True, encoding="utf8")

    monkeypatch.setattr(cleanup, "run_ssh", transport)
    args = ["--repo", str(repo), "--worktree", str(tree), "--branch", "session-branch",
            "--created-after", str(after), "--created-before", str(before), "--initial-tip", tip,
            "--ssh-host", "tester@device.example", "--include-ignored"]
    assert cleanup.main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "eligible", preview
    assert preview["ignored"]["files"] == 1 and marker.is_file()
    assert cleanup.main(args + ["--apply", preview["fingerprint"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "removed"
    assert not tree.exists()


def test_mountinfo_rejects_same_device_mount():
    from _ignored_tree import check_mount_table
    root = Path("/sandbox/test here")
    line = r"45 34 8:1 /source /sandbox/test\040here/cache rw - ext4 /dev/sda rw"
    with pytest.raises(ValueError, match="mount"):
        check_mount_table(root, [line])
    check_mount_table(root, [line.replace("here/cache", "here-other/cache")])
    with pytest.raises(ValueError, match="mount"):
        check_mount_table(root, [])


def test_included_local_uses_birthtime_after_commit(checkout, monkeypatch):
    repo, tree, after, before, tip = checkout
    git(tree, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "after creation")
    git(repo, "merge", "--ff-only", "session-branch")
    # 合成 Linux stat 输出，与当前元数据变更时间分离。
    from datetime import datetime, timezone
    stamp = (after + before) // 2
    text = datetime.fromtimestamp(stamp // 10**9, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    command = cleanup.subprocess.run

    def simulated_stat(args, **kwargs):
        if args[0] == "fixture-stat":
            return subprocess.CompletedProcess(args, 0, f"{text}.{stamp % 10**9:09d} +0000\n", "")
        return command(args, **kwargs)

    monkeypatch.setattr(cleanup.subprocess, "run", simulated_stat)
    original = cleanup.which_no_cwd
    monkeypatch.setattr(cleanup, "which_no_cwd", lambda n: "fixture-stat" if n == "stat" else original(n))
    actual_birth = cleanup.registration_birthtime
    def linux_birth(admin, info, scope, **kw):
        return actual_birth(admin, SimpleNamespace(st_ctime_ns=before + 1), scope, **kw)
    monkeypatch.setattr(cleanup, "registration_birthtime", linux_birth)
    result = cleanup.inspect(repo, tree, "session-branch", after, before, tip, include_ignored=True)
    assert result["registration"][2] == stamp


def test_include_ignored_invalid_remote_preview(checkout, monkeypatch):
    repo, tree, after, before, tip = checkout
    data = cleanup.inspect(repo, tree, "session-branch", after, before, tip, "scope")
    data.update(status="eligible", temporary_path=str(tree.parent / "stage"))
    monkeypatch.setattr(cleanup, "which_no_cwd", lambda _: "fixture-ssh")
    monkeypatch.setattr(cleanup, "run_ssh", lambda *a, **kw:
                        subprocess.CompletedProcess([], 0, json.dumps(data), ""))
    result = cleanup.remote_cleanup("tester@device.example", 22, ["--include-ignored"], None)
    assert result["reason"] == "ssh_result_unverified"


def test_manifest_includes_all_entries_and_blocks_oversize(tmp_path):
    from _ignored_tree import ignored_snapshot
    names = [f"item-{i}" for i in range(105)]
    for name in names:
        (tmp_path / name).write_bytes(b"first")
    first = ignored_snapshot(tmp_path, names)
    assert first["count"] == 105 and first["paths"] == names
    (tmp_path / names[-1]).write_bytes(b"other")
    assert ignored_snapshot(tmp_path, names)["digest"] != first["digest"]
    with pytest.raises(ValueError, match="ignored_manifest_too_large"):
        ignored_snapshot(tmp_path, ["中" * 140 + str(i) for i in range(1000)])


def test_cleanup_skill_includes_ignored_without_archive():
    skill = SCRIPT.parents[1]
    guide = (skill / "references/ssh-worktree-cleanup.md").read_text(encoding="utf8")
    assert "--include-ignored" in (skill / "SKILL.md").read_text(encoding="utf8")
    assert "--include-ignored" in guide and "不备份、不归档" in guide
    assert "唯一归档目录" not in guide


def test_content_snapshot_even_if_same_metadata(tmp_path):
    from _ignored_tree import ignored_snapshot
    path = tmp_path / "cache"
    path.write_bytes(b"first")
    before = path.stat()
    snap = ignored_snapshot(tmp_path, ["cache"])
    path.write_bytes(b"other")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert ignored_snapshot(tmp_path, ["cache"])["digest"] != snap["digest"]


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 真实创建回执")
@pytest.mark.parametrize("diagnostics", [False, True], ids=["status", "diagnostics"])
def test_real_powershell_to_ignore_removal(tmp_path, monkeypatch, diagnostics):
    import shutil

    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("LC_ALL", "C")
    repo, tree = tmp_path / "repo", tmp_path / "linked tree"
    repo.mkdir()
    git(repo, "init", "-b", "dev")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "base")
    (repo / "AGENTS.md").write_bytes(b"root")
    (repo / ".git/info/exclude").write_text("ignored/\n", encoding="utf8")
    quoted = str(repo).replace("'", "''")
    target = str(tree).replace("'", "''")
    script = (f"git -C '{quoted}' status -sb; git -C '{quoted}' worktree add '{target}' "
              "-b test/topic dev; Get-FileHash AGENTS.md")
    if diagnostics:
        # 在隔离仓执行固定诊断，不读取历史脚本，也不连接远端。
        git(repo, "remote", "add", "sample", ".")
        git(repo, "config", "core.hooksPath", ".git/hooks")
        (repo / "test_demo.py").write_bytes(b"# example\n")
        git(repo, "add", "test_demo.py")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-m", "fixture")
        script = (f"git -C '{quoted}' worktree add -b test/topic '{target}' dev; "
                  "Get-Content AGENTS.md -First 57; "
                  "git ls-files '*test_*.py' | ForEach-Object {$_ -replace '/tests/.*','/tests' "
                  "-replace '^tests/.*','tests'} | Group-Object | Select-Object Name,Count; "
                  "Get-Content test_demo.py | Select-String '^#'; "
                  "git config --get core.hooksPath; git remote get-url sample")
    after = time.time_ns()
    output = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], cwd=repo,
                            check=True, timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    before = time.time_ns()
    if diagnostics:
        # PowerShell 会按先到的 Name/Count 表格渲染后面的匹配对象，不能依赖其正文可见。
        for marker in (b"root", b"test_demo.py", b".git/hooks", b"\n.\n"):
            assert marker in output.stdout.replace(b"\r\n", b"\n"), output.stdout
    source, receipt = tmp_path / "batch.ps1", tmp_path / "output.txt"
    source.write_bytes(script.encode())
    receipt.write_bytes(output.stdout)
    evidence = SCRIPT.with_name("ssh_worktree_evidence.py")
    candidate = json.loads(subprocess.run(
        [sys.executable, str(evidence), "--local-powershell", "--script-file", str(source),
         "--output-file", str(receipt)], cwd=repo, capture_output=True, timeout=30).stdout)
    assert candidate["status"] == "candidate", candidate
    assert Path(candidate["worktree"]) == tree and Path(candidate["repo"]) == repo
    folder = tree / "ignored"
    folder.mkdir()
    git(folder, "init", "-b", "main")
    (folder / "report").write_bytes(b"test")
    args = ["--repo", candidate["repo"], "--worktree", candidate["worktree"],
            "--branch", candidate["branch"], "--initial-tip", candidate["initial_tip"],
            "--created-after", str(after), "--created-before", str(before),
            "--expected-base", "dev", "--include-ignored"]

    def invoke(*extra):
        return json.loads(subprocess.run([sys.executable, str(SCRIPT), *args, *extra],
                          cwd=repo, capture_output=True, check=True, encoding="utf8", timeout=120).stdout)

    preview = invoke()
    assert preview["status"] == "eligible" and preview["ignored"]["nested_git"] == 1
    assert invoke("--apply", "0" * 64)["reason"] == "preview_changed"
    assert tree.is_dir()
    assert invoke("--apply", preview["fingerprint"])["status"] == "removed"
    assert not tree.exists() and not git(repo, "branch", "--list", "test/topic")
    assert (repo / "AGENTS.md").read_bytes() == b"root"


def test_new_ignored_root_after_status(checkout, monkeypatch):
    repo, tree, after, before, tip = checkout
    marker = ignored_fixture(checkout)
    (repo / ".git/info/exclude").write_text("generated/\nlate.bin\n", encoding="utf8")
    preview = cleanup.inspect(repo, tree, "session-branch", after, before, tip, include_ignored=True)
    original = cleanup.git

    def after_status(cwd, *args, **kwargs):
        result = original(cwd, *args, **kwargs)
        if args[0] == "status" and cwd != tree:
            (cwd / "late.bin").write_bytes(b"do not remove")
        return result

    monkeypatch.setattr(cleanup, "git", after_status)
    result = cleanup.remove(repo, tree, "session-branch", preview)
    assert result["status"] == "kept"
    assert (tree / "late.bin").read_bytes() == b"do not remove"
    assert marker.is_file() and git(repo, "branch", "--list", "session-branch")


def test_ignored_bare_repository_not_silently_removed(checkout):
    marker = ignored_fixture(checkout)
    bare = marker.parent / "mirror.git"
    git(marker.parent, "init", "--bare", str(bare))
    result = run(checkout, "--include-ignored")
    assert result["status"] == "kept" and result["reason"] == "ignored_git_repository"
    assert (bare / "HEAD").is_file()
