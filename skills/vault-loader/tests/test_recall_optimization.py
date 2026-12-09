"""回归覆盖：展示、故障恢复、回放与注入预算。"""
from types import SimpleNamespace

from scripts import _fine_flow, _fine_state, _inject_format, _recall_evidence as evidence
from scripts._frontmatter_reader import Entry


def test_local_replay_counts_only_verified_turns(tmp_path):
    import json
    from context_vault.control import core_session_id
    from scripts import _metrics, _replay
    salt = b"x" * 16
    note = Entry(path="合入.md", summary="合入")
    session = "-".join(("12345678", "0000", "0000", "0000", "000000000001"))
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    prompt = "合入并部署"
    row = {"session": core_session_id(session), "event_id": "evt", "shown": [note.path],
           "prompt_h": _metrics.h(prompt, salt), "kw_h": [_metrics.h(k, salt) for k in collect_signal_j_prompt_keywords(prompt)]}
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    path.parent.mkdir()
    events = [{"type": "session_meta", "payload": {"id": session}},
              {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "evt"}},
              {"type": "response_item", "payload": {"type": "message", "role": "user",
                  "content": [{"type": "input_text", "text": prompt}]}}]
    path.write_text("\n".join(map(json.dumps, events)), encoding="utf8")
    def run(rows):
        return _replay.replay(rows, tmp_path, {note.path:note}, salt)
    report = run([row, dict(row, session="other")])
    assert report["verified"] == report["removed"] == report["unmatched"] == 1
    assert run([row, row])["duplicate"] == 2
    assert run([dict(row, prompt_h="bad")])["unmatched"] == 1
    assert prompt not in str(report) and note.path not in str(report)


def test_reuse_evidence_within_one_query(monkeypatch):
    calls = []
    original = evidence._independent_terms

    def count(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(evidence, "_independent_terms", count)
    notes = [Entry(path=f"{i}.md", summary="召回 语义 过滤") for i in range(30)]
    entries = {e.path: e for e in notes}
    query = "召回 语义 过滤"
    for _ in range(2):
        calls.clear()
        assert evidence.select_display_candidates(notes, entries, query, query.split()) == notes
        assert 1 <= len(calls) <= 2


def test_generic_display_only():
    note = Entry(path="工具.md", summary="该工具的使用记录")
    assert evidence.select_display_candidates([note], {note.path: note}, "该工具的使用记录", ["工具", "记录"]) == []
    assert evidence.select_display_candidates([note], {note.path: note}, "工具", ["工具"]) == [note]


def test_fulltext_keeps_original_evidence():
    note = Entry(path="工具.md", summary="修复", tags=("工具配置",), keywords=("工具配置",))
    args = ([note], {note.path: note}, "工具配置，修复", ["工具", "配置", "修复"])
    assert evidence.select_display_candidates(*args) == []
    assert evidence.select_display_candidates(*args, fulltext_path=note.path) == [note]


def test_stale_diagnostic_survives_roundtrip():
    raw = {"cli_version": "0.174.0", "ok": True, "fail": None, "degraded": ["stale_epoch"]}
    assert _fine_state.diagnostic(_fine_state.diagnostic(raw))["fail"] == "stale_epoch"


def test_project_breaks_ties_only():
    notes = [Entry(path=f"{p}/codex.md") for p in ("other", "here")]
    assert evidence.select_display_candidates(notes, {n.path:n for n in notes}, "codex", ["codex"],
                                              project_paths={notes[1].path}) == notes[::-1]


def test_compact_preserves_path(tmp_path):
    note = Entry(path="a.md", summary="长" * 160)
    (tmp_path / note.path).touch()
    line = _inject_format.note_line(note.path, note, tmp_path, short_chars=20, compact=True)
    assert "长" * 80 + "…" in line
    assert line.endswith(str(tmp_path / note.path))


def test_diagnostic_through_queue_and_report(tmp_path):
    from scripts import _topic, _metrics, analyze_metrics, prompt_submit_load
    from context_vault.host_config import effective_host_config
    cfg = effective_host_config({}, host="codex", base={})
    for i in range(2):
        stats = _topic._new_stats(str(i + 10000000), "pin")
        stats.update(cli_version="0.174.0", requested_model="gpt-6.2-sol", reported_model="private-token",
                     fail="network")
        _topic._record_result("test", mode="pin", src_seq=i, gen_id=stats["gen_id"],
                              ok=False, fail="network", paths=[], stats=stats)
    state = _fine_state.load_fine("test")
    assert state.network_streak == 2
    turn = _fine_flow.begin_turn("test", cfg, {}, now=state.disabled_at + 299)
    assert not turn.recovered
    _metrics.stage({"_schema": _metrics.current_schema(), "session": "test", "gate": "", "fine_on": True, "ts": 1000000000})
    prompt_submit_load._annotate_fine(turn)
    _metrics.flush(tmp_path)
    report = analyze_metrics.summarize(analyze_metrics.load_records(tmp_path))
    assert report["diagnostics"] == {"0.174.0 / gpt-6.2-sol / unknown / network": 2}
    assert "private-token" not in str(report)
    _fine_flow.finish_turn(turn)
    assert not _fine_state.load_fine("test").stats_q
    retry = _fine_flow.begin_turn("test", cfg, {}, now=state.disabled_at + 301)
    assert retry.recovered
    # 子进程先于父进程完成时，只结清旧故障，保留新故障。
    _topic._record_result("test", mode="pin", src_seq=3, gen_id="00000003",
                          ok=False, fail="network", paths=[], stats={**stats, "gen_id": "00000003"})
    _fine_flow.finish_turn(retry)
    retried = _fine_state.load_fine("test")
    assert (retried.fail_streak, retried.network_streak, retried.disabled_reason) == (1, 1, None)


def test_network_cooldown():
    state = _fine_state.FineState(disabled_reason="streak", disabled_at=10, last_fail="network",
                                  fail_streak=2, network_streak=2)
    cfg = SimpleNamespace(host="codex")
    assert not _fine_flow._recovery(state, {}, {}, cfg, 309)
    assert _fine_flow._recovery(state, {}, {}, cfg, 310)
    state.network_streak = 1
    assert not _fine_flow._recovery(state, {}, {}, cfg, 310)
    assert _fine_flow._recovery(state, {}, {}, cfg, 1810)
