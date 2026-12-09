"""fine当前原文身份与业务正文分离，历史不按归一化正文去重。"""
import json
from copy import deepcopy

import pytest

from scripts import _fine_input as fi, _topic
from scripts._config_loader import DEFAULT_CONFIG


def skill(body):
    return "[$vault](/example/skills/vault/SKILL.md) " + body


def user(text, source="typed", prompt_id=None):
    return {"type": "user", "promptSource": source, "message": {"content": text}, "promptId": prompt_id}


def test_claude_history_excludes_raw_current_once_then_normalizes(tmp_path):
    raw = skill("SSH超时排查")
    p = tmp_path / "transcript.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in [user(raw, prompt_id="old"), user("中间问题"),
                                                 user(raw, prompt_id="current")]), encoding="utf-8")
    assert fi.recent_user_prompts(p, 5, raw, current_prompt_id="current") == (["SSH超时排查", "中间问题"], None)


def test_claude_exact_id_not_written_keeps_same_raw_historical_question(tmp_path):
    raw = skill("SSH超时排查")
    p = tmp_path / "transcript.jsonl"
    p.write_text(json.dumps(user(raw, prompt_id="old")), encoding="utf-8")
    assert fi.recent_user_prompts(p, 5, raw, current_prompt_id="current") == (["SSH超时排查"], None)
    assert fi.recent_user_prompts(p, 5, raw) == ([], "transcript_none")  # legacy文本身份兼容限制


def test_claude_current_not_yet_written_keeps_distinct_history_and_filters_sources(tmp_path):
    p = tmp_path / "transcript.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in [user(skill("SSH超时排查")),
                     user(skill("不合法来源内容"), "system"), user("之前问题")]), encoding="utf-8")
    assert fi.recent_user_prompts(p, 5, skill("新业务403")) == (["SSH超时排查", "之前问题"], None)


@pytest.mark.parametrize('kind', ['browser', 'answer'])
def test_claude_known_xml_history_normalizes_after_source_and_identity_checks(tmp_path, kind):
    body = 'TLS握手失败'
    if kind == 'browser':
        raw = ('<in-app-browser-context source="ambient-ui-state">meta</in-app-browser-context>'
               '\n\n## My request:\n' + body)
    else:
        raw = '<send_user_message_question_reply>' + json.dumps([{
            'questionItemId': '["request_user_input_async", "call_a", 0]',
            'question': 'choose', 'answer': body}]) + '</send_user_message_question_reply>'
    rows = [user(raw, prompt_id='old'), user(raw, prompt_id='current'), user(raw, source='system'),
            user('<task-notification>unsafe</task-notification>'), user('<unknown>unsafe</unknown>')]
    p = tmp_path / 'transcript.jsonl'
    p.write_text('\n'.join(json.dumps(row) for row in rows), encoding='utf-8')
    assert fi.recent_user_prompts(p, 5, raw, current_prompt_id='current') == ([body], None)


def test_claude_payload_forwards_current_identity_before_normalizing(tmp_home):
    raw = skill("SSH超时排查")
    cfg = tmp_home / ".claude"
    p = cfg / "projects/example/example-session.jsonl"
    p.parent.mkdir(parents=True)
    rows = [user(raw, prompt_id="old"), user(skill("不同正文的当前记录"), prompt_id="current")]
    p.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    payload = {"transcript_path": str(p), "current_prompt_id": "current"}
    assert fi.recent_prompts_for_payload(payload, 5, raw, session_id="example-session", claude_dir=cfg) == (["SSH超时排查"], None)


def test_codex_before_keeps_genuine_historical_raw_repeat(tmp_home):
    raw = skill("SSH超时排查")
    p = tmp_home / ".codex/sessions/rollout-example-thread-a.jsonl"
    p.parent.mkdir(parents=True)
    rows = [{"type": "session_meta", "timestamp": "2026-10-20T00:00:00Z",
             "payload": {"id": "thread-a", "cwd": str(tmp_home), "source": "vscode"}}]
    for sec, text in ((1, raw), (2, raw), (3, "未来问题")):
        rows.append({"type": "response_item", "timestamp": "2026-10-20T00:00:%02dZ" % sec,
                     "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}})
    p.write_text("\n".join(json.dumps(x) for x in rows), encoding="utf-8")
    payload = {"session_source": {"host": "codex", "thread_id": "thread-a", "home": str(tmp_home),
                                 "transcript_path": str(p), "before": "2026-10-20T00:00:02Z"}}
    assert fi.recent_prompts_for_payload(payload, 4, raw, session_id="thread-a",
                                         claude_dir=tmp_home / ".claude") == (["SSH超时排查"], None)


@pytest.mark.parametrize("explicit_query", [False, True])
def test_child_uses_business_query_and_payload_keeps_raw_identity(tmp_home, tmp_vault,
        write_frontmatter_cache, tmp_path, monkeypatch, explicit_query):
    write_frontmatter_cache({"笔记/SSH排查.md": {"tags": ["SSH"], "summary": "SSH连接超时", "mtime": 1}})
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["vault_path"] = str(tmp_vault)
    raw = skill("SSH超时排查")
    kwargs = {"query_text": "SSH超时排查"} if explicit_query else {}
    payload = _topic.build_fine_payload("pin", prompt=raw, current_prompt_id="current", config=cfg, gen_id="0123456789abcdef",
        src_seq=1, slot=None, transcript_path="", injected=[], excluded=[], prev_words=[], extra_paths=[], **kwargs)
    assert payload["prompt"] == raw
    assert payload["current_prompt_id"] == "current"
    if explicit_query:
        assert payload["query_text"] == "SSH超时排查"
    calls = []
    word_inputs = []
    real_wide = fi.wide_recall_words
    def record_words(texts, jcfg):
        word_inputs.append(list(texts))
        return real_wide(texts, jcfg)
    monkeypatch.setattr(fi, "wide_recall_words", record_words)
    monkeypatch.setattr(_topic, "_call_model", lambda text: calls.append(text) or "PINNED: NONE\nWORDS: SSH")
    assert _topic.run_extraction_child([str(tmp_path), "example-session"],
                                     stdin_text=json.dumps(payload)) == 0
    assert len(calls) == 1
    assert word_inputs[0][0] == "SSH超时排查"
    assert "SSH超时排查" in calls[0] and "/example/skills" not in calls[0]
    state_text = "\n".join(p.read_text(encoding="utf-8") for p in tmp_home.rglob("*.json"))
    assert raw not in state_text and "query_text" not in state_text
