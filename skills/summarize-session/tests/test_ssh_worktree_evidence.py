"""复用真实 Git 创建回执测试 SSH 批次的只读提取。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ssh_worktree_evidence import creation_from_batch, creation_from_powershell, read_excerpt


def test_extract_first_git_stage_from_ssh_batch(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True, timeout=15)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                    "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "initial"],
                   check=True, capture_output=True, timeout=15)
    reply = subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "fix/source", str(tmp_path / "work")],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
    script = "cd /srv/repo\ngit worktree add -b fix/source '/srv/work tree' main\ngit status --short\n"
    result = creation_from_batch(script, reply.stdout + "## main\n")
    assert result == dict(repo="/srv/repo", worktree="/srv/work tree", branch="fix/source",
                          initial_tip=reply.stdout.splitlines()[1].split()[4])


@pytest.mark.parametrize("script,output", [
    ("cd /srv/repo\ngit worktree add -b topic /srv/wt\ntrue", "fatal: branch already exists\n"),
    ("cd /srv/repo\ngit worktree add -b topic /srv/wt\ntrue",
     "Preparing worktree (new branch 'topic')\nfatal: checkout failed\nHEAD is now at abcdef1 initial\n"),
    ("if false; then\ngit -C /srv/repo worktree add -b topic /srv/wt\nfi", ""),
    ("cd /srv/repo\ngit worktree add -b topic $dest", ""),
    ("cd /srv/repo\ngit worktree add -b topic /srv/wt\ngit worktree add -b another /srv/other", ""),
    ("echo spoof\ngit -C /srv/repo worktree add -b topic /srv/wt", ""),
    ("cd /srv/repo\ngit worktree add -b topic /srv/wt",
     "Preparing worktree (new branch 'other')\nHEAD is now at abcdef1 initial\n"),
    ("cd /srv/repo\ngit worktree add -b topic /srv/wt || true", ""),
])
def test_rejects_unattributable_batch(script, output):
    with pytest.raises(ValueError):
        creation_from_batch(script, output)


@pytest.mark.parametrize("second", [
    "git worktree add -b another /srv/other",
    "git 'worktree' add -b another /srv/other",
    "git worktree add -b another /srv/other; git status --short",
    "bash -c 'git worktree add -b another /srv/other'",
    "git worktree " + chr(92) + "\nadd -b another /srv/other",
])
def test_two_creation_stages_stay_blocked_even_with_first_valid_receipt(second):
    batch = "cd /srv/repo\ngit worktree add -b topic /srv/wt\n" + second
    first_receipt = "Preparing worktree (new branch 'topic')\nHEAD is now at abcdef1 initial\n"
    with pytest.raises(ValueError, match="multiple_creation_stages"):
        creation_from_batch(batch, first_receipt)


def test_evidence_reads_only_two_bounded_lines_from_same_output(tmp_path):
    log = tmp_path / "ssh.log"
    receipt = "Preparing worktree (new branch 'topic')\nHEAD is now at abcdef1 initial\n"
    log.write_text(receipt + "x" * 70000, encoding="utf-8")
    assert read_excerpt(log, receipt_only=True) == receipt
    with pytest.raises(ValueError, match="invalid_evidence_excerpt"):
        read_excerpt(log)


@pytest.mark.parametrize("script,header,progress", [
    ("$r='D:/src/repo'\ngit -C $r worktree add -b codex/topic D:/wt/topic dev\nGet-Content \"$r/README.md\"", True, True),
    ("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev\nNew-Item -ItemType Directory D:/wt/topic/docs", False, False),
    ("$ErrorActionPreference='Stop'\n$r = 'D:/src/repo'; $w='D:/wt/topic'\ngit -C $r worktree add -b codex/topic $w dev\n"
     "if($LASTEXITCODE){throw 'worktree failed'}\ngit -C $w merge --ff-only other\n"
     "@'\nlabel = \"don't parse this Python body as PowerShell\"\n'@ | python -", True, False),
])
def test_extract_powershell_creation_from_host_batch(script, header, progress):
    output = ("Warning: truncated output (original token count: 498)\nTotal output lines: 36\n\n"
              if header else "")
    output += "Preparing worktree (new branch 'codex/topic')\n"
    if progress:
        output += "Updating files:  80% (274/340)\rUpdating files: 100% (340/340), done.\n"
    output += "HEAD is now at abcdef1 initial\nUpdating abcdef1..abcdef2\n"
    assert creation_from_powershell(script, output) == dict(
        repo="D:/src/repo", worktree="D:/wt/topic", branch="codex/topic", initial_tip="abcdef1")


@pytest.mark.parametrize("script,first_output", [
    ("$r='D:/src/repo'; $r='D:/src/other'\ngit -C $r worktree add -b codex/topic D:/wt/topic dev", ""),
    ("$r = (Get-Location)\ngit -C $r worktree add -b codex/topic D:/wt/topic dev", ""),
    ("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev\n"
     "git -C D:/src/repo 'worktree' add -b another D:/wt/another", ""),
    ("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev",
     "fatal: invalid reference\n"),
    ("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev",
     "Preparing worktree (new branch 'codex/topic')\nerror: unable to checkout working tree\n"),
])
def test_powershell_refuses_ambiguous_or_failed_creation(script, first_output):
    if not first_output.startswith("Preparing"):
        first_output += "Preparing worktree (new branch 'codex/topic')\n"
    with pytest.raises(ValueError):
        creation_from_powershell(script, first_output + "HEAD is now at abcdef1 initial\n")


def test_powershell_cli_uses_only_original_receipt_prefix(tmp_path):
    script = tmp_path / "batch.ps1"
    output = tmp_path / "receipt.log"
    script.write_text("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev\n", encoding="utf-8")
    output.write_text(
        "Warning: truncated output (original token count: 9000)\nTotal output lines: 300\n\n"
        "Preparing worktree (new branch 'codex/topic')\nUpdating files: 100% (340/340), done.\n"
        "HEAD is now at abcdef1 initial\n" + "x" * 70000, encoding="utf-8")
    helper = Path(__file__).resolve().parents[1] / "scripts" / "ssh_worktree_evidence.py"
    result = subprocess.run(
        [sys.executable, "-B", str(helper), "--local-powershell", "--script-file", str(script),
         "--output-file", str(output)], check=True, capture_output=True, encoding="utf-8", timeout=15)
    assert json.loads(result.stdout) == dict(status="candidate", repo="D:/src/repo", worktree="D:/wt/topic",
                                           branch="codex/topic", initial_tip="abcdef1")


@pytest.mark.parametrize("diagnostic", [
    "$verb='add'; git -C D:/src/repo worktree $verb -b another D:/wt/another",
    "git -C D:/src/repo worktree remove D:/wt/topic",
    "git -C D:/src/repo wor" + chr(96) + "ktree add -b another D:/wt/another",
    "git -C D:/src/repo branch -D codex/topic",
    "git -C D:/src/repo branch --no-color -D codex/topic",
    "@'\ngit worktree remove D:/wt/topic\n'@ | bash",
])
def test_powershell_refuses_later_worktree_lifecycle_changes(diagnostic):
    script = "git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev\n" + diagnostic
    receipt = "Preparing worktree (new branch 'codex/topic')\nHEAD is now at abcdef1 initial\n"
    with pytest.raises(ValueError, match="ambiguous_creation_lifecycle|multiple_creation_stages"):
        creation_from_powershell(script, receipt)


def test_powershell_read_only_diagnostics_keep_windows_root_and_quoted_text():
    script = ("git -C D:/src/repo worktree add -b codex/topic D:/wt/topic dev\n"
              'Get-ChildItem -LiteralPath "D:\\"\nWrite-Output "worktree add completed"')
    receipt = "Preparing worktree (new branch 'codex/topic')\nHEAD is now at abcdef1 initial\n"
    assert creation_from_powershell(script, receipt)["worktree"] == "D:/wt/topic"


@pytest.mark.parametrize("order", ["-b task $w", "$w -b task"])
@pytest.mark.parametrize("status", [True, False])
def test_local_batch_status_and_options(order, status):
    script = "$r='D:/repo'; $w='D:/tree with space'; "
    out = ""
    if status:
        script += 'git -C $r status -sb; '
        out = "## dev...origin/dev [ahead 1]\n M doc.md\n?? AGENTS.md\n"
    script += f"git -C $r worktree add {order} dev; Get-FileHash AGENTS.md; git config --get core.hooksPath"
    out += "Preparing worktree (new branch 'task')\nUpdating files: 100% (20/20), done.\nHEAD is now at abcdef1 ok\n"
    assert creation_from_powershell(script, out) == {
        "repo": "D:/repo", "branch": "task", "worktree": "D:/tree with space", "initial_tip": "abcdef1"}


@pytest.mark.parametrize("prefix,prior,suffix", [
    ("git -C D:/other status -sb; ", "## dev\n", ""),
    ("git -C D:/repo status -sb; ", "## dev\nfatal: failed\n", ""),
    ("git -C D:/repo status -sb; ", "", ""),
    ("", "## dev\n", ""),
    ("$HOME='D:/repo'; ", "", ""),
    ("", "", "; git -C D:/repo worktree remove D:/tree"),
    ("", "", "; git -C D:/repo worktree add -b two D:/else"),
    ("", "", "; Write-Output 'HEAD is now at abcdef1'"),
    ("", "", "; Invoke-Expression $script"),
    ("", "", "; git -C D:/repo branch -D task"),
    ("", "", " | Out-Null"),
    ("", "", "; $w='D:/other'"),
])
def test_reject_mismatched_or_unsafe_stage(prefix, prior, suffix):
    with pytest.raises(ValueError):
        creation_from_powershell(prefix + "git -C D:/repo worktree add D:/tree -b task dev" + suffix,
                                 prior + "Preparing worktree (new branch 'task')\nHEAD is now at abcdef1 ok\n")


def test_reject_smart_quote_boundary():
    with pytest.raises(ValueError):
        creation_from_powershell(
            "git -C D:/repo worktree add D:/tree -b task; "
            "rg -n 'x\u2019; git -C D:/repo worktree remove D:/tree; # ' foo",
            "Preparing worktree (new branch 'task')\nHEAD is now at abc1234 ok")


@pytest.mark.parametrize("path", ["D:/tree(1)", "D:/tree,other", "D:/tree{bad}"])
def test_reject_unquoted_expression_but_accept_literal(path):
    output = "Preparing worktree (new branch 'task')\nHEAD is now at abcdef1 ok\n"
    prefix = "git -C D:/repo worktree add "
    with pytest.raises(ValueError):
        creation_from_powershell(prefix + path + " -b task dev", output)
    assert creation_from_powershell(prefix + "'" + path + "' -b task dev", output)["worktree"] == path


def test_status_with_truncation_and_multiple_diagnostics():
    prefix = "Warning: truncated output (original token count: 1234)\nTotal output lines: 100\n\n"
    status = "## dev\n?? AGENTS.md\n"
    receipt = "Preparing worktree (new branch 'task')\nHEAD is now at abcdef1 ok\n"
    script = "git -C D:/repo status -sb; git -C D:/repo worktree add D:/tree -b task dev"
    for tail in ("git config --get core.hooksPath", "git status -sb"):
        result = creation_from_powershell(script + "; git branch --show-current; " + tail,
                                         prefix + status + receipt)
        assert result["initial_tip"] == "abcdef1"
    for output in (prefix + prefix + status + receipt, status + prefix + receipt,
                   prefix + status + "fatal: error\n" + receipt, prefix + status):
        with pytest.raises(ValueError):
            creation_from_powershell(script, output)
    with pytest.raises(ValueError):
        creation_from_powershell(script + "; git branch --show-current; git branch -D task", status + receipt)
