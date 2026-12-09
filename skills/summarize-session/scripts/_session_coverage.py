"""规范会话正文的有界分页与结构覆盖核验；不解释或执行正文/目标。"""
from __future__ import annotations

import hashlib
import json

MAX_PAGE_FRAGMENTS = 100


def source_digest(messages):
    """只绑定规范角色与原文，不把工具/内部记录引入正文。"""
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def page_messages(messages, max_chars, offset=0, before=None):
    total = sum(len(m["text"]) for m in messages)
    if type(max_chars) is not int or max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if type(offset) is not int or not 0 <= offset <= total:
        raise ValueError("offset outside source text")
    fragments, consumed, position = [], 0, 0
    for index, message in enumerate(messages):
        length = len(message["text"])
        start = max(0, offset - position)
        position += length
        if start >= length:
            continue
        if consumed >= max_chars or len(fragments) >= MAX_PAGE_FRAGMENTS:
            break
        text = message["text"][start:start + max_chars - consumed]
        fragments.append({"role": message["role"], "text": text, "message_index": index,
                          "message_offset": start, "message_chars": length})
        consumed += len(text)
    end = offset + consumed
    return fragments, {"source_digest": source_digest(messages), "before": before,
                       "total_chars": total, "start_offset": offset, "end_offset": end,
                       "returned_chars": consumed, "truncated": end < total,
                       "next_offset": end if end < total else None}


def check_coverage(messages, ledger, completeness, before=None):
    """验证登记全集，不证明语义或笔记内容；target 始终只作为文本。"""
    if completeness != "complete":
        raise ValueError("coverage requires a complete source")
    if not isinstance(ledger, dict) or ledger.get("source_digest") != source_digest(messages):
        raise ValueError("coverage source_digest mismatch")
    if ledger.get("before") != before:
        raise ValueError("coverage cutoff mismatch")
    topics = ledger.get("topics")
    if not isinstance(topics, list) or not topics:
        raise ValueError("coverage topics must be a nonempty list")
    covered = set()
    for topic in topics:
        if not isinstance(topic, dict) or not isinstance(topic.get("title"), str) or not topic["title"].strip():
            raise ValueError("coverage topic requires a title")
        indices = topic.get("message_indices")
        if not isinstance(indices, list) or not indices:
            raise ValueError("coverage topic requires message_indices")
        seen = set()
        for index in indices:
            if type(index) is not int or not 0 <= index < len(messages) or index in seen:
                raise ValueError("coverage invalid or duplicate message index within topic")
            seen.add(index)
        disposition = topic.get("disposition")
        if disposition in ("recorded", "already_covered"):
            field = "target"
        elif disposition in ("superseded", "skip"):
            field = "reason"
        else:
            raise ValueError("coverage unknown disposition")
        if not isinstance(topic.get(field), str) or not topic[field].strip():
            raise ValueError("coverage disposition requires " + field)
        covered.update(seen)
    missing = sorted(set(range(len(messages))) - covered)
    if missing:
        raise ValueError("coverage missing message indices: " + str(missing[:30]))
    return {"status": "complete", "covered_messages": len(covered), "topics": len(topics),
            "scope": "structural_only", "before": before}
