"""纯输入归一化：原文保留身份，只从已知完整传输形态提取检索正文。

不召回封套表达显式 opt-out，不证明发送者身份；未知形态不猜测、不执行内容。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RecallInput:
    raw_prompt: str
    query_text: str
    invocation: str = ""
    option_reply: bool = False
    no_recall: bool = False


_BROWSER = re.compile(
    r'\A<in-app-browser-context source="ambient-ui-state">(?P<context>.*?)'
    r'</in-app-browser-context>\s*## My request:\s*(?P<body>.*)\Z', re.S)
_OPTOUT = re.compile(
    r'\A<context-vault-no-recall version="1" reason="heartbeat">(?P<body>.*?)'
    r'</context-vault-no-recall>\Z', re.S)
_OPTOUT_TAG = re.compile(r'<\s*/?\s*context-vault-no-recall\b', re.I)
_SKILL = re.compile(
    r'\A\[\$(?P<name>[\w:.-]+)\]\((?P<path>(?:[A-Za-z]:[\\/]|/)[^()\r\n]*[/\\]SKILL\.md)\)'
    r'(?:\s+(?P<body>.*)|\s*)\Z', re.S)
_ANSWER = re.compile(
    r'\A<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>\Z', re.S)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _answers(text):
    match = _ANSWER.fullmatch(text)
    if not match:
        return None
    try:
        rows = json.loads(match.group(1), object_pairs_hook=_unique_object)
        if not isinstance(rows, list) or not rows:
            return None
        values = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"questionItemId", "question", "answer"}:
                return None
            if not all(isinstance(row[k], str) for k in row):
                return None
            item_id = json.loads(row["questionItemId"])
            if (not isinstance(item_id, list) or len(item_id) != 3
                    or item_id[0] != "request_user_input_async"
                    or not isinstance(item_id[1], str) or not item_id[1]
                    or type(item_id[2]) is not int or item_id[2] < 0):
                return None
            values.append(row["answer"].strip())
        return values
    except (ValueError, TypeError, RecursionError):
        return None


def normalize_recall_input(prompt: object) -> RecallInput:
    """只解完整前导 browser、明确 skill 调用与已知完整 async 回答。"""
    raw = prompt if isinstance(prompt, str) else ""
    text = raw
    stripped = text.strip()
    browser = _BROWSER.fullmatch(stripped)
    if browser and not re.search(r'</?in-app-browser-context\b', browser.group("context"), re.I):
        text = browser.group("body").strip()
    # 只在原始业务顶层检查；skill 路径等普通正文解包之后不重新识别协议。
    optout = _OPTOUT.fullmatch(text.strip())
    if optout and not _OPTOUT_TAG.search(optout.group("body")):
        return RecallInput(raw, text, no_recall=True)
    invocation = ""
    skill = _SKILL.fullmatch(text.strip())
    if skill:
        invocation = skill.group("name")
        text = (skill.group("body") or "").strip() or invocation
    values = _answers(text.strip())
    option_reply = False
    if values is not None:
        text = "\n".join(values)
        option_reply = all(re.fullmatch(r'(?:[A-Za-z]|[0-9]+)', value) is not None for value in values)
    return RecallInput(raw, text, invocation, option_reply)
