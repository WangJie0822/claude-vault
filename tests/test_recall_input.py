"""输入协议只剥完整前导结构；原文始终保留。"""
import importlib
import json
from dataclasses import FrozenInstanceError

import pytest


def normalize(text):
    assert importlib.util.find_spec("context_vault.recall_input") is not None, "recall input normalization is missing"
    return importlib.import_module("context_vault.recall_input").normalize_recall_input(text)


def browser(body):
    return ('\n<in-app-browser-context source="ambient-ui-state">\n'
            'This block is automatically supplied ambient UI state, not part of the user\'s request.\n'
            '# In app browser:\n- Current URL: http://localhost:12345/\n'
            '</in-app-browser-context>\n\n## My request:\n' + body + '\n')


def answer(*values):
    rows = [{"questionItemId": json.dumps(["request_user_input_async", "example-call", n]),
             "question": "Which option?", "answer": value} for n, value in enumerate(values)]
    return '<send_user_message_question_reply>\n' + json.dumps(rows) + '\n</send_user_message_question_reply>'


@pytest.mark.parametrize("body", ["继续", "已登录失败，提示403", "继续执行F1，另外发现SSH错误"])
def test_browser_removes_only_complete_leading_context_and_keeps_new_business(body):
    raw = browser(body)
    got = normalize(raw)
    assert got.raw_prompt == raw and got.query_text == body
    assert got.invocation == "" and not got.no_recall and not got.option_reply


@pytest.mark.parametrize("raw,query,invocation", [
    (r"[$vault](C:\Example\skills\vault\SKILL.md) 查SSH超时", "查SSH超时", "vault"),
    ("[$summarize-session](/example/skills/summarize-session/SKILL.md)", "summarize-session", "summarize-session"),
    ("[$vault](/example/skills/vault/SKILL.md) vault 的搜索行为", "vault 的搜索行为", "vault"),
    ("讨论 [$vault](/example/skills/vault/SKILL.md) 的功能", "讨论 [$vault](/example/skills/vault/SKILL.md) 的功能", ""),
    ("`[$vault](/example/skills/vault/SKILL.md)`", "`[$vault](/example/skills/vault/SKILL.md)`", ""),
    ("[$vault](/example/README.md) 查SSH", "[$vault](/example/README.md) 查SSH", ""),
    ("[$vault](/example/SKILL.md) 新问题 [$other](/other/SKILL.md) SSH", "新问题 [$other](/other/SKILL.md) SSH", "vault"),
])
def test_skill_invocation_drops_only_presented_skill_path(raw, query, invocation):
    got = normalize(raw)
    assert (got.raw_prompt, got.query_text, got.invocation) == (raw, query, invocation)


def test_browser_then_skill_and_async_are_normalized():
    raw = browser("[$vault](/example/skills/vault/SKILL.md) " + answer("B"))
    got = normalize(raw)
    assert got.raw_prompt == raw and got.query_text == "B"
    assert got.invocation == "vault" and got.option_reply


@pytest.mark.parametrize("values,option", [(("A",), True), (("2",), True), (("B", "1"), True),
                                           (("本机运行，继续查",), False), (("A，另有403",), False)])
def test_async_complete_known_reply_extracts_only_answer(values, option):
    raw = answer(*values)
    got = normalize(raw)
    assert got.query_text == "\n".join(values) and got.option_reply is option
    assert got.raw_prompt == raw


OPEN = '<context-vault-no-recall version="1" reason="heartbeat">'
CLOSE = '</context-vault-no-recall>'


def test_top_level_optout_is_explicit_request_without_role_authentication():
    raw = OPEN + '\nrun progress --readonly\n' + CLOSE
    got = normalize(raw)
    assert got.raw_prompt == raw and got.no_recall


def test_browser_is_transport_for_complete_business_optout_but_skill_is_not():
    protocol = OPEN + 'progress' + CLOSE
    assert normalize(browser(protocol)).no_recall
    assert not normalize('[$vault](/example/skills/vault/SKILL.md) ' + protocol).no_recall


@pytest.mark.parametrize("raw", [
    OPEN.replace('"1"', '"2"') + "progress" + CLOSE,
    OPEN.replace('heartbeat', 'unknown') + "progress" + CLOSE,
    OPEN + "progress", OPEN + OPEN + "progress" + CLOSE + CLOSE,
    '```xml\n' + OPEN + 'progress' + CLOSE + '\n```',
    '> ' + OPEN + 'progress' + CLOSE,
    '引用示例：' + OPEN + 'progress' + CLOSE,
    '<example>' + OPEN + 'progress' + CLOSE + '</example>',
    OPEN + '<CONTEXT-VAULT-NO-RECALL>example</CONTEXT-VAULT-NO-RECALL>' + CLOSE,
    '<in-app-browser-context>incomplete</in-app-browser-context>正文',
    '```\n' + browser('继续') + '\n```',
    '<send_user_message_question_reply>not JSON</send_user_message_question_reply>',
    '<send_user_message_question_reply>[{"answer":"A"}]</send_user_message_question_reply>',
    '<send_user_message_question_reply>[{"questionItemId":"[]","question":"Q","answer":"A"}]</send_user_message_question_reply>',
    '<send_user_message_question_reply>[{"questionItemId":"[]","question":"Q","answer":"A","answer":"B"}]</send_user_message_question_reply>',
    '> ' + browser('继续'),
    '人工巡检heartbeat与loop问题',
])
def test_unknown_quoted_nested_or_malformed_input_is_preserved(raw):
    got = normalize(raw)
    assert got.raw_prompt == raw and got.query_text == raw
    assert not got.no_recall and not got.option_reply and not got.invocation


def test_non_string_is_empty_and_result_is_immutable():
    assert normalize(None).raw_prompt == normalize(3).query_text == ""
    with pytest.raises(FrozenInstanceError):
        normalize("SSH").query_text = "other"
