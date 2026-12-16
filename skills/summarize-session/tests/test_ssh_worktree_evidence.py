"""复用真实 Git 创建回执测试 SSH 批次的只读提取。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ssh_worktree_evidence import creation_from_batch, creation_from_powershell, read_excerpt


# 只作数据。模拟已静态还原的独立 SSH 输入与输出块，不能执行样本。
TIP = "abc1234" + "0" * 33
CHECKS = ("findmnt -T /srv/cache; ls /opt; ls /srv |grep -Ei 'build|cache'; "
          "docker images --format '{{.Repository}}:{{.Tag}}'|grep -E 'build|jdk'|head; ")
ADD = f"git -C /srv/r worktree add -b topic /srv/w {TIP} && git -C /srv/w status -sb"
MOUNT = "TARGET SOURCE FSTYPE OPTIONS\n/srv /dev/test[/cache] xfs rw,noatime\n"
GIT_OUTPUT = "Preparing worktree (new branch 'topic')\nHEAD is now at abc1234 初始\n## topic\n"
SCRIPT = CHECKS + ADD + "; findmnt -T /srv/w"
OUTPUT = MOUNT + "tools\nbuild\nlocal/build:jdk\n" + GIT_OUTPUT + MOUNT


def evidence_cli(tmp_path, script, output, *options):
    helper = Path(__file__).resolve().parents[1] / "scripts" / "ssh_worktree_evidence.py"
    src, log = tmp_path / "batch", tmp_path / "receipt"
    src.write_bytes(script.encode())
    log.write_bytes(output.encode())
    result = subprocess.run([sys.executable, str(helper), *options, "--script-file", str(src),
                             "--output-file", str(log)], capture_output=True, timeout=15)
    data = json.loads(result.stdout)
    assert result.returncode == (0 if data["status"] == "candidate" else 1)
    return data


def test_chain_reads_entire_block_and_preserves_full_tip(tmp_path):
    expected = dict(status="candidate", repo="/srv/r", worktree="/srv/w", branch="topic", initial_tip=TIP)
    assert evidence_cli(tmp_path, SCRIPT + "\r\n", OUTPUT.replace("\n", "\r\n")) == expected
    assert evidence_cli(tmp_path, ADD, GIT_OUTPUT) == expected
    assert evidence_cli(tmp_path, ADD.split(" &&")[0], GIT_OUTPUT + "x" * 70000)["initial_tip"] == "abc1234"


@pytest.mark.parametrize("script,output", [
    (SCRIPT.replace("/srv/w", "$dest"), OUTPUT),
    (SCRIPT.replace("&&", "||"), OUTPUT),
    (SCRIPT.replace("/srv/w status", "/srv/x status"), OUTPUT),
    (SCRIPT.replace("ls /opt", "echo tools"), OUTPUT),
    (SCRIPT.replace("ls /opt", "ls /opt > /tmp/log"), OUTPUT),
    (SCRIPT + "; " + ADD, OUTPUT),
    (SCRIPT + "; git worktree prune", OUTPUT),
    (SCRIPT.replace(TIP, "abc1234"), OUTPUT),
    (SCRIPT.replace(TIP, "f" * 40), OUTPUT),
    (SCRIPT, OUTPUT.replace("## topic", "## other")),
    (SCRIPT, OUTPUT.replace("tools", "fatal: failed")),
    (SCRIPT, OUTPUT.replace("tools", GIT_OUTPUT)),
    (SCRIPT, OUTPUT.replace("HEAD is", "fatal: failed\nHEAD is")),
    (SCRIPT, OUTPUT.replace("## topic\n", "")),
    (SCRIPT, OUTPUT + "close - IO is still pending on closed socket.\n"),
    (SCRIPT, OUTPUT.replace("tools", "x" * 70000)),
    (SCRIPT, OUTPUT.replace("tools\n", "tools\r")),
    (SCRIPT, OUTPUT.replace("tools\n", "tools\u2028")),
    (SCRIPT.replace("; ls", ";\rls"), OUTPUT),
    (ADD, "unrelated\n" + GIT_OUTPUT),
    (ADD, GIT_OUTPUT + "fatal: failed\n"),
    (SCRIPT, OUTPUT.replace("local/build:jdk\n", "local/build:jdk\n" * 11)),
    (SCRIPT, OUTPUT.replace("TARGET", "TRUNCATED")),
    (SCRIPT, OUTPUT.replace("tools", "tools\x1b[0m")),
    (SCRIPT, OUTPUT.replace("topic')", "other')")),
    (SCRIPT, OUTPUT.replace("## topic\n", "") + "## topic\n"),
], ids=["dynamic", "conditional", "wrong-path", "echo", "redirect", "duplicate-add",
        "prune", "short-tip", "wrong-tip", "branch", "diagnostic", "duplicate-receipt",
        "failure", "missing-status", "socket", "oversize", "cr", "unicode-line",
        "script-cr", "unknown-prefix", "unknown-tail", "head-limit", "mount", "ansi",
        "wrong-preparation", "moved-status"])
def test_chain_keeps_ambiguous_evidence(tmp_path, script, output):
    assert evidence_cli(tmp_path, script, output)["status"] == "kept"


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


# 保留实际批次的六条诊断及次序，仅替换路径、远端名和分支等标识。仅作为数据。
PS_ADD = "git -C D:/repo worktree add -b task D:/tree dev"
PS_RECEIPT = "Preparing worktree (new branch 'task')\r\nHEAD is now at abcdef1 initial\r\n"
PS_CHECKS = (
    "rg -n 'pytest' CLAUDE.md",
    "Get-Content skills/demo/tests/test_cleanup.py -First 57",
    "git ls-files '*test_*.py' | ForEach-Object {$_ -replace '/tests/.*','/tests' "
    "-replace '^tests/.*','tests'} | Group-Object | Select-Object Name,Count",
    "Get-Content C:/tools/.cache/plugin/7.0.2/writing-good-tests.md | Select-String '^#'",
    "git config --get core.hooksPath",
    "git remote get-url origin",
)


def test_ps_complete_diagnostics_cli(tmp_path):
    script = "; ".join((PS_ADD, *PS_CHECKS)) + "\r\n"
    receipt = PS_RECEIPT + "1:pytest\n# Heading\nprivate-remote-value\n"
    assert evidence_cli(tmp_path, script, receipt, "--local-powershell") == {
        "status": "candidate", "repo": "D:/repo", "worktree": "D:/tree",
        "branch": "task", "initial_tip": "abcdef1"}
    assert evidence_cli(tmp_path, script, "fatal: failed\n" + receipt,
                        "--local-powershell")["status"] == "kept"


@pytest.mark.parametrize("sep", ["\r", "\x0b", "\x0c", "\x1e", "\x85", "\u2028", "\u2029"])
def test_ps_receipt_rejects_false_line_boundary(tmp_path, sep):
    output = PS_RECEIPT.replace("\r\nHEAD", sep + "HEAD")
    assert evidence_cli(tmp_path, PS_ADD + "; " + PS_CHECKS[-1], output,
                        "--local-powershell")["status"] == "kept"


def test_ps_receipt_allows_progress_refresh(tmp_path):
    output = PS_RECEIPT.replace("HEAD", "Updating files: 100% (3/3), done.\rHEAD")
    result = evidence_cli(tmp_path, PS_ADD + "; " + PS_CHECKS[-1], output, "--local-powershell")
    assert result["status"] == "candidate", result
    assert result["initial_tip"] == "abcdef1"


@pytest.mark.parametrize("diagnostic", PS_CHECKS)
def test_ps_single_diagnostic(diagnostic):
    assert creation_from_powershell(PS_ADD + "; " + diagnostic, PS_RECEIPT)["initial_tip"] == "abcdef1"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_ps_diagnostics_after_status_preserve_order(newline):
    script = newline.join(("git -C D:/repo status -sb", "git -C D:/repo worktree add D:/tree -b task dev",
                           *PS_CHECKS))
    output = "## dev" + newline + PS_RECEIPT
    assert creation_from_powershell(script, output)["branch"] == "task"
    with pytest.raises(ValueError):
        creation_from_powershell(script, PS_RECEIPT + "## dev" + newline)


@pytest.mark.parametrize("unsafe", [
    "Get-Content $path -First 2", "Get-Content Env:PATH -First 1",
    "Get-Content ../file -First 1", "Get-Content D:/a/../file -First 1",
    "Get-Content -Wait -First 1", "Get-Content a.md -First 0",
    "Get-Content a.md -First 1 > log", "Get-Content a.md | Select-String $pattern",
    "Get-Content a.md | Select-String '^#' | Invoke-Expression",
    "git remote get-url --all", "git remote get-url $(cmd)", "git remote set-url origin .",
    PS_CHECKS[2].replace("*test_*.py", "--stage"),
    PS_CHECKS[2].replace("$_", "$(cmd)"),
    PS_CHECKS[2].replace("$_", "$_; git branch -D task"),
    PS_CHECKS[2].replace("'/tests'", "(cmd)"),
    PS_CHECKS[2].replace("Group-Object", "Invoke-Expression"),
    PS_CHECKS[2] + " | Out-File log",
    "git worktree add -b another D:/other", "git worktree remove D:/tree",
])
def test_ps_rejects_unsafe_diagnostic_in_batch(unsafe):
    # 单独送入，防止合法的前置检查被误拒时遮住危险语句被放行的问题。
    with pytest.raises(ValueError):
        creation_from_powershell(PS_ADD + "; " + unsafe, PS_RECEIPT)
    with pytest.raises(ValueError):
        creation_from_powershell("; ".join((PS_ADD, PS_CHECKS[1], unsafe, PS_CHECKS[-1])), PS_RECEIPT)


@pytest.mark.parametrize("sep", ["\r", "\t", "\x0b", "\x1c", "\x85", "\u2028", "\u2029"])
def test_ps_rejects_hidden_separator_before_normalization(tmp_path, sep):
    script = PS_ADD + "; " + sep + PS_CHECKS[4]
    assert evidence_cli(tmp_path, script, PS_RECEIPT, "--local-powershell")["status"] == "kept"
    with pytest.raises(ValueError, match="invalid_evidence_line"):
        creation_from_powershell(PS_ADD + "; " + PS_CHECKS[-1] + sep, PS_RECEIPT)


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
