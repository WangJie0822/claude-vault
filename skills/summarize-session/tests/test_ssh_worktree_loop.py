"""只用隔离记录和临时 Git 仓库，禁止执行记录中的脚本。"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import cleanup_session_worktree as cleanup


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ssh_worktree_loop.py"


def sample(integration=False):
    names = ["alpha", "beta"] if integration else ["alpha", "beta", "gamma", "delta"]
    branch = "topic/integrate" if integration else "topic/dev"
    path = "$PWD/integrate-$n" if integration else "/trees/$n"
    base = "" if integration else 'b=main; if [ "$n" = delta ];then b=master;fi; '
    start = "main" if integration else '"$b"'
    suffix = ('git -C "$w" merge --no-ff topic/dev -m "合入变更" |head -8;'
              'git -C "$w" status -sb;' if integration else 'git -C "$w" var GIT_AUTHOR_IDENT || true;')
    script = (f'set -e; for n in {" ".join(names)};do p=/repos/$n; w={path}; {base}'
              f'git -C "$p" worktree add -b {branch} "$w" {start};'
              'git -C "$w" rev-parse --show-toplevel;cmp "$p/AGENTS.md" "$w/AGENTS.md";'
              f'git -C "$w" status -sb; {suffix} done')
    if integration:
        script = "cd /trees || exit 1; " + script
    output = ""
    for i, name in enumerate(names):
        tree = "/trees/" + ("integrate-" if integration else "") + name
        output += (f"Preparing worktree (new branch '{branch}')\nHEAD is now at abcdef{i} init\n"
                   f"{tree}\n## {branch}\n")
        if integration:
            output += f"Merge made by the 'ort' strategy.\n## {branch}\n"
        else:
            output += "Test <test@example.invalid> 1700000000 +0000\n"
    identity = dict(session="primary", call="call1", inner="ssh1", host="tester@device.example", port=22)
    return dict(call={**identity, "start_ns": 1700000000001000000, "script": script},
                result={**identity, "end_ns": 1700000003001000000, "output": output, "terminal": True})


def cli(tmp_path, record):
    path = tmp_path / "pair.json"
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf8")
    proc = subprocess.run([sys.executable, str(SCRIPT), "--record", str(path)], timeout=30,
                          capture_output=True, encoding="utf8")
    assert proc.stdout, proc.stderr
    result = json.loads(proc.stdout)
    assert proc.returncode == int(result["status"] == "kept")
    return result


@pytest.mark.parametrize("integration", [False, True])
def test_complete_loop(tmp_path, integration):
    data = sample(integration)
    result = cli(tmp_path, data)
    assert result["status"] == "candidates", result
    names = ["alpha", "beta"] if integration else ["alpha", "beta", "gamma", "delta"]
    assert len(result["items"]) == len(names)
    for i, name in enumerate(names):
        item = result["items"][i]
        assert item["repo"] == "/repos/" + name
        assert item["worktree"] == "/trees/" + ("integrate-" if integration else "") + name
        assert item["expected_base"] == ("master" if name == "delta" else "main")
        assert item["initial_tip"] == f"abcdef{i}"
        assert item["branch"] == ("topic/integrate" if integration else "topic/dev")
        assert (item["ssh_host"], item["ssh_port"]) == ("tester@device.example", 22)
        assert item["created_after"] == data["call"]["start_ns"]
        assert item["created_before"] == data["result"]["end_ns"]


@pytest.mark.parametrize("key,value", [
    ("session", "side"), ("call", "other"), ("inner", "second"), ("host", "other@device"),
    ("port", 23), ("terminal", False), ("end_ns", 1700000003000000000), ("end_ns", 123),
])
def test_unpaired(tmp_path, key, value):
    data = sample()
    data["result"][key] = value
    assert cli(tmp_path, data)["status"] == "kept"


@pytest.mark.parametrize("field,old,new", [
    ("script", "alpha beta", "alpha alpha"), ("script", "cd /trees || exit 1; ", ""),
    ("script", "p=/repos/$n", "p=$(pwd)/$n"), ("script", '"$w"', "'$w'"),
    ("script", "done", "done;git worktree remove /trees/alpha"),
    ("script", "/repos/", "/repos/../"), ("script", "set -e", "set +e"),
    ("output", "abcdef1", "…2 tokens truncated…"), ("output", "## topic/integrate", "## other"),
    ("output", "/trees/integrate-beta", "/trees/integrate-alpha"),
    ("output", "HEAD is", "fatal: failed\nHEAD is"), ("output", "Preparing", "Preparing\nPreparing"),
])
def test_reject_entire_ambiguous_batch(tmp_path, field, old, new):
    data = sample(True)
    part = data["call" if field == "script" else "result"]
    assert old in part[field]
    part[field] = part[field].replace(old, new)
    assert cli(tmp_path, data)["status"] == "kept"


def test_no_remote_birth_time(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup, "which_no_cwd", lambda _: None)
    with pytest.raises(ValueError, match="registration_birthtime_unavailable"):
        cleanup.registration_birthtime(tmp_path, SimpleNamespace(st_ctime_ns=123), "ssh")



def test_diagnostics_after_created_items(tmp_path):
    data = sample()
    data["result"]["output"] += "/mount  /dev/disk1\n"
    assert len(cli(tmp_path, data)["items"]) == 4
    data["result"]["output"] += "/other/tree\n"
    assert cli(tmp_path, data)["status"] == "kept"


def test_truncated_merge_does_not_supply_receipts(tmp_path):
    data = sample(True)
    data["result"]["output"] = (
        "Warning: truncated output (original token count: 452)\nTotal output lines: 36\n\n"
        + data["result"]["output"].replace("strategy.\n## topic/integrate\n",
            "strategy.\n## topic/integrate\nM  src/…68 tokens truncated…file\n", 1))
    assert len(cli(tmp_path, data)["items"]) == 2
    data["result"]["output"] = data["result"]["output"].replace("/trees/integrate-beta", "…")
    assert cli(tmp_path, data)["status"] == "kept"


def test_real_batch_preview_and_confirm_one(tmp_path, monkeypatch, capsys):
    """用真实 Git 产生回执；仅在隔离传输层把 POSIX 根映射到临时目录。"""
    import time

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.invalid")
    names = ["alpha", "beta"]
    for name in names:
        repo = tmp_path / "repos" / name
        repo.mkdir(parents=True)
        cleanup.git(repo, "init", "-b", "main")
        cleanup.git(repo, "commit", "--allow-empty", "-m", "initial")
    data = sample()
    data["call"]["script"] = (
        'set -e; for n in alpha beta; do p=/repos/$n; w=/trees/$n; '
        'git -C "$p" worktree add -b topic/dev "$w" main; '
        'git -C "$w" rev-parse --show-toplevel; git -C "$w" status -sb; done')
    # 隔离设备用可控时钟模拟可读取的高精度出生时间。设备缺失该能力另有保留用例。
    registrations = {}
    births = {}

    def recorded_birth(admin, info, ssh_scope):
        return births[(info.st_dev, info.st_ino)]

    monkeypatch.setattr(cleanup, "registration_birthtime", recorded_birth)
    output = ""
    data["call"]["start_ns"] = time.time_ns()
    for name in names:
        repo, tree = tmp_path / "repos" / name, tmp_path / "trees" / name
        result = subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "topic/dev",
                                 str(tree), "main"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf8", timeout=30, check=True)
        admin = Path(cleanup.git(tree, "rev-parse", "--absolute-git-dir").stdout.strip())
        stat = admin.stat()
        key = stat.st_dev, stat.st_ino
        births[key] = time.time_ns()
        registrations["/trees/" + name] = [*key, births[key]]
        path = cleanup.git(tree, "rev-parse", "--show-toplevel").stdout.strip()
        output += result.stdout + "/" + Path(path).relative_to(tmp_path).as_posix() + "\n"
        output += cleanup.git(tree, "status", "-sb").stdout
    data["result"].update(output=output, end_ns=time.time_ns())
    items = cli(tmp_path, data)["items"]
    assert len(items) == 2

    def preview(item, fingerprint=None):
        args = []
        for key in ("repo", "worktree", "branch", "expected_base", "initial_tip",
                    "created_after", "created_before"):
            value = item[key]
            if key in ("repo", "worktree"):
                value = tmp_path / value.lstrip("/")
                assert tmp_path in value.resolve().parents
            args.extend(["--" + key.replace("_", "-"), str(value)])
        if fingerprint:
            args.extend(["--apply", fingerprint])
        cleanup.main(args, ssh_scope=item["ssh_host"] + ":" + str(item["ssh_port"]))
        return json.loads(capsys.readouterr().out)

    # 选第二项走删除，第一项的文件系统出生时间在 Linux 上可早于调用起点。
    other, target = items
    assert preview(dict(target, initial_tip="not-a-tip"))["reason"] == "creation_evidence_mismatch"
    assert preview(dict(target, expected_base="master"))["reason"] == "unexpected_primary_branch"
    previewed = preview(target)
    assert previewed["status"] == "eligible", previewed
    original = registrations[target["worktree"]]
    assert previewed["registration"] == original
    # 同一调用窗口里出现新的登记，旧指纹必须拒绝，即便路径、分支与初始 SHA 未变。
    key = tuple(original[:2])
    births[key] += 1
    replacement = preview(target)
    assert replacement["status"] == "eligible"
    assert replacement["registration"] != original
    assert preview(target, previewed["fingerprint"])["reason"] == "preview_changed"
    births[key] = original[2]
    assert preview(other, previewed["fingerprint"])["status"] == "kept"
    assert preview(target, "0" * 64)["reason"] == "preview_changed"
    assert preview(target, previewed["fingerprint"])["status"] == "removed"
    assert not (tmp_path / "trees/beta").exists()
    assert not cleanup.git(tmp_path / "repos/beta", "branch", "--list", "topic/dev").stdout
    assert (tmp_path / "trees/alpha").exists()
    assert cleanup.git(tmp_path / "repos/alpha", "branch", "--list", "topic/dev").stdout


def test_registration_without_subsecond_precision_kept(tmp_path):
    with pytest.raises(ValueError, match="registration_birthtime_unavailable"):
        cleanup.registration_birthtime(tmp_path, SimpleNamespace(st_birthtime_ns=1700000000000000000), "ssh")


def test_loop_skill_dispatch():
    root = SCRIPT.parents[1]
    entry = (root / "SKILL.md").read_text(encoding="utf8")
    guide = (root / "references/ssh-worktree-cleanup.md").read_text(encoding="utf8")
    assert "ssh_worktree_loop.py --record" in entry and "ssh_worktree_loop.py --record" in guide
    assert "仅有整批时间和当前登记时保留" in guide
    assert "单独确认" in entry and "--apply <该项预览返回的 fingerprint>" in entry


def test_reject_unrelated_truncation(tmp_path):
    data = sample()
    data["result"]["output"] += "…12 tokens truncated…\n"
    assert cli(tmp_path, data)["status"] == "kept"


@pytest.mark.parametrize("integration", [True, False])
@pytest.mark.parametrize("extra", [
    "header", "duplicate", "Deleted branch topic/dev (was abcdef0).",
    "fatal: unable to read worktree registration", "arbitrary diagnostic",
])
def test_unattributed_tail_or_truncation(integration, extra):
    from ssh_worktree_loop import extract

    data = sample(integration)
    if extra == "header":
        data["result"]["output"] = (
            "Warning: truncated output (original token count: 452)\nTotal output lines: 36\n\n"
            + data["result"]["output"])
    else:
        if extra == "duplicate":
            extra = "## topic/" + ("integrate" if integration else "dev")
        data["result"]["output"] += extra + "\n"
    with pytest.raises(ValueError):
        extract(data)
