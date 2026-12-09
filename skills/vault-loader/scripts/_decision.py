"""UserPromptSubmit 候选决策：纯函数，无 IO。

把 prompt_submit_load.py 原主循环（min_keyword_count/relaxed 闸门、精度闸门、
去重语义、全文主候选选择）抽出，供生产主流程与测试/回放共用同一决策面。
本模块不做任何 stdin/cache/state 读写、不做渲染——只消费 active_entries/signals/
weights/config/state，产出结构化 Decision。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from scripts._frontmatter_reader import Entry
from scripts._scorer import (
    Signals, score, topical_score, has_keyword_hit, has_strong_evidence,
    build_tag_df, _keyword_hits_tags, _keyword_hits_summary, _keyword_hits_keywords,
)
from scripts._signal_collect import extract_slash_command_name, is_pure_cjk_keywords


# 本会话由用户在 mod pane 里排除的篇（spec 2026-10-09 mod 注入可见与可控 §6.1）。
# 与 "fulltext_injected" / "candidate_injected" 同列为 EntryDecision.dedup 的取值，但语义不同：
# 它**不是**「曾注入过」，`analyze_metrics` 里按「曾注入过」分桶的三处消费方必须单列它。
USER_EXCLUDED = "user_excluded"


@dataclass
class StateView:
    fulltext_injected: set[str] = field(default_factory=set)
    candidate_injected: set[str] = field(default_factory=set)
    user_excluded: set[str] = field(default_factory=set)


@dataclass
class EntryDecision:
    path: str
    topical: float
    total: float
    hits: list[str]        # 该篇命中的查询词（S1 渲染与臂归因共用）
    admitted: bool
    admit_arm: str         # "topical" | "keyword_bypass" | "upgrade_candidate" | ""
    dedup: str             # "" | "fulltext_injected" | "candidate_injected" | USER_EXCLUDED
    # dedup 可达性（F3 校准，供 Task 10 回放归因）：
    # - "fulltext_injected"：恒 admitted=False——该 dedup 桶从不放行，只出现在 Decision.excluded。
    # - "candidate_injected"：admitted=True（topical 升到 fulltext_topical_threshold，落
    #   Decision.admitted，admit_arm="upgrade_candidate"）或 admitted=False（未达升级阈值，
    #   落 Decision.excluded，admit_arm=""）——两种去重结果都用同一 dedup 值标记「曾以弱
    #   候选注入」这一事实，admitted 字段区分本轮结果。
    # - ""：admitted=True（新篇过精度闸门，admit_arm="topical"/"keyword_bypass"，落
    #   Decision.admitted）或 admitted=False（新篇未过精度闸门，admit_arm=""，落
    #   Decision.excluded）。
    #
    # 性能护栏（F3 修复期间实测）：Decision.excluded 条目的 total/hits 是**未计算的占位值**
    # （total=0.0、hits=[]），不代表真实分数/命中词——admitted=True 的条目 total/hits 才是
    # 真实计算值。原因：excluded 在**真实 Vault** 上是数量主体，若对每篇都额外调
    # score()/_hit_keywords()（等价于把 O(N) 打分主循环的单趟开销翻倍），
    # 原 300ms 预算下会顶穿 tests/integration/test_perf.py 的性能守卫。
    #
    # 举证语料必须用真实 Vault，不能用 500 篇合成 fixture——两者 excluded 占比差一个量级：
    #   真实 Vault（2026-08-04，1064 cache 条目 / 728 active，test_perf 同款 prompt）：
    #       admitted=150、excluded=578 → excluded 占 79.4%；
    #       补算 excluded 的 total/hits 实测 +150~200ms（3 轮 median，决策层 ~200~240ms → ~1.8×）
    #   500 篇合成 fixture（同 prompt、同轮次）：
    #       admitted=426、excluded=74 → excluded 仅占 14.8%；补算仅 +6~8ms
    # 合成 fixture 的 frontmatter 密度远低于真实笔记，绝大多数篇反而**过得了**闸门，
    # 故"excluded 是主体"这一护栏前提只在真实 Vault 成立——按 fixture 数据会误判护栏无必要。
    #
    # topical 字段本身已在原循环免费算出，故 excluded 条目的 topical 是真实值，可直接用于
    # 回放归因判断"差多少没过闸"；若未来需要 excluded 条目的精确 total/hits，需按需再算，
    # 不建议默认全量计算。


@dataclass
class Decision:
    admitted: list[EntryDecision]      # 已按 (-total, -mtime) 排序
    excluded: list[EntryDecision]      # 未进 admitted 的条目（去重命中 / 精度闸门拒绝）；
                                        # 保持 active_entries 迭代序，供 Task 10 回放归因，
                                        # 不参与渲染（渲染层只消费 admitted/fulltext_path）
    fulltext_path: str | None
    fulltext_arm: str                  # 如 "topical>=6+strong_evidence"；无全文则 ""
    any_relevant: bool
    relaxed: bool
    gate_reason: str                   # "" | "too_few_keywords"（min_keyword_count 未过且非纯CJK放宽）


def gate_keywords(prompt_keywords, config: dict) -> tuple[str, bool]:
    """触发点1单一真源：关键词数量闸门 + 纯 CJK 放宽判定。

    main()（保持旧早退时机——采集完 prompt_keywords 后立即调用）与 decide_injection
    （决策纯函数内部）共用本函数，避免闸门逻辑出现第二处副本（漂移风险）。

    返回 (gate_reason, relaxed)：
    - gate_reason == "too_few_keywords"（此时 relaxed 恒 False）→ 调用方应静默早退；
    - gate_reason == ""（relaxed 可能 True/False）→ 放行，continue 打分。
    """
    ups_cfg = config["user_prompt_submit"]
    rel_cfg = config["relevance"]
    if len(prompt_keywords) < ups_cfg["min_keyword_count"]:
        if (rel_cfg.get("relax_pure_cjk_single", True)
                and is_pure_cjk_keywords(prompt_keywords)):
            return "", True
        return "too_few_keywords", False
    return "", False


# 层 1 闸门词表（2026-09-02）：纯指代/应答型 prompt。
# 实测这批占 5.6% 的轮次，当前 100% 靠单个通用词命中——「继续执行」经 bigram 切成
# {执行, 续执}，`续执` 命中 0 篇、`执行` 命中数百篇，等于拿一个 df 极高的词做检索。
# 词表刻意保守：**只收零信息的整串**，宁可漏拦不可误拦（误拦会静默丢掉一次真实召回，
# 漏拦只是维持现状）。承重守卫见 tests/test_deictic_gate.py::test_gold_queries_never_gated。
_DEICTIC_WORDS = frozenset({
    "继续执行", "继续", "接着", "然后", "再来", "下一步", "开始", "执行",
    "好的", "好", "嗯", "是的", "对", "可以", "行", "没问题", "确认", "同意",
    "就这样", "如上", "同上", "谢谢", "收到", "明白", "知道了", "明白了",
    "ok", "okk", "go", "next", "yes", "y", "sure", "continue", "proceed",
    "do it", "go ahead",
    # 用户确认的封闭承接形态；只做整串匹配，不拦包含新问题的回复。
    "已登录", "直接跑", "继续完成优化", "继续验收", "开始执行",
    "回答前面的问题", "同意前面的选项", "合入主分支",
})

# 只剥首尾的标点与空白。**不剥中间**——「好的，那我们改用 X」剥完中间标点会变成
# 一个不在词表里的长串（正确），但若按 token 切分再匹配就会误判成「好的」。
_DEICTIC_TRIM = " \t\r\n，。,.!！、~～？?；;：:…·"


def is_deictic_only(prompt, config: dict) -> bool:
    """prompt 是否为纯指代/应答（零实质信息）→ 调用方应静默早退，不注入。

    与 `gate_keywords` 并列而非合并：本判据看 **prompt 原文**，而 gate_keywords 只拿到
    分词后的 prompt_keywords；`decide_injection` 是纯函数、拿不到原文，改它的签名会
    把原文一路透传进决策层，得不偿失。

    **整串匹配**（去首尾标点空白后全等），不是前缀/包含匹配 ——
    「继续执行 F1，另外发现新问题」必须放行。

    fail-open：任何异常或畸形输入一律返回 False（放行），绝不因本闸门丢召回。
    空串返回 False：那是 `too_few_keywords` 的职责，混进来会让 gate 归因失真。
    """
    try:
        if not isinstance(prompt, str):
            return False
        rel = (config or {}).get("relevance") or {}
        if not rel.get("deictic_gate", True):
            return False
        words = rel.get("deictic_words")
        if words is None:
            table = _DEICTIC_WORDS
        else:
            # 自定义词表**完全替换**默认表（不是追加）——追加语义会让「关掉某个误伤词」
            # 这个最常见的诉求无法表达。
            table = frozenset(
                str(w).strip().lower() for w in words if str(w).strip()
            )
        try:
            from context_vault.recall_input import normalize_recall_input
            recalled = normalize_recall_input(prompt)
            if words is None and recalled.option_reply:
                return True
            text = recalled.query_text
        except Exception:
            text = prompt  # 可选归一化异常仍沿用原文，不关闭召回。
        s = text.strip().strip(_DEICTIC_TRIM).strip().lower()
        if not s:
            return False
        return s in table
    except Exception:
        return False


def is_skipped_slash_command(prompt, config: dict) -> bool:
    """prompt 是否以用户列入跳过名单的 slash 命令开头（`relevance.skip_slash_commands`）。

    与紧邻的 `is_deictic_only` 同族：同层、同一套 fail-open 契约 —— 任何异常或畸形
    输入一律返回 False（放行），**绝不因本闸门丢召回**。判据放这里而不是入口脚本，
    是为了让决策面判据保持单点；下一个人加第四道闸门时有先例可循。

    匹配语义（`tests/test_slash_skip.py` 逐条钉住）：
    - 大小写不敏感；名单项可带或不带前导 `/`；
    - 名单项**不含** `:` → 既匹配裸名 `/vault`，也匹配任意 plugin 前缀 `/ctx:vault`。
      用户不该被迫知道某个 skill 是根级还是 plugin 提供的；跨 plugin 撞名时误拦的
      代价只是「少注入一次」，方向温和。要精确到某一个就写全限定名。
    - 名单项**含** `:` → 逐字相等。

    归一化的分工要说准，别写成「都在 config 层」：名单的**类型**归一（非 list 归零、
    剔非 str 与空串）在 `_config_loader._normalize_relevance`；**语义**归一（大小写、
    前导斜杠）在这里逐轮重算，与 `is_deictic_only` 每轮重建 `table` 同形 —— 读端不
    假设写端做过语义清洗，配置可被用户随时手改。

    空名单直接短路：这是 100% 存量用户走的路径（默认 `[]`），不该为一个默认关闭的
    功能付出每轮一次解析的代价。
    """
    try:
        if not isinstance(prompt, str):
            return False
        names = ((config or {}).get("relevance") or {}).get("skip_slash_commands")
        if not names or not isinstance(names, list):
            return False
        name = extract_slash_command_name(prompt)
        if not name:
            return False
        token = name.lower()
        bare = token.rsplit(":", 1)[-1]
        for raw in names:
            if not isinstance(raw, str):
                continue
            n = raw.strip().lstrip("/").lower()
            if not n:
                continue
            if ":" in n:
                if token == n:
                    return True
            elif token == n or bare == n:
                return True
        return False
    except Exception:
        return False


def _hit_keywords(entry: Entry, prompt_keywords) -> list[str]:
    """命中该 entry 的 tag/summary/keywords 的 prompt 关键词，保序去重。
    与精度闸门 topical 口径一致（不含 path）——path 命中不计入话题相关性，
    避免向主模型展示仅靠文件名命中的词、高估相关性。"""
    # 先用一次归一化跳过确定不命中的词。命中仍按字段分别核对 ASCII 边界。
    text = "\0".join((*entry.tags, entry.summary, *entry.keywords)).lower()
    return [kw for kw in sorted(prompt_keywords)
            if kw.lower() in text and (_keyword_hits_tags(kw, entry)
                                       or _keyword_hits_summary(kw, entry)
                                       or _keyword_hits_keywords(kw, entry))]


def select_fulltext(candidates, ft_topical: float):
    """全文主候选选择——**唯一实现**（H-A）。

    决策层 `decide_injection` 与渲染层 `build_injection_text_ups` 的回退路径共用本函数；
    此前两处各有一套独立实现（渲染层还多跑一趟 `_hit_keywords`），漂移无人发现且四类
    排序变异全部测不出。任何一方再分叉出第二套实现，tests/test_decision.py 的
    parity 用例即被打红。

    candidates: 可迭代的 `(topical, total, hits, payload)` 四元组——两侧各自把自己的
        条目形态（EntryDecision / (total, topical, entry) 三元组）投影成该形态。
    返回：胜出者的 payload；无合格候选返回 None。

    资格与排序语义（与文档口径同源，勿分头改）：
    - 资格：topical 达全文阈值「且」≥2 个不同关键词佐证（强证据档）；
    - 胜出：取 topical 最强者，tie-break 取 total 高者——**不取 total 排序首位**
      （context 底噪可能把弱话题条目顶到首位、埋掉强话题命中）。
    """
    ok = [c for c in candidates if c[0] >= ft_topical and has_strong_evidence(c[2])]
    if not ok:
        return None
    return max(ok, key=lambda c: (c[0], c[1]))[3]


def decide_injection(active_entries: dict, signals: Signals, weights: dict,
                     config: dict, state: StateView, *, auto_fulltext: bool = True) -> Decision:
    """UPS 候选决策：闸门 + 打分 + 去重 + 全文主候选选择，纯计算、无 IO。

    active_entries 须已完成第1层排除（archived 等，由调用方过滤）。
    config 为 load_config 返回的完整 merge 后 dict（内部取 relevance/user_prompt_submit 段）。

    auto_fulltext（spec 2.4.0 §8.2）：False 时本轮不升级全文——曾弱候选注入的篇不再按 upgrade_candidate
    放行（只按去重排除，dedup="candidate_injected"，仍相关则置 any_relevant），fulltext_path=None。
    新篇的放行与排序不变。默认 True 与 2.3.0 等价；UPS 传 `relevance.auto_fulltext` 的有效值。
    """
    rel_cfg = config["relevance"]
    prompt_keywords = signals.prompt_keywords

    # 触发点1：单一真源见 gate_keywords（main() 也调用同一函数，在采集完
    # prompt_keywords 后立即早退，不等 cache/state IO 完成——本函数内部复用同一
    # 判定结果，不重复实现闸门逻辑）。
    gate_reason, relaxed = gate_keywords(prompt_keywords, config)
    if gate_reason:
        return Decision(admitted=[], excluded=[], fulltext_path=None, fulltext_arm="",
                        any_relevant=False, relaxed=False, gate_reason=gate_reason)

    use_kw = rel_cfg.get("use_keywords", True)
    min_topical = rel_cfg["min_topical_score"]
    ft_topical = rel_cfg["fulltext_topical_threshold"]
    use_tag_idf = rel_cfg.get("use_tag_idf", True)
    tag_df = build_tag_df(active_entries) if use_tag_idf else None
    n_docs = len(active_entries)
    floor = rel_cfg.get("tag_idf_floor", 0.5)

    admitted: list[EntryDecision] = []
    excluded: list[EntryDecision] = []
    any_relevant = False   # 有任一篇 topical 达标（含被去重的）→ 区分"全失配"vs"已注入过"

    def _total() -> float:
        return score(entry, signals, weights, use_kw,
                    tag_df=tag_df, n_docs=n_docs, tag_idf_floor=floor,
                    precomputed_topic=t)

    for path, entry in active_entries.items():
        t = topical_score(entry, signals, weights, use_kw,
                          tag_df=tag_df, n_docs=n_docs, tag_idf_floor=floor)
        if path in state.user_excluded:
            # 用户排除优先于两个去重分支：否则「曾弱候选注入」的篇升到全文阈值时会被重新放行。
            # 仍相关时置 any_relevant，避免出现「未匹配到强相关笔记」的兜底提示。
            if t >= min_topical:
                any_relevant = True
            excluded.append(EntryDecision(
                path=path, topical=t, total=0.0, hits=[],
                admitted=False, admit_arm="", dedup=USER_EXCLUDED,
            ))
            continue
        if path in state.fulltext_injected:
            if t >= min_topical:
                any_relevant = True   # 仍相关但已拿全文 → 不重注、抑制兜底
            excluded.append(EntryDecision(
                path=path, topical=t, total=0.0, hits=[],
                admitted=False, admit_arm="", dedup="fulltext_injected",
            ))
            continue
        if path in state.candidate_injected:
            # 曾弱候选注入：仅升到全文阈值才作升级候选再注入（治 reverse High#1：
            # 升级候选不在渲染层排除，进候选参与主候选；非主候选时仍可见于清单、保留升级机会）。
            # auto_fulltext 关时整条升级通路切断（spec 2.4.0 §8.2），落入下面的「已注入过」分支
            if auto_fulltext and t >= ft_topical:
                admitted.append(EntryDecision(
                    path=path, topical=t, total=_total(),
                    hits=_hit_keywords(entry, prompt_keywords),
                    admitted=True, admit_arm="upgrade_candidate",
                    dedup="candidate_injected",
                ))
            else:
                if t >= min_topical:
                    any_relevant = True   # 仍相关但已展示过弱候选 → 不重复展示、抑制兜底
                excluded.append(EntryDecision(
                    path=path, topical=t, total=0.0, hits=[],
                    admitted=False, admit_arm="", dedup="candidate_injected",
                ))
            continue
        # 新篇：精度闸门——topical 达标即进候选。keyword-only 命中：默认权重
        # (prompt_keyword_hit=5 ≥ min_topical=4) 下已由 t >= min_topical 直接放行、且**高于**
        # 被 IDF 降权的泛 tag（非低排名）；下面的 has_keyword_hit 旁路仅当用户把
        # prompt_keyword_hit 调到 <min_topical 时才复活（默认下是死分支，保留以守护自定义低权重 config）。
        # 与打分共用 has_keyword_hit 单点，口径一致、防漂移。
        # （BUG-1 前该函数还会做「命中 tag 的词不计 keyword」的去重，已删除——
        #  双命中是最强相关性信号，去重反而让它得分最低。）
        if t < min_topical and not has_keyword_hit(entry, prompt_keywords, use_kw):
            # 性能护栏：不为该 excluded 分支调 score()/_hit_keywords()——这是大语料下
            # 数量占绝对主体的分支，逐篇多算一遍会把 O(N) 打分主循环单趟开销翻倍，顶穿
            # 当时 tests/integration/test_perf.py 的 300ms 预算（见 EntryDecision.dedup 上方
            # 性能护栏注释）。total/hits 用占位值，topical(t) 仍是真实值。
            excluded.append(EntryDecision(
                path=path, topical=t, total=0.0, hits=[],
                admitted=False, admit_arm="", dedup="",
            ))
            continue
        admit_arm = "topical" if t >= min_topical else "keyword_bypass"
        admitted.append(EntryDecision(
            path=path, topical=t, total=_total(),
            hits=_hit_keywords(entry, prompt_keywords),
            admitted=True, admit_arm=admit_arm, dedup="",
        ))

    admitted.sort(key=lambda ed: (-ed.total, -active_entries[ed.path].mtime))

    # 全文主候选选择：资格与排序语义见 select_fulltext（决策层与渲染层共用单点）。
    fulltext_path: str | None = None
    fulltext_arm = ""
    winner = select_fulltext(
        ((ed.topical, ed.total, ed.hits, ed) for ed in admitted), ft_topical) if auto_fulltext else None
    if winner is not None:
        fulltext_path = winner.path
        fulltext_arm = f"topical>={ft_topical}+strong_evidence"

    return Decision(
        admitted=admitted, excluded=excluded, fulltext_path=fulltext_path,
        fulltext_arm=fulltext_arm, any_relevant=any_relevant, relaxed=relaxed,
        gate_reason="",
    )
