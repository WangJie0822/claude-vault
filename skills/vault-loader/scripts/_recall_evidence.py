"""当前查询的展示证据：宽候选、状态与既有打分均不改变。

词频对标题、tag、摘要、keywords取文档并集；同词只贡献一次信息量。
录取依赖可读的离散证据，词频只排序，不引入全局df截断常量。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache

from scripts._scorer import _kw_in_text, evidence_chain_count
from scripts._signal_collect import MAX_PROMPT_BYTES

_ASCII = re.compile(r'(?<![a-z0-9_-])[a-z][a-z0-9_-]*(?![a-z0-9_-])', re.I)
_CJK = re.compile(r'[\u3400-\u9fff]')
# 流程/动作词不能单独充当业务主题；不是提词停用表，不改变fine宽候选。
_AUXILIARY = frozenset('''
配置 设备 修复 评审 分析 路径 自动 优化 会话 分支 排查 方法 错误 模块 数据 实现
以及 提交 时间 检测 确认 支持 完成 推送 状态 显示 直接 外部 一致 异常 移除
逻辑 关闭 移动 连接 使用 原因 开启 当前 所有 相关 添加 进行 出现 最近 多个
结果 问题 处理 记录 说明 功能 流程 修改 验证 布局 类型 字段 颜色 仅做 清理
'''.split())
_SHORT_NOISE = frozenset({'bug', 'fix', 'add', 'get', 'set', 'the', 'and', 'for', 'not', 'all', 'new', 'old', 'yes'})


def _fields(entry):
    title = str(entry.path).replace('\\', '/').rsplit('/', 1)[-1]
    if title.lower().endswith('.md'):
        title = title[:-3]
    return (title.lower(), ' '.join(entry.tags).lower(),
            re.sub(r'```.*?```', '', entry.summary, flags=re.S).lower(),
            ' '.join(getattr(entry, 'keywords', ()) or ()).lower())


def _terms(values):
    return {x.strip().lower() for x in values if isinstance(x, str) and x.strip()}


def _matches(word, text):
    # 字段已统一小写；廉价子串预筛避免对全库长摘要重复lower/正则。
    return word in text and (not _ASCII.fullmatch(word) or _kw_in_text(word, text))


def short_identifier_candidates(query_text):
    """纯窗口探测；未查语料前不把这些候选当作J关键词。"""
    query = query_text[:MAX_PROMPT_BYTES] if isinstance(query_text, str) else ''
    return {m.group().lower() for m in _ASCII.finditer(query)
            if 2 <= len(m.group()) <= 3 and m.group().lower() not in _SHORT_NOISE}


def indexed_short_identifiers(entries):
    """批量回放索引固定，只需遍历一次全部字段。"""
    return {m.group().lower() for entry in entries.values() for field in _fields(entry)
            for m in _ASCII.finditer(field) if 2 <= len(m.group()) <= 3}


def expand_short_identifiers(query_text, entries):
    """只恢复语料实际含有的完整2/3字符ASCII标识，不降低通用提词长度。"""
    words = short_identifier_candidates(query_text)
    if not words:
        return set()
    found = set()
    for entry in entries.values():
        for field in _fields(entry):
            found.update(m.group().lower() for m in _ASCII.finditer(field)
                         if m.group().lower() in words)
        if found == words:
            break
    return found


def _independent_terms(words, query, *, include_auxiliary=False):
    """复用既有bigram链合并；再合并query内重叠的复合标识/子词。"""
    candidates = []
    for word in words:
        if word in _AUXILIARY and not include_auxiliary:
            continue
        if _ASCII.fullmatch(word) and not _kw_in_text(word, query):
            continue  # 上游的词也须在query中完整出现，不能取数字前缀的后缀。
        start = query.find(word)
        if start >= 0:
            candidates.append((start, start + len(word), word))
    candidates.sort()
    parent = list(range(len(candidates)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, (a, b, word) in enumerate(candidates):
        for j in range(i):
            c, d, other = candidates[j]
            if (a < d and c < b) or evidence_chain_count([word, other]) == 1:
                parent[find(i)] = find(j)
    groups = {}
    for i, candidate in enumerate(candidates):
        groups.setdefault(find(i), []).append(candidate)
    return [min(group, key=lambda x: (-(x[1]-x[0]), x[0], x[2]))[2]
            for group in groups.values()]


@dataclass(frozen=True)
class _Evidence:
    anchor: bool
    independent: tuple
    hits: frozenset
    field_strength: int
    phrase_chars: int = 0


def _summary_phrase_chars(words, query, summary):
    """同一条链可证明连续短语，但不因此虚增独立链数。"""
    intervals = sorted((query.find(w), query.find(w) + len(w), w)
                       for w in words if _CJK.fullmatch(w[0:1])
                       and query.find(w) >= 0)
    groups = []
    for start, end, word in intervals:
        if groups and start <= groups[-1][1]:
            groups[-1][1] = max(groups[-1][1], end)
            groups[-1][2].add(word)
        else:
            groups.append([start, end, {word}])
    lengths = []
    for start, end, ws in groups:
        phrase = query[start:end]
        covered = set()
        for auxiliary in _AUXILIARY:
            offset = phrase.find(auxiliary)
            while offset >= 0:
                covered.update(range(offset, offset + len(auxiliary)))
                offset = phrase.find(auxiliary, offset + 1)
        if (end-start >= 3 and len(phrase)-len(covered) >= 2
                and phrase in summary):
            lengths.append(end-start)
    return max(lengths, default=0)


def _evidence(entry, query, terms, *, allow_tag_anchor, fields=None, resolve=None):
    if fields is None:
        fields = _fields(entry)
    if resolve is None:
        resolve = _independent_terms
    hits_by_field = [{w for w in terms if _matches(w, text)} for text in fields]
    hits = set().union(*hits_by_field)
    independent = resolve(frozenset(hits), query)
    # 精确完整策展短语：必须整个短语出现在query，不能仅某个跨词bigram。
    curated = any(len(k.strip()) >= 3 and _kw_in_text(k.strip(), query)
                  and k.strip().lower() not in _AUXILIARY
                  for k in (getattr(entry, 'keywords', ()) or ()) if isinstance(k, str))
    # ASCII完整token是锚点，父目录不参与，补充不接受孤tag。
    anchor_fields = (0, 2, 3) if allow_tag_anchor else (0, 3)
    ascii_anchor = any(_ASCII.fullmatch(w) and len(w) >= 3
                       and any(w in hits_by_field[i] for i in anchor_fields)
                       for w in independent)
    # CJK单片必须是标题的完整连续段；标题内的任意两字子串不是强锚点。
    business = tuple(w for w in independent if w not in _AUXILIARY)
    independent_business = len(business) >= 2
    # 摘要独立证据回退（keywords可缺）；tag不参与补充的回退。
    body_hits = hits_by_field[0] | hits_by_field[2] | hits_by_field[3]
    fallback = not allow_tag_anchor and len(resolve(frozenset(body_hits), query)) >= 2
    title_business = {w for w in hits_by_field[0] if w not in _AUXILIARY and _CJK.search(w)}
    title_runs = set(re.findall(r'[\u3400-\u9fff]+', fields[0]))
    title_anchor = bool(title_business & title_runs)
    # 通用词只提供第二条上下文，不能自己录取：如“评审”支持标题的“中断”。
    contextual_title = bool(title_business) and len(resolve(
        frozenset(body_hits), query, include_auxiliary=True)) >= 2
    phrase_chars = _summary_phrase_chars(hits_by_field[2], query, fields[2])
    tag_context = allow_tag_anchor and any(
        _ASCII.fullmatch(w) and len(w) >= 3 for w in hits_by_field[1]
    ) and len(resolve(frozenset(hits), query, include_auxiliary=True)) >= 2
    # 完整的两字主题查询不是跨词碎片；保留原有纯CJK单词展示放宽。
    bare = re.fullmatch(r'[\s。？！?!.，,]*([\u3400-\u9fff]{2})[\s。？！?!.，,]*', query)
    bare_topic = bool(allow_tag_anchor and bare and bare.group(1) not in _AUXILIARY
                      and bare.group(1) in body_hits)
    admitted = ((curated and bool(business)) or ascii_anchor or title_anchor
                or contextual_title or phrase_chars or tag_context or bare_topic
                or (independent_business if allow_tag_anchor else fallback))
    # 只取最强字段，不让同一词在三个字段叠成三份证据。
    strength = max((4 if i in (0, 3) else 2 if i == 2 else 1)
                   for i, hs in enumerate(hits_by_field) if hs) if hits else 0
    return _Evidence(bool(admitted), business, frozenset(hits), strength, phrase_chars)


def generic_only(ev, query):
    """流程词单独命中时抑制跨词碎片，保留明确的短查询和连续短语。"""
    return (len(ev.independent) == 1 and ev.independent[0] in ("合入", "工具", "发布", "部署")
            and ev.phrase_chars < 4 and len(query.strip(" 。？！?!.，,\t\r\n")) > 2)


def select_display_candidates(admitted, entries, query_text, prompt_keywords, topic_words=(),
                              *, project_paths=(), fulltext_path=None):
    """返回原decision子集，信息强度优先；不改admitted及任何状态。"""
    if not admitted:
        return []
    query = query_text[:MAX_PROMPT_BYTES].lower() if isinstance(query_text, str) else ''
    terms = _terms(prompt_keywords)  # 只消费J已按文档序/词数预算收口的最终集合。
    if not query or not terms:
        return []
    df = {w: 0 for w in terms}
    # 每轮每篇每词仅计算一份证据/df，之后排序直接复用。
    texts = {path: _fields(entry) for path, entry in entries.items()}
    for path, fields in texts.items():
        joined = ' '.join(fields)
        for word in terms:
            if _matches(word, joined):
                df[word] += 1
    topic = _terms(topic_words)
    complete_identifiers = {m.group().lower() for m in _ASCII.finditer(query)
                            if len(m.group()) >= 3}
    n = len(entries)
    # 同轮重复命中集合共用证据链；不在会话之间保存查询文本。
    resolve = lru_cache(maxsize=256)(_independent_terms)
    ranked = []
    # 中文分词把“上下文”拆成两个重叠片段。仅在本轮确有额外主题证据时降低单词命中的展示优先级。
    context_fragments = {'上下', '下文'}
    context_only_paths = set()
    has_context_and_topic = False
    for order, item in enumerate(admitted):
        entry = entries.get(item.path)
        if entry is None:
            continue
        ev = _evidence(entry, query, terms, allow_tag_anchor=True, fields=texts[item.path], resolve=resolve)
        if not ev.anchor or (item.path != fulltext_path and generic_only(ev, query)):
            continue
        if '上下文' in query and context_fragments <= ev.hits:
            if ev.hits == context_fragments and ev.phrase_chars <= 3:
                context_only_paths.add(item.path)
            elif len(ev.independent) >= 2:
                has_context_and_topic = True
        info = sum(math.log((n + 1) / (df[w] + 1)) * max(
            4 if i in (0, 3) else 2 if i == 2 else 1
            for i, text in enumerate(texts[item.path]) if _matches(w, text))
            for w in ev.independent)
        topic_hit = any(_kw_in_text(w, ' '.join(texts[item.path])) for w in topic)
        exact_identifier = any(w in complete_identifiers and any(
            _matches(w, texts[item.path][i]) for i in (0, 3))
            for w in ev.independent)
        ranked.append(((int(exact_identifier), ev.phrase_chars, info, len(ev.independent), ev.field_strength,
                        int(topic_hit), int(item.path in project_paths), -order), item))
    ranked.sort(key=lambda x: x[0], reverse=True)
    if has_context_and_topic and context_only_paths:
        # 稳定分组，组内沿用原始排序；保留弱匹配作兜底。
        ranked.sort(key=lambda row: row[1].path in context_only_paths)
    return [item for _, item in ranked]


def supplement_has_evidence(entry, query_text, prompt_keywords):
    """补充独立严格判据：不接受tag-only，不使用历史主题替代当前query。"""
    query = query_text[:MAX_PROMPT_BYTES].lower() if isinstance(query_text, str) else ''
    terms = _terms(prompt_keywords)
    return bool(query and terms and _evidence(entry, query, terms, allow_tag_anchor=False).anchor)
