"""真实UPS入口：显式opt-out、承接与原文身份，模型依赖始终被桩住。"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from scripts import _fine_state, _metrics, _state
from scripts import prompt_submit_load as psl
from scripts._output import reset_emit_guard
from scripts._fine_state import FineState

SID = "recall-wiring-fixture"


@pytest.fixture
def recall_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    vault = tmp_path / "vault"
    (vault / ".meta").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.delenv("VAULT_LOADER_DISABLE", raising=False)
    note = "笔记/bridge.md"
    (vault / "笔记").mkdir()
    (vault / note).write_text("# bridge\n", encoding="utf-8")
    (vault / ".meta/frontmatter-cache.json").write_text(json.dumps({
        "_version": 1, "entries": {note: {"tags": ["bridge"], "keywords": ["bridge"],
            "summary": "bridge channel protocol data and route compatibility notes"}}}), encoding="utf-8")
    (home / ".context-vault").mkdir()
    (home / ".context-vault/config.json").write_text(json.dumps({
        "vault_path": str(vault), "metrics": {"enabled": True}}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(psl, "spawn_fine", lambda cwd, sid, payload:
                        (calls.append(payload), "spawned")[1])
    _metrics.stage(None)
    _state.configure_context("claude", SID)
    return home, tmp_path, calls


def _run(env, monkeypatch, prompt):
    home, cwd, calls = env
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    reset_emit_guard()
    assert psl.main({"cwd": str(cwd), "prompt": prompt, "session_id": SID,
                     "prompt_id": "current-input", "hook_event_name": "UserPromptSubmit",
                     "transcript_path": ""}) == 0
    return home, calls, out.getvalue()


def _records(home):
    return [json.loads(line) for path in home.rglob("*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_explicit_automation_skips_before_fine(recall_env, monkeypatch):
    home, calls, _ = _run(recall_env, monkeypatch,
        '<context-vault-no-recall version="1" reason="heartbeat">\n'
        'bridge progress only\n</context-vault-no-recall>')
    assert calls == []
    assert _fine_state.load_fine(SID).turn_seq == 0
    assert [r.get("gate") for r in _records(home)] == ["skipped_source"]


@pytest.mark.parametrize("prompt", ["已登录", "继续完成优化",
    '<in-app-browser-context source="ambient-ui-state">\nmetadata\n'
    '</in-app-browser-context>\n\n## My request:\n继续'])
def test_closed_continuation_never_calls_model(recall_env, monkeypatch, prompt):
    home, calls, _ = _run(recall_env, monkeypatch, prompt)
    assert calls == []
    assert [r.get("gate") for r in _records(home)] == ["deictic_only"]


def test_human_new_topic_is_not_classified_as_automation(recall_env, monkeypatch):
    home, _, output = _run(recall_env, monkeypatch, "已登录失败，bridge 提示403")
    assert "bridge" in output
    assert _records(home)[0].get("gate") == ""


def test_supplement_tag_alone_does_not_survive_topic_change(recall_env, monkeypatch):
    home, cwd, _ = recall_env
    note = "笔记/force-mode.md"
    cache_path = home / ".context-vault/config.json"
    config = json.loads(cache_path.read_text(encoding="utf-8"))
    config["relevance"] = {"coarse_inject": False}
    cache_path.write_text(json.dumps(config), encoding="utf-8")
    vault = Path(config["vault_path"])
    cache = json.loads((vault / ".meta/frontmatter-cache.json").read_text(encoding="utf-8"))
    cache["entries"][note] = {"tags": ["worktree"], "keywords": ["force mode"],
                              "summary": "summarize session force mode skips confirmation"}
    (vault / ".meta/frontmatter-cache.json").write_text(json.dumps(cache), encoding="utf-8")
    (vault / note).write_text("# force mode\n", encoding="utf-8")
    _fine_state.update_fine(SID, lambda state: FineState(turn_seq=1, supp={
        "gen_id": "previous-generation", "src_seq": 1, "ts": 1900000000,
        "paths": [note]}))
    assert _fine_state.load_fine(SID).supp is not None
    _, _, output = _run(recall_env, monkeypatch, "清理worktree 分支")
    rec = _records(home)[0]
    assert note not in rec["supp_shown"]
    assert rec["n_supp_drop_recheck"] == 1
    assert "force mode skips confirmation" not in output


def test_generic_display_abstains_without_shrinking_fine_candidates(recall_env, monkeypatch):
    home, _, _ = recall_env
    config = json.loads((home / ".context-vault/config.json").read_text(encoding="utf-8"))
    vault = Path(config["vault_path"])
    path = "笔记/channel.md"
    cache_path = vault / ".meta/frontmatter-cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["entries"][path] = {"tags": ["配置"], "summary": "设备配置说明",
                              "keywords": ["配置"]}
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    (vault / path).write_text("# channel\n", encoding="utf-8")
    _, calls, _ = _run(recall_env, monkeypatch, "设备配置")
    rec = _records(home)[0]
    assert rec["n_admitted"] > 0  # 宽候选仍可参与精排。
    assert rec["shown"] == []
    assert calls and path not in calls[0]["injected"]
    assert calls[0].get("current_prompt_id") == "current-input"


def test_normalized_query_keeps_raw_prompt_hash(recall_env, monkeypatch):
    body = "bridge 连接失败"
    raw = ('<in-app-browser-context source="ambient-ui-state">\nmetadata\n'
           '</in-app-browser-context>\n\n## My request:\n' + body)
    home, _, _ = _run(recall_env, monkeypatch, raw)
    rec = _records(home)[0]
    salt = _metrics.get_salt(home)
    assert rec["prompt_h"] == _metrics.h(raw, salt)
    assert rec["prompt_h"] != _metrics.h(body, salt)
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    assert rec["n_kw"] == len(collect_signal_j_prompt_keywords(body, max_keywords=30))


def test_short_identifier_joins_scoring_without_global_length_change(recall_env, monkeypatch):
    home, _, _ = recall_env
    config = json.loads((home / ".context-vault/config.json").read_text(encoding="utf-8"))
    vault = Path(config["vault_path"])
    cache_path = vault / ".meta/frontmatter-cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    note = "笔记/SSH.md"
    cache["entries"][note] = {"tags": ["ssh"], "keywords": ["ssh"],
                              "summary": "SSH transport authentication notes"}
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    (vault / note).write_text("# SSH\n", encoding="utf-8")
    _, _, _ = _run(recall_env, monkeypatch, "ssh 连接超时")
    assert note in _records(home)[0]["shown"]


@pytest.mark.parametrize('query, expected', [('SSH TLS', True), ('xy zz', False)])
def test_short_only_query_is_confirmed_by_corpus_before_keyword_gate(recall_env, monkeypatch, query, expected):
    home, _, _ = recall_env
    cfg = json.loads((home / '.context-vault/config.json').read_text(encoding='utf-8'))
    vault = Path(cfg['vault_path'])
    cache_path = vault / '.meta/frontmatter-cache.json'
    cache = json.loads(cache_path.read_text(encoding='utf-8'))
    cache['entries']['笔记/bridge.md']['keywords'] = ['ssh', 'tls']
    cache['entries']['笔记/bridge.md']['summary'] = 'ssh tls transport authentication'
    cache['entries']['笔记/other.md'] = {'summary': 'unrelated information'}
    (vault / '笔记/other.md').write_text('# other\n', encoding='utf-8')
    cache_path.write_text(json.dumps(cache), encoding='utf-8')
    _, calls, _ = _run(recall_env, monkeypatch, query)
    rec = _records(home)[0]
    if expected:
        assert rec.get('gate') == ''
        assert '笔记/bridge.md' in rec['shown']
        assert calls and calls[0].get('current_prompt_id') == 'current-input'
    else:
        assert rec.get('gate') == 'too_few_keywords'
        assert calls == []


@pytest.mark.parametrize('settings', [{'relevance': {'coarse_inject': False}},
                                    {'user_prompt_submit': {'max_notes': 0}}])
def test_disabled_display_does_not_scan_corpus(recall_env, monkeypatch, settings):
    from scripts import _recall_evidence
    home, _, _ = recall_env
    path = home / '.context-vault/config.json'
    cfg = json.loads(path.read_text(encoding='utf-8'))
    cfg.update(settings)
    path.write_text(json.dumps(cfg), encoding='utf-8')
    calls = []
    real = _recall_evidence.select_display_candidates
    def measured(*args, **kwargs):
        calls.append(True)
        return real(*args, **kwargs)
    monkeypatch.setattr(_recall_evidence, 'select_display_candidates', measured)
    _run(recall_env, monkeypatch, 'bridge transport')
    assert calls == []


def test_markdown_invocation_skip_gate_runs_before_fine(recall_env, monkeypatch):
    home, _, _ = recall_env
    path = home / '.context-vault/config.json'
    cfg = json.loads(path.read_text(encoding='utf-8'))
    cfg['relevance'] = {'skip_slash_commands': ['vault']}
    path.write_text(json.dumps(cfg), encoding='utf-8')
    _, calls, _ = _run(recall_env, monkeypatch, '[$vault](/example/skills/vault/SKILL.md) bridge transport')
    assert calls == []
    assert _fine_state.load_fine(SID).turn_seq == 0
    assert [r.get('gate') for r in _records(home)] == ['skipped_slash_command']


@pytest.mark.parametrize('answer, gate', [('1', 'deictic_only'), ('bridge连接失败', '')])
def test_async_answer_gate_uses_answer_not_question_metadata(recall_env, monkeypatch, answer, gate):
    raw = '<send_user_message_question_reply>' + json.dumps([{
        'questionItemId': '["request_user_input_async", "call_a", 0]',
        'question': 'bridge transport choices', 'answer': answer}]) + '</send_user_message_question_reply>'
    home, calls, output = _run(recall_env, monkeypatch, raw)
    assert _records(home)[0].get('gate') == gate
    if gate:
        assert calls == []
    else:
        assert 'bridge' in output
