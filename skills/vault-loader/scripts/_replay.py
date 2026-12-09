"""只读复核已展示的粗排条目。仅输出计数，不重建历史排序或发起模型调用。"""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from scripts import _metrics
from scripts._frontmatter_reader import load_cache_status
from scripts._recall_evidence import (_evidence, _terms, indexed_short_identifiers,
                                       short_identifier_candidates, generic_only)
from scripts._signal_collect import collect_signal_j_prompt_keywords
from context_vault.control import core_session_id
from context_vault.recall_input import normalize_recall_input
from context_vault.session_source import _rows, _text, _HOST_WRAPPERS


def _messages(path, sessions, issues):
    """单遍消费宿主事件。新轮开始即清空上一轮标识，拒绝跨线程关联。"""
    reasons = []
    session = turn = None
    for row in _rows(path, reasons):
        payload = row.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = row.get("type")
        if kind == "session_meta":
            thread = payload.get("id")
            if not isinstance(thread, str) or not thread:
                return
            session = core_session_id(thread)
            if session not in sessions:
                return
            turn = None
        elif kind == "event_msg" and payload.get("type") == "task_started":
            turn = payload.get("turn_id")
        elif (session and isinstance(turn, str) and turn and kind == "response_item"
              and payload.get("type") == "message" and payload.get("role") == "user"):
            text = _text(payload.get("content"), {"input_text"})
            if text and not text.lstrip().startswith(_HOST_WRAPPERS):
                yield (session, turn), text
    if reasons:
        issues["incomplete_files"] += 1


def _measure(record, text, entries, salt, identifiers):
    """复算分词必须与历史关键词集合完全一致，索引只使用当前快照。"""
    query = normalize_recall_input(text).query_text
    words = collect_signal_j_prompt_keywords(query, max_keywords=30,
        extra_identifiers=short_identifier_candidates(query) & identifiers)
    hashes = record.get("kw_h")
    if not isinstance(hashes, list) or not all(isinstance(x, str) for x in hashes):
        return None
    if {_metrics.h(w, salt) for w in words} != set(hashes):
        return None
    terms = _terms(words)
    ft = record.get("ft")
    fulltext_path = ft.get("path") if isinstance(ft, dict) else None
    removed = 0
    for path in record["shown"]:
        if not isinstance(path, str) or path not in entries:
            return None
        ev = _evidence(entries[path], query.lower(), terms, allow_tag_anchor=True)
        if not ev.anchor:
            return None
        removed += path != fulltext_path and generic_only(ev, query)
    return removed


def replay(records, codex_home, entries, salt):
    counts = Counter(verified=0, shown=0, removed=0, empty_after=0, unmatched=0, duplicate=0)
    wanted = {}
    for record in records:
        if record.get("channel") == "session_start" or record.get("gate"):
            continue
        counts["rounds"] += 1
        shown = record.get("shown")
        key = record.get("session"), record.get("event_id")
        if not isinstance(shown, list):
            counts["missing_shown"] += 1
        elif not shown:
            counts["empty_before"] += 1
        elif not all(isinstance(x, str) and x for x in key):
            counts["missing_id"] += 1
        elif key in wanted:
            counts["duplicate"] += 1 if wanted[key] is None else 2
            wanted[key] = None
        else:
            wanted[key] = {k: record.get(k) for k in ("shown", "kw_h", "prompt_h", "ft")}
    sessions = {key[0] for key in wanted}
    identifiers = indexed_short_identifiers(entries)
    results = {}
    for folder in ("sessions", "archived_sessions"):
        base = codex_home / folder
        for path in base.rglob("rollout-*.jsonl"):
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(codex_home.resolve()):
                continue
            for key, text in _messages(path, sessions, counts):
                record = wanted.get(key)
                if not record or _metrics.h(text, salt) != record.get("prompt_h"):
                    continue
                if key in results:
                    results[key] = "duplicate"
                else:
                    results[key] = _measure(record, text, entries, salt, identifiers)
    for key, record in wanted.items():
        if record is None:
            continue
        if key not in results:
            counts["unmatched"] += 1
        elif results[key] == "duplicate":
            counts["duplicate"] += 1
        elif results[key] is None:
            counts["evidence_gap"] += 1
        else:
            counts["verified"] += 1
            counts["shown"] += len(record["shown"])
            counts["removed"] += results[key]
            counts["empty_after"] += results[key] == len(record["shown"])
    return dict(counts)


def local_report(records, home, vault):
    """盐不存在时拒绝回放，避免 get_salt 自动创建本机状态。"""
    salt = (_metrics.metrics_dir(home) / ".salt").read_bytes()
    entries, _ = load_cache_status(Path(vault))
    if len(salt) < 16 or not entries:
        raise ValueError("回放需要可用的指标盐和非空索引")
    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    return json.dumps(replay(records, codex_home, entries, salt), sort_keys=True)
