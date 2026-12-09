"""正文分页和结构覆盖契约；用真实 JSONL 入口验证，所有 HOME 均隔离。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import scan_sessions

SCRIPT = Path(scan_sessions.__file__)


def _source(tmp_path, runtime="claude"):
    # 短确认、消息末尾决定和后续新主题都必须保留；含宽字符与原始空白。
    messages = [{"role": "user", "text": "第一主题" + "中🙂" * 900 + "\n末尾决定：保留配置\n"},
                {"role": "user", "text": "ok"},
                {"role": "assistant", "text": "  已执行\n"},
                {"role": "user", "text": "后续主题：黄色按钮"}]
    home = tmp_path / runtime
    sid = "session-coverage"
    if runtime == "claude":
        path = home / "projects" / "proj" / (sid + ".jsonl")
        rows = [{"type": m["role"], "sessionId": sid, "cwd": str(tmp_path),
                 "timestamp": "2026-11-18T01:00:00Z",
                 "message": {"role": m["role"], "content": m["text"]}} for m in messages]
    else:
        path = home / "sessions" / ("rollout-" + sid + ".jsonl")
        rows = [{"type": "session_meta", "payload": {"id": sid, "cwd": str(tmp_path),
                 "source": "cli", "originator": "codex_cli_rs"}}]
        rows += [{"type": "response_item", "timestamp": "2026-11-18T01:00:00Z",
                  "payload": {"type": "message", "role": m["role"],
                  "content": [{"type": "input_text" if m["role"] == "user" else "output_text",
                               "text": m["text"]}]}} for m in messages]
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return home, sid, path, messages


def _cli(tmp_path, runtime, home, sid, *extra):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONUTF8="1")
    return subprocess.run([sys.executable, "-B", str(SCRIPT), "--runtime", runtime,
                           "--" + runtime + "-dir", str(home), "--manifest", str(tmp_path / "manifest.json"),
                           "--session", sid, *extra], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)


def _entry(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)["sessions"][0]


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_large_budget_preserves_long_messages_short_answers_and_whitespace(tmp_path, runtime):
    home, sid, path, messages = _source(tmp_path, runtime)
    out = _entry(_cli(tmp_path, runtime, home, sid, "--max-chars", "20000"))
    assert [{"role": m["role"], "text": m["text"]} for m in out["conversation"]] == messages
    assert out["page"]["truncated"] is False
    assert out["page"]["next_offset"] is None


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_cli_pages_reconstruct_exact_source_and_reach_later_topics(tmp_path, runtime):
    home, sid, _, messages = _source(tmp_path, runtime)
    rebuilt = ["" for m in messages]
    offset = 0
    digest = None
    for _ in range(100):
        out = _entry(_cli(tmp_path, runtime, home, sid, "--max-chars", "71", "--offset", str(offset)))
        page = out["page"]
        assert page["start_offset"] == offset
        assert page["returned_chars"] == sum(len(m["text"]) for m in out["conversation"]) <= 71
        if digest is None:
            digest = page["source_digest"]
        assert page["source_digest"] == digest
        for fragment in out["conversation"]:
            i = fragment["message_index"]
            assert fragment["message_offset"] == len(rebuilt[i])
            assert fragment["message_chars"] == len(messages[i]["text"])
            rebuilt[i] += fragment["text"]
        if page["next_offset"] is None:
            assert page["truncated"] is False
            break
        assert page["truncated"] is True
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    else:
        pytest.fail("pagination did not terminate")
    assert rebuilt == [m["text"] for m in messages]


@pytest.mark.parametrize("budget,offset", [(0, 0), (-1, 0), (20, -1), (20, 999999)])
def test_invalid_page_arguments_fail_without_marking(tmp_path, budget, offset):
    home, sid, _, _ = _source(tmp_path)
    r = _cli(tmp_path, "claude", home, sid, "--max-chars", str(budget), "--offset", str(offset))
    assert r.returncode != 0
    assert not (tmp_path / "manifest.json").exists()


def _ledger(messages, digest, runtime="claude"):
    return {"source_digest": digest, "runtime": runtime, "session_id": "session-coverage", "topics": [
        {"title": "完整主题", "message_indices": list(range(len(messages))),
         "disposition": "recorded", "target": "notes/result.md#结论"}]}


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_coverage_checks_all_source_messages_even_with_small_page(tmp_path, runtime):
    home, sid, _, messages = _source(tmp_path, runtime)
    out = _entry(_cli(tmp_path, runtime, home, sid, "--max-chars", "100"))
    ledger = _ledger(messages, out["page"]["source_digest"], runtime)
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    checked = _entry(_cli(tmp_path, runtime, home, sid, "--max-chars", "100", "--coverage-file", str(file)))
    assert checked["coverage"]["status"] == "complete"
    assert checked["coverage"]["covered_messages"] == len(messages)
    assert checked["page"]["truncated"] is True


@pytest.mark.parametrize("change", ["missing", "duplicate", "stale", "out_of_range", "bool_index",
                                    "no_target", "no_reason", "unknown_disposition", "empty"])
def test_bad_coverage_is_rejected(tmp_path, change):
    home, sid, _, messages = _source(tmp_path)
    first = _entry(_cli(tmp_path, "claude", home, sid))
    ledger = _ledger(messages, first["page"]["source_digest"])
    topic = ledger["topics"][0]
    if change == "missing": topic["message_indices"].pop()
    elif change == "duplicate": topic["message_indices"].append(0)
    elif change == "stale": ledger["source_digest"] = "0" * 64
    elif change == "out_of_range": topic["message_indices"].append(len(messages))
    elif change == "bool_index": topic["message_indices"][0] = False
    elif change == "no_target": topic.pop("target")
    elif change == "no_reason": topic.update(disposition="skip", reason=" ")
    elif change == "unknown_disposition": topic["disposition"] = "done"
    elif change == "empty": ledger["topics"] = []
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    r = _cli(tmp_path, "claude", home, sid, "--coverage-file", str(file), "--mark", sid)
    assert r.returncode != 0, r.stdout
    assert not (tmp_path / "manifest.json").exists()


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_coverage_gates_mark_and_source_growth_invalidates_ledger(tmp_path, runtime):
    home, sid, path, messages = _source(tmp_path, runtime)
    first = _entry(_cli(tmp_path, runtime, home, sid))
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(_ledger(messages, first["page"]["source_digest"], runtime)), encoding="utf-8")
    r = _cli(tmp_path, runtime, home, sid, "--coverage-file", str(file), "--mark", sid)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(r.stdout)["coverage"]["status"] == "complete"
    before = (tmp_path / "manifest.json").read_bytes()
    # 改真实来源正文，保持角色、条数不变，不能只靠计数发现过期。
    path.write_text(path.read_text(encoding="utf-8").replace("黄色按钮", "绿色按钮"), encoding="utf-8")
    r = _cli(tmp_path, runtime, home, sid, "--coverage-file", str(file), "--mark", sid)
    assert r.returncode != 0
    assert (tmp_path / "manifest.json").read_bytes() == before


def test_legacy_fallback_keeps_long_and_short_messages(tmp_path, monkeypatch):
    _, _, path, messages = _source(tmp_path)
    monkeypatch.setattr(scan_sessions, "read_session", None)
    out = scan_sessions.parse_session(str(path), 20000)
    assert [{"role": m["role"], "text": m["text"]} for m in out["messages"]] == messages
    assert out["page"]["truncated"] is False


def test_page_exact_end_and_empty_source(tmp_path):
    _, _, path, messages = _source(tmp_path)
    out = scan_sessions.parse_session(str(path), sum(len(m["text"]) for m in messages))
    assert out["page"]["next_offset"] is None
    end = scan_sessions.parse_session(str(path), 1, offset=out["page"]["total_chars"])
    assert end["messages"] == []
    path.write_text("", encoding="utf-8")
    empty = scan_sessions.parse_session(str(path), 1)
    assert empty["messages"] == []
    assert empty["page"]["total_chars"] == 0


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_frozen_cutoff_survives_summary_progress_but_detects_old_edits(tmp_path, runtime):
    home, sid, path, messages = _source(tmp_path, runtime)
    cutoff = "2026-11-18T02:00:00Z"
    first = _entry(_cli(tmp_path, runtime, home, sid, "--before", cutoff))
    ledger = _ledger(messages, first["page"]["source_digest"], runtime)
    ledger["before"] = cutoff
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    if runtime == "codex":
        row = {"type": "response_item", "timestamp": "2026-11-18T03:00:00Z", "payload": {
            "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "总结进行中"}]}}
    else:
        row = {"type": "assistant", "timestamp": "2026-11-18T03:00:00Z", "sessionId": sid,
               "message": {"role": "assistant", "content": "总结进行中"}}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    after = _entry(_cli(tmp_path, runtime, home, sid, "--before", cutoff, "--offset", "1"))
    assert after["page"]["source_digest"] == first["page"]["source_digest"]
    assert after["total_messages"] == len(messages)
    marked = _cli(tmp_path, runtime, home, sid, "--coverage-file", str(file), "--mark", sid)
    assert marked.returncode == 0, marked.stdout + marked.stderr
    assert json.loads(marked.stdout)["coverage"]["before"] == cutoff
    path.write_text(path.read_text(encoding="utf-8").replace("保留配置", "删除配置"), encoding="utf-8")
    rejected = _cli(tmp_path, runtime, home, sid, "--coverage-file", str(file), "--mark", sid)
    assert rejected.returncode != 0


def test_many_short_messages_are_bounded_and_overlap_across_topics_is_valid(tmp_path):
    home, sid, path, _ = _source(tmp_path)
    row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    row["message"]["content"] = "好"
    path.write_text((json.dumps(row) + "\n") * 150, encoding="utf-8")
    first_result = _cli(tmp_path, "claude", home, sid, "--max-chars", "4000")
    first = _entry(first_result)
    assert len(first["conversation"]) == 100
    assert len(first_result.stdout) < 30000
    assert first["page"]["next_offset"] == 100
    last = _entry(_cli(tmp_path, "claude", home, sid, "--offset", "100"))
    assert len(last["conversation"]) == 50
    assert last["page"]["next_offset"] is None
    ledger = _ledger([None] * 150, first["page"]["source_digest"])
    ledger["topics"].append({"title": "同消息里的第二主题", "message_indices": [0],
                             "disposition": "already_covered", "target": "other.md#section"})
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    out = _entry(_cli(tmp_path, "claude", home, sid, "--coverage-file", str(file)))
    assert out["coverage"]["covered_messages"] == 150


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_incomplete_source_cannot_be_coverage_marked(tmp_path, runtime):
    home, sid, path, messages = _source(tmp_path, runtime)
    first = _entry(_cli(tmp_path, runtime, home, sid))
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(_ledger(messages, first["page"]["source_digest"], runtime)), encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write("{broken\n")
    r = _cli(tmp_path, runtime, home, sid, "--coverage-file", str(file), "--mark", sid)
    assert r.returncode != 0
    assert not (tmp_path / "manifest.json").exists()


def test_coverage_targets_are_only_data_and_no_external_paths_are_read(tmp_path):
    home, sid, _, messages = _source(tmp_path)
    first = _entry(_cli(tmp_path, "claude", home, sid))
    ledger = _ledger(messages, first["page"]["source_digest"])
    ledger["topics"][0]["target"] = "https://invalid.example/; $(touch sentinel) ../missing.md"
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    out = _entry(_cli(tmp_path, "claude", home, sid, "--coverage-file", str(file)))
    assert out["coverage"]["scope"] == "structural_only"
    assert not (tmp_path / "sentinel").exists()


@pytest.mark.parametrize("field,value", [("runtime", "codex"), ("session_id", "other-thread")])
def test_coverage_identity_rejects_same_text_from_another_session(tmp_path, field, value):
    home, sid, _, messages = _source(tmp_path)
    first = _entry(_cli(tmp_path, "claude", home, sid))
    ledger = _ledger(messages, first["page"]["source_digest"])
    ledger[field] = value
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    r = _cli(tmp_path, "claude", home, sid, "--coverage-file", str(file), "--mark", sid)
    assert r.returncode != 0
    assert not (tmp_path / "manifest.json").exists()


def test_invalid_cutoff_and_multi_session_pagination_are_rejected(tmp_path):
    home, sid, _, _ = _source(tmp_path)
    invalid = _cli(tmp_path, "claude", home, sid, "--before", "not-a-timestamp")
    assert invalid.returncode != 0
    multiple = _cli(tmp_path, "claude", home, sid, "--session", sid, "another", "--offset", "1")
    assert multiple.returncode != 0


def test_source_digest_distinguishes_role_and_message_boundaries():
    from _session_coverage import source_digest
    assert source_digest([{"role": "user", "text": "ab"}]) != source_digest([
        {"role": "user", "text": "a"}, {"role": "user", "text": "b"}])
    assert source_digest([{"role": "user", "text": "ab"}]) != source_digest([
        {"role": "assistant", "text": "ab"}])


@pytest.mark.parametrize("bad_timestamp", [None, "invalid-date"])
@pytest.mark.parametrize("role", ["user", "assistant"])
def test_claude_cutoff_cannot_silently_hide_undated_messages(tmp_path, role, bad_timestamp):
    home, sid, path, messages = _source(tmp_path)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    index = next(i for i, row in enumerate(rows) if row["type"] == role)
    rows[index]["timestamp"] = bad_timestamp
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    first = _entry(_cli(tmp_path, "claude", home, sid, "--before", "2026-11-18T02:00:00Z"))
    assert first["completeness"] == "incomplete"
    assert "timestamp_missing" in first["reasons"]
    # 即使按被裁掉后的消息集合自造完整清单，也不能标记。
    ledger = _ledger([None] * first["total_messages"], first["page"]["source_digest"])
    ledger["before"] = first["page"]["before"]
    file = tmp_path / "coverage.json"
    file.write_text(json.dumps(ledger), encoding="utf-8")
    r = _cli(tmp_path, "claude", home, sid, "--mark", sid, "--coverage-file", str(file))
    assert r.returncode != 0
    assert not (tmp_path / "manifest.json").exists()


@pytest.mark.parametrize("role,block", [("user", {"type": "tool_result", "content": "工具回显"}),
                                       ("assistant", {"type": "thinking", "thinking": "内部推理"})])
def test_cutoff_ignores_undated_non_body_metadata(tmp_path, role, block):
    home, sid, path, messages = _source(tmp_path)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": role, "message": {"role": role, "content": [block]}}) + "\n")
    out = _entry(_cli(tmp_path, "claude", home, sid, "--before", "2026-11-18T02:00:00Z"))
    assert out["completeness"] == "complete"
    assert out["total_messages"] == len(messages)


@pytest.mark.parametrize("runtime", ["claude", "codex"])
def test_empty_coverage_path_never_falls_back_to_legacy_mark(tmp_path, runtime):
    home, sid, _, _ = _source(tmp_path, runtime)
    r = _cli(tmp_path, runtime, home, sid, "--mark", sid, "--coverage-file", "")
    assert r.returncode != 0
    assert not (tmp_path / "manifest.json").exists()
