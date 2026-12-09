#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vault-loader 指标分析器。读本机 metrics，出报表；支持 near-miss 抽样标注。

报表可能被喂进模型上下文，而笔记路径是不可信外部输入 —— 故默认只显示路径 hash，
并在报表顶部带隔离声明。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

# 确保能 import 同级模块（direct `python analyze_metrics.py` 调用时 scripts/ 本身
# 不在 sys.path 上，需先把父目录 skills/vault-loader/ 插入，与 session_start_load.py/
# prompt_submit_load.py/migrate_config.py 同一约定）；pytest 场景下已由 rootdir 提供，
# insert 是幂等的。
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts import _metrics
from scripts._annotations import (  # noqa: F401 — 再导出，既有调用点与测试按原名使用
    DEFAULT_KIND, KINDS, VERDICTS, _normalize_context_ids, annotations_path,
    load_annotations, save_annotation,
)
from scripts._decision import USER_EXCLUDED
from scripts._entrypoint import INTERACTIVE_ENTRYPOINTS
from scripts._output import INJECTION_NOTICE, sanitize_injected_text


def load_records(home: Path) -> Iterator[dict]:
    """**流式**产出全部会话记录。坏行必须计数并经 stderr 报出，不能静默跳过。

    同一 session 被多进程并发写同一文件会产生撕裂行（实测丢失 31%~34%）——
    这是已知且刻意接受的限制（加锁的代价大于收益，且 metrics 是侧信道）。
    但「静默跳过」会让数据损坏完全不可见，与 prune_expired 走 stderr 的既有惯例
    也不一致。

    **返回生成器而非 list（P3 修复）**：旧实现把全部历史记录堆进一个 list 再返回，
    终审实测 90 session x 20 条宽记录（105 MB）耗时 **7032 ms、峰值内存 574 MB**
    （对照 30 session x 5 条窄记录仅 7.1 ms / 0.49 MB）。`--report`/`--review`
    是用户交互命令，随保留期内的使用量单调恶化且无自然上限。改成逐行 yield 后
    峰值只取决于「单条记录 + 消费端聚合器」，与语料总量无关。
    **逐行读而非 `read_text().splitlines()`**：后者仍会把整个文件读进内存，
    单个大文件就能把峰值顶上去，等于只流式了一半。

    **坏行汇总在迭代结束时报出**——生成器没有「返回前」这个时机。代价是消费端
    若提前 break 就收不到该提示；现有两个消费端（`summarize` / `sample_near_miss`）
    都会完整迭代，故不受影响。

    **只扫 `_metrics.event_month_dirs` 返回的真实事件目录，不用 `rglob("*.jsonl")`
    扫全树**（H1 修复）：旧实现会把顶层 `annotations.jsonl`（人工标注，`--review`
    产生，同样带 `_schema` 字段）当成事件文件一起统计——标注记录没有 `gate` 字段，
    `summarize()` 里 `gate[r.get("gate") or "ok"]` 会把每条标注都记成一次成功召回，
    用户越积极标注、报表越失真，与功能目的正相反。
    """
    skipped = 0
    coerced = 0
    dropped_ver = 0
    for d in _metrics.event_month_dirs(home):
        for f in sorted(d.glob("*.jsonl")):
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for line in fh:                      # 逐行，不把整个文件物化
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            r = json.loads(line)
                        except json.JSONDecodeError:
                            skipped += 1
                            continue
                        if not isinstance(r, dict):
                            skipped += 1
                            continue
                        if r.get("_schema") not in SUPPORTED_SCHEMAS:
                            dropped_ver += 1
                            continue
                        coerced += _drop_bad_numeric_fields(r)
                        coerced += _drop_bad_list_elements(r)
                        yield r
            except OSError:
                continue
    if skipped:
        print(f"[vault-loader] 跳过 {skipped} 行损坏记录"
              f"（同一 session 并发写会产生撕裂行，属已知限制）", file=sys.stderr)
    if coerced:
        print(f"[vault-loader] 丢弃 {coerced} 个非法值"
              f"（顶层数值字段整键删除、list 字段逐元素剔除；手工编辑或磁盘异常所致，"
              f"记录其余部分照常统计）",
              file=sys.stderr)
    if dropped_ver:
        print(f"[vault-loader] 丢弃 {dropped_ver} 条 schema 版本不受支持的记录"
              f"（当前支持 {sorted(SUPPORTED_SCHEMAS)}）", file=sys.stderr)


# 受支持的落盘 schema 版本集合。**不是 `== _metrics.SCHEMA` 严格相等**：
#
# `_metrics.py` 的 schema 演进约定写着「bump 必须同步给 load_records 加一条
# 『丢弃了 N 条旧版本记录』的 stderr 提示」——这条同步工作从约定确立那天起就没做，
# 于是 bump 的实际代价被固定成「**静默**丢弃全部历史」。结果是一个自我强化的棘轮：
# 每次演进都只能再加一个可选字段绕开它，下次绕开的成本更低、修复的动机更弱，
# `SCHEMA` 永远停在 1，任何需要**语义变更**（而非加字段）的演进都无路可走。
#
# 改成受支持集合 + 计数报出之后：今天行为完全不变（集合只有 {1}），
# 但 bump 时只需往集合里加一个版本号，历史记录不再静默消失。
SUPPORTED_SCHEMAS = frozenset({1, 2})


# 顶层数值字段。值非数值时**删键**而不是置 0：下游用 `"inj_chars" in r` 判存在，
# 置 0 会把「这条记录写于加字段之前」和「它真的是 0」混成同一个值。
_NUMERIC_TOP_FIELDS = ("n_admitted", "inj_chars", "n_excluded", "ts",
                       "n_topic_words", "pinned_injected", "n_topic_extracted",
                       "n_pool", "n_pool_proj", "user_pinned_injected",
                       # 2.4.0 精排（spec 2026-10-13 §12）
                       "n_supp_gen", "n_supp_drop_stale", "n_supp_drop_recheck", "n_supp_delivered",
                       "n_supp_late_delivered", "bytes_sent", "n_fine_done", "n_fine_fail", "llm_none",
                       "n_echo_mismatch", "n_catalog", "n_catalog_dropped", "n_summary_layer",
                       "n_vault_reads", "n_vault_reads_injected", "fmt", "pin_max", "supp_max")


def _drop_bad_numeric_fields(r: dict) -> int:
    """就地删掉值不可转成数的顶层字段，返回删除个数。

    **为什么必须有这一道**：`load_records` 原本只校验 `isinstance(r, dict)` 与
    `_schema` 相等，字段级类型一概不管，而消费侧到处是裸 `int()`/`float()`。
    实测把一条记录的 `inj_chars` 改成字符串，`--report` 直接 `exit=1`、
    **stdout 完全为空**——同文件里的合法记录连同上千条历史一起拿不到，用户看到的是
    Python 堆栈而不是「跳过 N 行损坏记录」。`--report` 恰恰是排障入口。

    同模块的 `load_annotations` 早已按「逐字段校验 + 计数 + stderr 报出」处理同类文件，
    这里补齐的是两套标准里缺的那半。撕裂行由 `JSONDecodeError` 分支接住，与本函数无关。
    """
    dropped = 0
    for k in _NUMERIC_TOP_FIELDS:
        if k not in r:
            continue
        v = r[k]
        if (isinstance(v, bool) or not isinstance(v, (int, float))
                or not math.isfinite(v)):
            # bool 是 int 的子类，但 `inj_chars: true` 显然是坏值，不该当 1 用。
            # `math.isfinite` 这一半是补的：`isinstance(float('inf'), float)` 为 True，
            # 非有限浮点原本能**穿过**本函数，而 `json.loads` 默认就接受 `Infinity`
            # 与 `1e999`。下游 `int(inf)` 抛 `OverflowError`（`int(nan)` 抛
            # `ValueError`），`summarize` 在 `main` 里是裸调用 ⇒ 整份 `--report`
            # exit=1、stdout 全空，正是本函数 docstring 写下的那个反目标。
            del r[k]
            dropped += 1
    return dropped


_LIST_TOP_FIELDS: dict[str, tuple] = {
    "llm_pinned": (str,),
    "user_pinned": (str,),
    "llm_pinned_rank": (int, type(None)),
    "llm_pinned_dedup": (str, type(None)),
    "topic_extracted_h": (str,),
    # 2.4.0 精排：本轮投递的补充、主模型 Read 过的 vault 笔记（相对路径）、降级枚举码
    "supp_shown": (str,),
    "vault_reads": (str,),
    "degraded": (str,),
}


# 三个逐位对应的对账列表（`llm_pinned[i]` / `llm_pinned_rank[i]` / `llm_pinned_dedup[i]` 说的是同一篇）：
# 清洗必须**按位置联动**——任一列表在位置 i 坏，三个列表的位置 i 一起丢；各自独立缩短会让清洗后的
# 下标错位，`_acc_pin` 按下标配对 rank 与 dedup 时静默失真（post-review A-L6）。
_ALIGNED_PIN_FIELDS = ("llm_pinned", "llm_pinned_rank", "llm_pinned_dedup")


def _drop_bad_list_elements(r: dict) -> int:
    """list 型顶层字段清洗：坏元素丢元素、不丢整条记录（security L3 / impact L1）。
    与 `_drop_bad_numeric_fields` 分开：那道守卫的语义是「删键」，这里是「删元素」。
    非 list 整键删；`_ALIGNED_PIN_FIELDS` 三个列表按位置联动删，其余列表逐元素删。"""
    dropped = 0
    for k in _LIST_TOP_FIELDS:
        v = r.get(k)
        if v is not None and not isinstance(v, list):
            del r[k]
            dropped += 1
    present = [k for k in _ALIGNED_PIN_FIELDS if isinstance(r.get(k), list)]
    if present:
        n = max(len(r[k]) for k in present)

        def _ok(k: str, i: int) -> bool:
            v = r[k]
            return i < len(v) and isinstance(v[i], _LIST_TOP_FIELDS[k]) and not isinstance(v[i], bool)

        keep = [i for i in range(n) if all(_ok(k, i) for k in present)]
        for k in present:
            dropped += len(r[k]) - len(keep)
            r[k] = [r[k][i] for i in keep]
    for k, types in _LIST_TOP_FIELDS.items():
        if k in _ALIGNED_PIN_FIELDS:
            continue
        v = r.get(k)
        if isinstance(v, list):
            kept = [x for x in v if isinstance(x, types) and not isinstance(x, bool)]
            dropped += len(v) - len(kept)
            r[k] = kept
    return dropped


class _Acc:
    """`summarize` 的累加器。

    **为什么拆成 `_Acc` + 三个 `_acc_*`**：拆之前 `summarize` 是单个 95 行、
    圈复杂度 37 的循环体，同时维护 6 个 Counter + 7 个标量。它是本文件复杂度
    第一（第二名 24），而本轮两处口径分叉（判据未走单点、两榜总体不一致）
    恰恰都发生在这个函数里 —— 可读性下降与缺陷密度在这里是因果关系，不是巧合。

    **不能拆成「各自遍历 records 的多个函数」**：`load_records` 返回生成器且
    刻意不物化（P3 修复：旧实现在 105 MB 语料上实测 7032 ms / 峰值 574 MB）。
    所以拆的是「每条记录如何贡献到累加器」，遍历仍然只有一趟。
    """
    __slots__ = ("arm", "gate", "near", "near_dedup", "suppressed",
                 "max_notes_seen", "src_dist", "n", "n_ok", "n_admitted",
                 "ft", "n_legacy_near", "inj_chars", "inj_n",
                 "dedup_full", "n_dedup_full", "n_dedup_legacy",
                 "n_pre_epoch", "ft_by_threshold", "ss_n", "ss_inj_chars",
                 "topic_rounds", "topic_words_sum", "topic_field_n",
                 "topic_off_n", "pin_rounds", "pin_injected_sum", "pin_n",
                 "pin_rank_top3", "pin_rank_top10", "pin_rank_missing",
                 "pin_field_n", "pin_off_n", "pin_dedup_n", "pin_user_excluded_n",
                 "pool_n", "pool_sum", "pool_proj_n", "pool_proj_sum", "pool_proj_rounds",
                 "skip_on_n",
                 "fine_field_n", "fine_off_n", "fine_done_sum", "llm_none_sum",
                 "supp_gen_sum", "supp_drop_stale_sum", "supp_drop_recheck_sum",
                 "supp_delivered_sum", "supp_late_sum", "echo_mismatch_sum",
                 "catalog_n", "catalog_sum", "catalog_dropped_sum", "catalog_dropped_rounds",
                 "summary_layer_sum", "vault_reads_sum", "vault_reads_injected_sum",
                 "degraded", "diagnostics", "fine_calls_by_session", "bytes_by_session",
                 "fine_fail_sum", "fine_on_n", "fine_supp_only_n", "fine_noacct_n",
                 "supp_on_n", "supp_off_n", "catalog_on_n", "catalog_off_n")

    def __init__(self) -> None:
        self.arm: Counter = Counter()
        self.gate: Counter = Counter()
        self.near: Counter = Counter()
        self.near_dedup: Counter = Counter()
        self.suppressed: Counter = Counter()
        self.max_notes_seen: Counter = Counter()
        self.src_dist: Counter = Counter()
        self.n = self.n_ok = self.n_admitted = self.ft = 0
        self.n_legacy_near = self.inj_chars = self.inj_n = 0
        # session_topic 生效率。`topic_field_n` 是**携带该字段的**记录数，
        # 不是全部记录数：落盘该指标之前的旧记录不进分母，否则生效率会被
        # 历史数据永久稀释、这栏刚上线就失去判别力。
        self.topic_rounds = self.topic_words_sum = self.topic_field_n = 0
        self.topic_off_n = 0        # 显式关闭该功能的轮次，单独计、不进生效率分母
        # 配了 skip_slash_commands 却**没命中**的轮次（命中的走 gate 记录、不经 build_record）。
        # 与 gate 分布里的 skipped_slash_command 组合，才能把「配了但从未生效」
        # 与「压根没配过」分开 —— 前者是本功能唯一会静默死掉的形态。
        self.skip_on_n = 0
        # 全量成因计数（新记录）与被截断窗口口径（旧记录）严格分开：混算既不是
        # 全量也不是窗口，而两者的 dedup 占比实测差一个数量级以上。
        self.dedup_full: Counter = Counter()
        self.n_dedup_full = self.n_dedup_legacy = self.n_pre_epoch = 0
        self.ft_by_threshold: dict = {}
        # SessionStart 通道单独计，绝不并入 UPS 的任何指标（见
        # _metrics.build_session_start_record 的隔离说明）。
        self.ss_n = self.ss_inj_chars = 0
        # LLM 点名 vs 机械排名对账（spec §2.5）。`pin_field_n` / `pin_off_n` 与 topic 那对同构：
        # 前者是携带 `pinned_injected` 的轮次数（分母），后者是 `pin_on=False` 的轮次数（不进分母）。
        self.pin_rounds = self.pin_injected_sum = self.pin_n = 0
        self.pin_rank_top3 = self.pin_rank_top10 = self.pin_rank_missing = 0
        self.pin_field_n = self.pin_off_n = self.pin_dedup_n = self.pin_user_excluded_n = 0
        # 首轮候选池构成（1B-H-1）：只有触发提炼的那一轮带字段。
        self.pool_n = self.pool_sum = self.pool_proj_n = self.pool_proj_sum = self.pool_proj_rounds = 0
        # LLM 精排（2.4.0，spec §12）。`fine_field_n` 是带精排字段的记录数；`fine_on=False` 的单独计、
        # 不进分母（与 topic_on / pin_on 同一三态口径）。每会话调用次数与累计外发按 session 聚合，
        # 规模随会话数有界，不物化 records。
        self.fine_field_n = self.fine_off_n = self.fine_done_sum = self.llm_none_sum = 0
        self.supp_gen_sum = self.supp_drop_stale_sum = self.supp_drop_recheck_sum = 0
        self.supp_delivered_sum = self.supp_late_sum = self.echo_mismatch_sum = 0
        self.catalog_n = self.catalog_sum = self.catalog_dropped_sum = self.catalog_dropped_rounds = 0
        self.summary_layer_sum = self.vault_reads_sum = self.vault_reads_injected_sum = 0
        self.degraded: Counter = Counter()
        self.diagnostics = Counter()
        self.fine_calls_by_session: dict = {}
        self.bytes_by_session: dict = {}
        # `n_fine_done` 是并账的调用数、含失败的，失败数单独累加
        self.fine_fail_sum = 0
        # 带精排字段的记录按形态拆开：完整决策记录（`fine_on=true`）、2.4.0 开发期的旧 supp_only 记录（闸门轮投递
        # 补充时的形态，无 `fine_on`，生产者已删除）；
        # 完整记录里没有 `n_fine_done` 的（dry_run 轮、精排状态读取失败的轮不记精排计数）单独计
        self.fine_on_n = self.fine_supp_only_n = self.fine_noacct_n = 0
        # 补充 / 目录层两个子开关（记录自描述字段），用来把「已关闭」与「开着却没产生」分开
        self.supp_on_n = self.supp_off_n = self.catalog_on_n = self.catalog_off_n = 0


def _acc_gate_and_admitted(r: dict, a: _Acc) -> None:
    """闸门分布、入选臂、候选池计数，以及两个自描述配置字段。"""
    g = r.get("gate") or "ok"
    a.gate[g] += 1
    if r.get("skip_on"):
        a.skip_on_n += 1
    if g == "ok":
        a.n_ok += 1

    # 来源分布。**这是黑名单判据的自观测**：`_is_human_src` 默认放行，若 harness
    # 日后开始下发一个新的自动化来源值（`agent` / `slash_command` / …），它会静默
    # 进入 `--review` 的人类标注池，没有任何信号。把分布打进报表，至少让「src 从
    # 恒空变成有值」这件事第一时间可见 —— 上一次正是因为没人看得见这个字段的真实
    # 取值，白名单判据才空转了整整 8 天没被发现。
    src = r.get("src")
    if isinstance(src, str):
        a.src_dist[src or "(空)"] += 1

    # 渲染层配置随记录落盘（自描述），报表据此说「实际渲染几篇」而不是硬编码默认值。
    # 用 Counter 而非取单值：该配置可能在样本期内被改过，多值时报表要如实说明。
    mn = r.get("max_notes")
    if isinstance(mn, int) and not isinstance(mn, bool) and mn > 0:
        a.max_notes_seen[mn] += 1

    if "n_admitted" in r and "arm_counts" in r:
        a.n_admitted += int(r.get("n_admitted") or 0)   # 顶层字段已由 load_records coerce
        ac = r.get("arm_counts")
        # arm_counts 是嵌套 dict，不在 _NUMERIC_TOP_FIELDS 的覆盖范围内，
        # 单独兜住：非 dict 直接跳过，值非数值当 0（该臂这一轮不计）。
        for arm_name, cnt in (ac if isinstance(ac, dict) else {}).items():
            if isinstance(cnt, bool) or not isinstance(cnt, (int, float)):
                continue
            a.arm[arm_name if isinstance(arm_name, str) and arm_name else "?"] += int(cnt)
    else:
        for x in r.get("admitted") or []:
            if not isinstance(x, dict):
                continue
            a.arm[x.get("arm") or "?"] += 1
            a.n_admitted += 1


def _acc_cost(r: dict, a: _Acc) -> None:
    """代价面：全文注入次数与注入正文字符数。"""
    if (r.get("ft") or {}).get("path"):
        a.ft += 1
    # 注入正文长度：**用 `in` 判存在而非 `.get(..., 0)`** —— 后者会把「写于加
    # 字段之前的旧记录」与「本轮真的零注入」混成同一个 0，把均值系统性拉低。
    # 与 `_acc_near_miss` 对 dedup 的三态处理同一惯例。
    if "inj_chars" in r:
        a.inj_chars += int(r.get("inj_chars") or 0)
        a.inj_n += 1


def _acc_near_miss(r: dict, a: _Acc) -> None:
    """三组 near-miss 统计。**三者的总体口径在这一个函数里说清**，别再分散。

    - `near`（真·擦肩榜）：只认新格式记录，且走 `scorelow_entries` 施加 topical 下限
    - `suppressed`（对照榜）：同样只认新格式记录 —— 两榜并排才当得起「对照」
    - `near_dedup`（成因分布）：**刻意保持全量口径**，它回答「excluded 都因为什么
      落榜」，本就该看全部数据；这个不对称由报表文案标明
    """
    # 榜单只认生成侧已排除去重条目的 near_miss_scorelow；旧记录只计数、不入榜。
    # 理由见 _metrics.scorelow_entries：旧记录的 near_miss 样本在 top-k 截断阶段
    # 就被高 topical 的去重条目挤占（39% 的轮次一条 score-low 都没留下），
    # 对它做过滤只会得到有系统性偏斜的残差。
    #
    # **必须走 `scorelow_entries` 而不是内联读裸键**：上一版这里内联了一份，
    # 于是 NUDGE_TOPICAL_FLOOR 在榜单上完全失效——topical=0 的笔记照样进榜，
    # 而榜首表头写的正是「调 tags/keywords 可能救回来」。同一个抽象被声明为
    # 「三个消费者的单点」却只有 1/3 在用，这是本轮 High finding 的成因。
    # 全量成因计数优先：`near_miss` 是按 topical 降序取 top-k 的截断样本
    # （实测采样率 1.38%、100% 的轮次都在截断），而 dedup 条目 topical 天然更高，
    # 于是窗口内 dedup 占比 45% vs 真实量级约 1%。有 dedup_counts 就用它。
    dc = r.get("dedup_counts")
    if isinstance(dc, dict):
        a.n_dedup_full += 1
        for _k, _v in dc.items():
            if isinstance(_v, int) and not isinstance(_v, bool) and isinstance(_k, str):
                a.dedup_full[_k] += _v      # 原样保留写端 key，标签映射在渲染层
    elif r.get("near_miss"):
        a.n_dedup_legacy += 1

    is_new = isinstance(r.get("near_miss_scorelow"), list)
    if is_new:
        for p, _t in _metrics.scorelow_entries(r):
            a.near[p] += 1
    elif r.get("near_miss"):
        a.n_legacy_near += 1

    for nm in r.get("near_miss") or []:
        if not isinstance(nm, dict):
            continue              # 手工改坏的 jsonl：跳过该条，不让 CLI 崩
        # 三态必须分清：缺键=写于加字段之前；""=打分不够；其余=被去重抑制
        # （即其实已经成功召回过，不该算「擦肩而过」）。用 `in` 而非真值判断
        # ——"" 是合法取值，真值判断会把它并进「未知」。
        if "dedup" not in nm:
            a.near_dedup["未知(旧记录)"] += 1
            continue
        d = nm["dedup"]
        if not isinstance(d, str):
            continue              # dedup 被改成 list/dict 会让 Counter 抛 unhashable
        a.near_dedup[d or "打分不够"] += 1
        # **对照榜收敛到新记录**：它与真·擦肩榜并排渲染、表头写着「对照」，读者会拿
        # 两栏计数直接相比。而真·擦肩榜排除旧记录、对照榜若跨新旧就是
        # apples-to-oranges —— 真实数据上更极端：新格式记录为 0 时一栏全空、另一栏
        # 全满，读者的自然结论「我没有擦肩笔记」恰好是错的。
        if (is_new and d and d != USER_EXCLUDED
                and isinstance(nm.get("path"), str) and nm["path"]):
            a.suppressed[nm["path"]] += 1


def _acc_epoch_and_threshold(r: dict, a: _Acc) -> None:
    """埋点时代切分 + 全文注入率按阈值制度分组。

    **时代判据**：有 `src` 键（走到打分的新记录）或 gate 非空（被拦的新记录）。
    gate 埋点上线之前，被闸门拦下的轮次**一条都不落盘**，把那段时期的记录计入
    分母会系统性抬高「走到打分」的占比（真实语料实测 +6.5 个百分点）。不能只判
    `"src" in r`——被拦的新记录只写 5 个键、不含 src。
    实测该组合判据在 1625 条真实记录上仅 2 条边界模糊（0.15%，0.9.0 部署过渡期）。

    **阈值分组**：`fulltext_topical_threshold` 在样本期内由 6 改成 10，两期实测
    全文注入率 65.4% vs 40.1%，而合并值 45.9% 不描述任何一个时期。
    """
    if not (("src" in r) or r.get("gate")):
        a.n_pre_epoch += 1
    if r.get("gate"):
        return                      # 被拦的轮次不参与全文注入率
    ftt = r.get("ft_topical")
    key = f"{float(ftt)}" if isinstance(ftt, (int, float)) and not isinstance(
        ftt, bool) else "(未记录)"
    slot = a.ft_by_threshold.setdefault(key, [0, 0])
    slot[0] += 1
    if isinstance(r.get("ft"), dict) and r["ft"].get("path"):
        slot[1] += 1


def _acc_topic(r: dict, a: _Acc) -> None:
    """session_topic 的生效率。

    只看「本轮读到几个主题词」，不看它有没有把某篇推过闸门——后者要在这里重算一遍
    `_prompt_topical_hits` 的判据，等于把判据抄成两份。生效率恒 0 已经足以定性
    「层 3 没在工作」，而那正是这栏要回答的问题。
    """
    if r.get("topic_on") is False:
        # 显式关闭（或 dry_run）的轮次单独计。旧记录没有这个键 ⇒ `.get()` 得 None，
        # 不等于 False ⇒ 照旧走下面的分母，向后兼容。
        a.topic_off_n += 1
        return
    v = r.get("n_topic_words")
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        # 走到这里只剩两种可能：**旧记录**（没有这个键），或坏值已被
        # `_drop_bad_numeric_fields` 删键 —— 后者已在那里计数并经 stderr 报出。
        # 刻意**不**在这里另写一份坏值判据：`n_topic_words` 是顶层数值字段，
        # 清洗归 `_NUMERIC_TOP_FIELDS` 单点管。就地重写会让 `true` 被 `int()`
        # 吃成 1（把「一次都没生效」这条告警整个换掉），也会让 `"abc"` 静默漏出
        # 分母而无任何计数 —— 两种口径分叉都实测过。
        return
    n = int(v)
    a.topic_field_n += 1
    if n > 0:
        a.topic_rounds += 1
        a.topic_words_sum += n


def _acc_pin(r: dict, a: _Acc) -> None:
    """pinned 注入量与 LLM 点名 vs 机械排名对账（spec §2.5）。

    **三态分开（1A-M1 / 1B-M-2）**：`pin_on is False` 的轮次单独计、不进分母；携带
    `pinned_injected`（含 0）的轮次计入分母 `pin_field_n`；旧记录两者都没有、不计。
    修复前三态渲染逐字相同且写着「功能未启用」——而「开着却一次都没点名」正是这条功能
    静默死掉的形态。

    **`rk` 类型防御，镜像 `_acc_topic` 的风格**：`summarize` 是公开函数，本任务
    自己的测试就直接手搭 dict 调它（绕过 `load_records` 的 `_drop_bad_list_elements`
    清洗）；reviewer 复现 `am._acc_pin({'pinned_injected': 1,
    'llm_pinned_rank': ['x']}, am._Acc())` 会因 `'x' <= 3` 抛 `TypeError`。
    经 `load_records` 正常管线的记录里 `rk` 只会是 `int`/`None`，本函数仍按
    「不信任输入」处理——非法类型跳过且不计入 `pin_n`（与 `_acc_topic` 对坏
    `n_topic_words` 直接 `return` 而不计入分母同一惯例）。

    rank 为 None 时按逐位对应的 `llm_pinned_dedup` 分两桶（终审 I-3）：有去重成因的是
    「被跨轮去重压掉」（曾以摘要/全文注入过，不是没召回），没有的才是「不在本轮 admitted」。
    """
    if r.get("pin_on") is False:
        # 显式关闭（session_pin_enabled=false / session_pin_max=0 / session_topic=false）的轮次。
        # 旧记录没有这个键 ⇒ None ≠ False ⇒ 照旧走下面（与 `_acc_topic` 的 topic_on 同形态）。
        a.pin_off_n += 1
        return
    v = r.get("pinned_injected")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        a.pin_field_n += 1              # 分母：本轮确实走到了 pinned 渲染（含 0 篇）
        if int(v) > 0:
            a.pin_rounds += 1
            a.pin_injected_sum += int(v)
    ranks = r.get("llm_pinned_rank")
    dedup = r.get("llm_pinned_dedup")
    dedup = dedup if isinstance(dedup, list) else []
    if isinstance(ranks, list):
        for i, rk in enumerate(ranks):
            if rk is None:
                a.pin_n += 1
                d_i = dedup[i] if i < len(dedup) else None
                if d_i == USER_EXCLUDED:
                    a.pin_user_excluded_n += 1        # 用户本会话排除，不是「曾注入过」
                elif isinstance(d_i, str) and d_i:
                    a.pin_dedup_n += 1
                else:
                    a.pin_rank_missing += 1
            elif isinstance(rk, int) and not isinstance(rk, bool):
                a.pin_n += 1
                if rk <= 3:
                    a.pin_rank_top3 += 1
                    a.pin_rank_top10 += 1
                elif rk <= 10:
                    a.pin_rank_top10 += 1
            # 其它类型（裸调 summarize 未经 load_records 清洗时才可能出现）跳过且不计入 pin_n


def _acc_pool(r: dict, a: _Acc) -> None:
    """首轮候选池构成（1B-H-1）。只有触发提炼的那一轮带 `n_pool`/`n_pool_proj`，其余记录不计。
    坏值清洗归 `_NUMERIC_TOP_FIELDS` 单点，这里只做类型守卫、不另写判据。"""
    v = r.get("n_pool")
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return
    a.pool_n += 1
    a.pool_sum += int(v)
    pj = r.get("n_pool_proj")
    if isinstance(pj, (int, float)) and not isinstance(pj, bool):
        a.pool_proj_n += 1           # 分母：本轮确实算过项目片（pin 关闭的纯 admitted 池不落该键，不进分母）
        a.pool_proj_sum += int(pj)
        if int(pj) > 0:
            a.pool_proj_rounds += 1


# (记录字段, 累加器属性)：逐轮求和的精排计数
_FINE_SUM_FIELDS = (
    ("n_fine_done", "fine_done_sum"), ("n_fine_fail", "fine_fail_sum"), ("llm_none", "llm_none_sum"),
    ("n_supp_gen", "supp_gen_sum"), ("n_supp_drop_stale", "supp_drop_stale_sum"),
    ("n_supp_drop_recheck", "supp_drop_recheck_sum"), ("n_supp_delivered", "supp_delivered_sum"),
    ("n_supp_late_delivered", "supp_late_sum"), ("n_echo_mismatch", "echo_mismatch_sum"),
    ("n_summary_layer", "summary_layer_sum"), ("n_vault_reads", "vault_reads_sum"),
    ("n_vault_reads_injected", "vault_reads_injected_sum"),
)
_FINE_MARK_FIELDS = tuple(k for k, _ in _FINE_SUM_FIELDS) + ("fine_on", "n_catalog", "supp_shown")


def _finite(v) -> bool:
    """类型守卫，不是第二套清洗：坏值清洗归 `_NUMERIC_TOP_FIELDS`（经 `load_records`）；
    这里只挡「裸调 summarize、未经 load_records」时的 bool / 非数 / 非有限值（同 `_acc_pin` 惯例）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _acc_fine(r: dict, a: _Acc) -> None:
    """LLM 精排的调用、补充漏斗、目录层、vault 读取与降级码（spec §12）。

    `fine_on` 只决定**轮数分母**：关闭的轮次计入 `fine_off_n`、不进 `fine_field_n`，但它带着的计数照常求和——
    中途关闭的那一轮仍会并账此前在途调用的统计（外发字节、失败数、降级码），丢掉它们等于少报已发生的外发。"""
    off = r.get("fine_on") is False
    if off:
        a.fine_off_n += 1
    elif not any(k in r for k in _FINE_MARK_FIELDS):
        return                      # 2.4.0 之前的旧记录：不进分母
    else:
        a.fine_field_n += 1
        if r.get("fine_on") is True:
            a.fine_on_n += 1
            if not _finite(r.get("n_fine_done")):
                a.fine_noacct_n += 1        # 没有精排计数：dry_run 轮、精排状态读取失败的轮（`_annotate_fine` 不跑）
        elif "fine_on" not in r:
            a.fine_supp_only_n += 1         # 2.4.0 开发期的旧 supp_only 记录：带补充字段、不带 `fine_on` 与调用统计
        for flag, on_attr, off_attr in (("supp_on", "supp_on_n", "supp_off_n"),
                                        ("catalog_on", "catalog_on_n", "catalog_off_n")):
            v = r.get(flag)
            if v is True:
                setattr(a, on_attr, getattr(a, on_attr) + 1)
            elif v is False:
                setattr(a, off_attr, getattr(a, off_attr) + 1)
    for src, dst in _FINE_SUM_FIELDS:
        v = r.get(src)
        if _finite(v):
            setattr(a, dst, getattr(a, dst) + int(v))
    v = r.get("n_catalog")
    if _finite(v) and int(v) > 0:
        # 只数「本轮并账了带目录层的调用」的轮次：真实完整记录在每个精排轮上都带 `n_catalog`，
        # 没有统计出队的轮次落的是 0，计进分母会把「目录层均 N 篇」稀释成每轮均值而不是每次调用的量级
        a.catalog_n += 1
        a.catalog_sum += int(v)
    v = r.get("n_catalog_dropped")
    if _finite(v) and int(v) > 0:
        a.catalog_dropped_sum += int(v)
        a.catalog_dropped_rounds += 1
    sess = r.get("session")
    done = r.get("n_fine_done")
    # 关闭的轮次只有带着在途调用统计时才进会话聚合：否则一个全程关着精排的会话会凭空多出一个「0 次」
    if isinstance(sess, str) and sess and (not off or _finite(done)):
        a.fine_calls_by_session[sess] = (a.fine_calls_by_session.get(sess, 0)
                                         + (int(done) if _finite(done) else 0))
        b = r.get("bytes_sent")         # 会话累计值：取每会话最大的那一轮
        if _finite(b):
            a.bytes_by_session[sess] = max(a.bytes_by_session.get(sess, 0), int(b))
    if isinstance(r.get("fine_diagnostics"), list):
        from scripts._fine_state import diagnostic
        for item in r["fine_diagnostics"]:
            if isinstance(item, dict):
                data = diagnostic(item)
                a.diagnostics[" / ".join(data.values())] += 1
    deg = r.get("degraded")
    if isinstance(deg, list):
        for d in deg:
            if isinstance(d, str) and d:
                a.degraded[d] += 1


_CALL_BUCKETS = ("0", "1", "2", "3-5", "6-10", "11-20", ">20")


def _call_bucket(n: int) -> str:
    if n <= 2:
        return str(max(0, n))
    if n <= 5:
        return "3-5"
    if n <= 10:
        return "6-10"
    if n <= 20:
        return "11-20"
    return ">20"


def _acc_to_dict(a: _Acc) -> dict:
    return {
        "n_events": a.n, "n_ok": a.n_ok, "n_admitted": a.n_admitted,
        "ss_n": a.ss_n, "ss_inj_chars": a.ss_inj_chars,
        "dedup_full": dict(a.dedup_full), "n_dedup_full": a.n_dedup_full,
        "n_dedup_legacy": a.n_dedup_legacy, "n_pre_epoch": a.n_pre_epoch,
        "ft_by_threshold": a.ft_by_threshold,
        "arm_dist": dict(a.arm), "gate_dist": dict(a.gate),
        # 分母收敛到 gate=="ok"：闸门早退的轮次压根没走到全文判定，把它们计进
        # 分母会稀释出一个既不是「注入率」也不是「命中率」的数（实测 36.2% vs 48.7%）。
        "fulltext_rate": (a.ft / a.n_ok) if a.n_ok else 0.0,
        "n_fulltext": a.ft,
        "inj_chars_total": a.inj_chars, "inj_chars_n": a.inj_n,
        "near_miss_top": a.near.most_common(20),
        "near_miss_suppressed_top": a.suppressed.most_common(10),
        "n_legacy_near_records": a.n_legacy_near,
        "max_notes_dist": dict(a.max_notes_seen),
        "src_dist": dict(a.src_dist),
        "topic_rounds": a.topic_rounds,
        "topic_words_sum": a.topic_words_sum,
        "topic_field_n": a.topic_field_n,
        "topic_off_n": a.topic_off_n,
        "skip_on_n": a.skip_on_n,
        "near_miss_dedup_dist": dict(a.near_dedup),
        "pin_rounds": a.pin_rounds,
        "pin_injected_sum": a.pin_injected_sum,
        "pin_n": a.pin_n,
        "pin_rank_top3": a.pin_rank_top3,
        "pin_rank_top10": a.pin_rank_top10,
        "pin_rank_missing": a.pin_rank_missing,
        "pin_field_n": a.pin_field_n,
        "pin_off_n": a.pin_off_n,
        "pin_dedup_n": a.pin_dedup_n,
        "pin_user_excluded_n": a.pin_user_excluded_n,
        "pool_n": a.pool_n,
        "pool_sum": a.pool_sum,
        "pool_proj_n": a.pool_proj_n,
        "pool_proj_sum": a.pool_proj_sum,
        "pool_proj_rounds": a.pool_proj_rounds,
        "fine_field_n": a.fine_field_n, "fine_off_n": a.fine_off_n,
        "fine_done_sum": a.fine_done_sum, "llm_none_sum": a.llm_none_sum,
        "supp_gen_sum": a.supp_gen_sum, "supp_drop_stale_sum": a.supp_drop_stale_sum,
        "supp_drop_recheck_sum": a.supp_drop_recheck_sum,
        "supp_delivered_sum": a.supp_delivered_sum, "supp_late_sum": a.supp_late_sum,
        "echo_mismatch_sum": a.echo_mismatch_sum,
        "catalog_n": a.catalog_n, "catalog_sum": a.catalog_sum,
        "catalog_dropped_sum": a.catalog_dropped_sum,
        "catalog_dropped_rounds": a.catalog_dropped_rounds,
        "summary_layer_sum": a.summary_layer_sum,
        "vault_reads_sum": a.vault_reads_sum,
        "vault_reads_injected_sum": a.vault_reads_injected_sum,
        "fine_calls_dist": dict(Counter(_call_bucket(n) for n in a.fine_calls_by_session.values())),
        "bytes_session_median": (statistics.median(a.bytes_by_session.values())
                                 if a.bytes_by_session else None),
        "degraded_dist": dict(a.degraded), "diagnostics": dict(a.diagnostics),
        "fine_fail_sum": a.fine_fail_sum, "fine_on_n": a.fine_on_n,
        "fine_supp_only_n": a.fine_supp_only_n, "fine_noacct_n": a.fine_noacct_n,
        "supp_on_n": a.supp_on_n, "supp_off_n": a.supp_off_n,
        "catalog_on_n": a.catalog_on_n, "catalog_off_n": a.catalog_off_n,
    }


def summarize(records: Iterable[dict]) -> dict:
    """聚合报表。

    **`n_admitted`/`arm_dist` 优先读落盘的 `n_admitted`/`arm_counts` 标量与字典**
    （P1 修复：`build_record` 现在把 `admitted` 数组截断到 `admitted_k` 条展示样本，
    若仍靠遍历 `r["admitted"]` 累加，截断后的记录会把真实计数**低报**成截断后的
    条数）。这两个字段是 `build_record` 在截断**之前**算好的，覆盖截断造成的信息
    损失。**旧记录**（截断改动前落盘、没有这两个字段）回退到遍历 `admitted` 数组
    ——彼时 `admitted` 未截断，等价于全量，遍历口径与新字段口径一致，不会算错。
    """
    a = _Acc()
    for r in records:        # 单趟、不物化：records 是生成器（P3 修复的硬约束）
        if r.get("channel") == "session_start":
            # 另一条通道：只累加它自己的两个数，**不进** UPS 的任何统计。
            # 缺 channel 键的旧记录落到下面，按 UPS 处理（向后兼容）。
            a.ss_n += 1
            try:
                a.ss_inj_chars += int(r.get("inj_chars") or 0)
            except (TypeError, ValueError):
                pass
            continue
        a.n += 1
        _acc_gate_and_admitted(r, a)
        _acc_cost(r, a)
        _acc_near_miss(r, a)
        _acc_epoch_and_threshold(r, a)
        _acc_topic(r, a)
        _acc_pin(r, a)
        _acc_pool(r, a)
        _acc_fine(r, a)
    return _acc_to_dict(a)


def _stable_path_id(p: str) -> str:
    """跨进程稳定的路径占位 ID，供 `render_report` 默认（隐去路径）分支展示。

    **不用内建 `hash()`**：CPython 对 str 默认开启 hash 随机化
    （`PYTHONHASHSEED` 每进程各异），同一路径在两次独立 `--report` 调用中会显示
    不同 ID，无法跨报表对照，也会让 Task 12 `--review` 的按 ID 标注对不上对象
    （实证：coordinator 两个独立进程对同一路径分别得到 `52960092`/`78863186`）。

    改用 `hashlib.sha1` 前 8 位十六进制——跨进程/跨机器确定性输出，足够避免
    展示层面的常见碰撞。**刻意不加盐**：这个 ID 只是显示占位，不承担隐私职责
    ——真正的隐私边界在 `--show-paths` 开关（默认隐藏、显式选择才展开明文），
    加盐反而会让同一笔记在启用/未启用某次 salt 轮转前后显示不一致，无实际收益。
    """
    return f"#{hashlib.sha1(p.encode('utf-8')).hexdigest()[:8]}"


def _shown_path(p: str, show_paths: bool) -> str:
    """路径的展示形态 —— 所有榜单必须共用这一个出口。

    默认隐去为稳定 ID；`--show-paths` 才展开明文，且**必须**过 `sanitize_injected_text`
    ——报表可能被喂进模型上下文，而笔记路径是不可信外部输入（见模块 docstring）：
    未净化的 path 可嵌换行/控制字符伪造报表行。新增榜单直接 f-string 拼 path 会同时
    退化隐私默认值与净化，两处都无声。
    """
    return sanitize_injected_text(p, keep_newlines=False)[:80] if show_paths \
        else _stable_path_id(p)


def _render_slash_skip(s: dict) -> str | None:
    """`skip_slash_commands` 一行。返回 None 表示「没配过，不渲染」。

    存在的意义是把**「配了但从未生效」**照出来：本功能有一类必然静默失效的场景
    —— 部分 slash 命令 UPS 收到的不是 `/cmd` 原文（2026-09-16 实测，涉 83 个
    session），名单对它们永远不触发，而用户看到的现象与「名单写错了」完全一致，
    会反复改名单也改不通。与 `_render_topic` / `_render_pin` 同构：**只渲染百分比
    等于把「0 意味着坏了」这一步留给读者**，所以这里把话说出来。
    """
    n = s.get("skip_on_n", 0)            # 配了名单、但本轮没命中的轮次
    hit = (s.get("gate_dist") or {}).get("skipped_slash_command", 0)
    if not n and not hit:
        return None                      # 没配过该功能（或全是旧记录），不占版面
    if not hit:
        return (f"skip_slash_commands：配了名单的 {n} 轮**一次都没命中** —— "
                "先确认名单里的命令属于「UPS 能收到 `/cmd` 原文」那一类："
                "`/bug-batch` 这类 skill 型可以拦，而部分命令（如 "
                "`/context-vault:summarize-session`）UPS 收到的不是命令原文，"
                "本机制对它们无效（见 SKILL.md 该键说明），"
                "改用 opt_out_paths 或项目 CLAUDE.md 的 disable 注释")
    return (f"skip_slash_commands：命中并跳过 {hit} 轮"
            f"；另有 {n} 轮配了名单但未命中（正常，说明那些轮不是名单内的命令）")


def _render_topic(s: dict) -> str:
    """session_topic 生效率。**恒 0 必须点破，不能只给个百分比。**

    2026-09-09：该功能默认开一周、每会话付一次 haiku，提炼 18/18 成功却因写读落在
    不同 runtime 命名空间而一次都没被读到。当时报表里没有任何一栏跟它有关，于是
    「开着但完全没工作」这件事没有任何通道能被发现。补这栏时若只渲染 `0.0%`，
    读者仍要自己意识到「0 意味着坏了」——把话说出来才是它存在的意义。
    """
    n = s.get("topic_field_n", 0)
    off = s.get("topic_off_n", 0)
    if not n:
        if off:
            return (f"session_topic：{off} 轮均处于关闭状态"
                    "（relevance.session_topic=false 或 dry_run），不计生效率")
        return "session_topic：无记录携带该字段（落盘该指标之前的旧记录）"
    tail = f"；另有 {off} 轮该功能处于关闭状态，不计入" if off else ""
    hit = s.get("topic_rounds", 0)
    if not hit:
        return (f"session_topic：{hit}/{n} 轮生效 —— **一次都没生效**。"
                "先查 <state>/<runtime>/topics/<项目根hash>.json 里 words 是不是全为空"
                "（2026-09-10 起主题词不再存在 state.json 的 topics 字段里，"
                "那里已被用例断言不存在）："
                "常见成因是提炼子进程与读取端落在不同 runtime 命名空间、"
                "state_ttl_hours 过短、或提炼持续失败。"
                "⚠️ 但每个会话的**首轮**、以及其后约 20s（提炼仍在飞行中）必然为 0，"
                "故「每次只问一两句」的工作负载下低生效率属预期而非故障" + tail)
    return (f"session_topic：{hit}/{n} 轮生效（{hit / n:.1%}），"
            f"生效轮平均 {s.get('topic_words_sum', 0) / hit:.1f} 词{tail}")


def _render_pin(s: dict) -> str:
    """pinned 三态必须分开渲染（1A-M1 / 1B-M-2）：功能关 / 旧记录 / **开着却一次都没点名**。
    第三态是这条功能静默死掉的形态（池坏了、PINNED 行匹配不上、haiku 恒答 NONE）；修复前
    三态输出逐字相同且写着「功能未启用」，把人劝离真正的排查方向。与 `_render_topic` 同构。"""
    field_n, off, n = s.get("pin_field_n", 0), s.get("pin_off_n", 0), s.get("pin_n", 0)
    if not field_n and not n:
        if off:
            return (f"pinned：{off} 轮该功能处于关闭状态（session_pin_enabled=false / "
                    "session_pin_max=0 / session_topic=false），不计")
        return "pinned：无记录携带该字段（落盘该指标之前的旧记录）"
    tail = f"；另有 {off} 轮功能关闭，不计入" if off else ""
    rounds = s.get("pin_rounds", 0)
    if not rounds and not n:
        return (f"pinned：0/{field_n} 轮注入 —— **一次都没点名**。先查 topics 文件里该会话的 pinned "
                "是否为空：常见成因是候选池退化（见下一行「候选池」）、haiku 恒答 NONE、输出格式"
                "漂移致 PINNED 行匹配不上、或点名篇路径超过 256 字符被读端丢弃（pinned 非空却注入 0 时"
                "先查这条）" + tail)
    return (f"pinned：{rounds}/{field_n} 轮注入 {s.get('pin_injected_sum', 0)} 篇；"
            f"LLM 点名 {n} 篇：机械 top-3 内 {s.get('pin_rank_top3', 0)} / top-10 内 "
            f"{s.get('pin_rank_top10', 0)} / 被跨轮去重压掉 {s.get('pin_dedup_n', 0)} / "
            f"用户排除 {s.get('pin_user_excluded_n', 0)} / "
            f"不在本轮 admitted {s.get('pin_rank_missing', 0)}" + tail)


def _render_pool(s: dict) -> str:
    """首轮候选池构成（1B-H-1）。项目笔记片**恒 0 必须点破**——组件 A 退化成纯 admitted 时功能
    照常工作（LLM 仍从 admitted 里点名），输出与健康态无差别，这一行是唯一的信号。"""
    n = s.get("pool_n", 0)
    if not n:
        return "候选池：无记录携带该字段（只有触发提炼的那一轮落盘；或全是落盘该指标之前的旧记录）"
    avg = s.get("pool_sum", 0) / n
    pj_n = s.get("pool_proj_n", 0)
    if not pj_n:
        # pin 关闭的轮次池回落纯 admitted、不算项目片（不落 n_pool_proj）——不是组件 A 坏了（A-M1 路径一）
        return f"候选池：{n} 轮提炼，均 {avg:.0f} 篇（均为 pin 关闭时的纯 admitted 池，不计项目笔记片）"
    pj = s.get("pool_proj_sum", 0)
    if not pj:
        return (f"候选池：{n} 轮提炼，均 {avg:.0f} 篇；其中 {pj_n} 轮算了项目笔记片、**恒为 0** —— 组件 A 未生效。"
                "查 vault 是否有 项目笔记/<仓库名>/ 目录（worktree 内按主仓库名）、"
                "session_topic_project_top_k 是否为 0、或本轮 admitted 实际篇数已 ≥ "
                "session_topic_pool_max（项目片被截光）")
    return (f"候选池：{n} 轮提炼，均 {avg:.0f} 篇，其中项目笔记均 {pj / pj_n:.1f} 篇"
            f"（{s.get('pool_proj_rounds', 0)}/{pj_n} 轮含项目笔记）")


# 关闭的轮次也可能带着此前在途调用的统计（`_acc_fine` 照常求和）：只要这些里有任一非零，就不能只报「已关闭」
_FINE_COUNT_KEYS = ("fine_done_sum", "supp_gen_sum", "supp_drop_stale_sum", "supp_drop_recheck_sum",
                    "supp_delivered_sum", "echo_mismatch_sum", "catalog_sum", "catalog_dropped_sum",
                    "summary_layer_sum", "vault_reads_sum", "degraded_dist", "bytes_session_median")


def _fine_zero_calls_line(s: dict, tail: str) -> str:
    """并账调用数为 0 的那一行。失败的调用同样会计进 `n_fine_done`，所以「连续失败停用」不是 N=0 的原因；
    窗口里只有 2.4.0 开发期的旧 supp_only 记录时它们本就不带调用统计，不能当成「没发出调用」。"""
    full, so, noacct = s.get("fine_on_n", 0), s.get("fine_supp_only_n", 0), s.get("fine_noacct_n", 0)
    if not full:
        return (f"LLM 精排调用：窗口里只有 2.4.0 开发期的旧 supp_only 记录（{so} 条），它们不带调用统计，"
                f"无从统计调用次数{tail}")
    head = f"LLM 精排调用：{full} 轮完整记录里没有并账到任何调用"
    if noacct:
        head += (f"；其中 {noacct} 轮没有精排计数（dry_run 轮、精排状态读取失败的轮不记），"
                 "这些轮不能据此判断精排是否在工作")
    if noacct < full:
        head += ("；其余轮的可能原因：找不到 claude 命令（调用没发出去就停用）、"
                 "relevance.fine_session_max_bytes 为 0、子进程连续失联（没有写回统计）、首批调用尚在途中。"
                 "先看下方降级码分布与面板里的停用原因")
    return head + tail


def _render_fine(s: dict) -> list:
    """LLM 精排段（spec §12）。「开着却一次都没投递 / 一次都没并账到调用」必须点破，与 `_render_topic` 同构。

    口径：`fine_field_n` 是带精排字段的记录数，含 2.4.0 开发期的旧 supp_only 记录（它们没有 `fine_on`、也不带
    调用统计）；调用类文案只数完整记录（`fine_on_n`）。"""
    n, off = s.get("fine_field_n", 0), s.get("fine_off_n", 0)
    lines: list = []
    if not n and not off:
        if not s.get("n_ok", 0):
            return ["LLM 精排：窗口里没有走到打分的轮次（只有闸门轮记录），无从判断"]
        return ["LLM 精排：无记录携带该字段（2.4.0 之前的旧记录）"]
    if not n:
        lines.append(f"LLM 精排：{off} 轮处于关闭状态"
                     "（relevance.fine_rank=false 或旧键 relevance.session_topic=false），不计")
        if not any(s.get(k) for k in _FINE_COUNT_KEYS):
            return lines
    tail = (f"；另有 {off} 轮记录时精排已关闭（不进上面的轮数，其中在途调用的统计仍计入）"
            if (off and n) else "")
    done, fail, none = s.get("fine_done_sum", 0), s.get("fine_fail_sum", 0), s.get("llm_none_sum", 0)
    ok_n = max(done - fail, 0)
    dist = s.get("fine_calls_dist") or {}
    dist_s = "、".join(f"{k} 次的 {dist[k]} 个" for k in _CALL_BUCKETS if dist.get(k))
    if done:
        none_s = (f"NONE {none} 次（占成功 {ok_n} 次的 {none / ok_n:.1%}）" if ok_n
                  else "无成功调用，不计 NONE 率")
        lines.append(f"LLM 精排调用：已并账调用 {done} 次（其中失败 {fail} 次）；{none_s}；"
                     f"每会话调用次数：{dist_s or '无'}{tail}")
        if fail:
            lines.append(f"  失败 {fail} 次 —— 连续失败会停用本会话的精排，失败原因看面板里的 llm.fail "
                         "与下方降级码分布")
    elif n:
        lines.append(_fine_zero_calls_line(s, tail))
    med = s.get("bytes_session_median")
    if med is not None:
        lines.append(f"  每会话累计外发：中位 {med:,.0f} 字节（上限 relevance.fine_session_max_bytes）")
    if s.get("echo_mismatch_sum"):
        lines.append(f"  回显不一致丢弃 {s['echo_mismatch_sum']} 篇（编号与文件名对不上，或缺回显）")
    gen = s.get("supp_gen_sum", 0)
    stale, rech = s.get("supp_drop_stale_sum", 0), s.get("supp_drop_recheck_sum", 0)
    deliv, late = s.get("supp_delivered_sum", 0), s.get("supp_late_sum", 0)
    # 指代型与关键词不足的闸门轮不认领补充，留给下一个过闸轮照时效判、计数（`_fine_flow.release_supp_claim`）；
    # 索引为空（cache_empty）的闸门轮仍会读到并消耗到期的补充，而闸门记录恰好五个键、记不下来：凡写到时效丢弃
    # 的文案都要点明，否则读者会把它当全量
    gate_blind = "时效丢弃不含索引为空的闸门轮（那种记录不带该计数）"
    if gen and not deliv:
        lines.append(f"逐轮补充：产生 {gen} 份、**一次都没投递**（时效丢弃 {stale} 篇、复核丢弃 {rech} 篇）；"
                     f"{gate_blind}"
                     " —— 时效丢弃多说明提问间隔短于一次精排耗时；复核丢弃多说明补充与下一轮提问对不上")
    elif gen:
        lines.append(f"逐轮补充：产生 {gen} 份 → 时效丢弃 {stale} 篇、复核丢弃 {rech} 篇、"
                     f"投递 {deliv} 篇（其中放宽档 {late} 篇）；{gate_blind}")
    else:
        # 记录自带 `supp_on`：「已关闭」与「开着却没产生」是两回事，不能写成一句话里的两个可能
        s_off, s_on = s.get("supp_off_n", 0), s.get("supp_on_n", 0)
        if s_off and not s_on:
            lines.append("逐轮补充：已关闭（relevance.fine_supplement=false）")
        else:
            lines.append("逐轮补充：未产生（首轮之后的补充调用都没选出笔记，或没有完成的补充调用）"
                         + (f"；另有 {s_off} 轮补充已关闭" if s_off else ""))
    # 候选行：均值只计带目录层的轮，丢弃数与摘要层各自独立——预算把目录层吃光（n_catalog=0、丢弃数 >0）或目录层
    # 关闭时，后两项不能被均值那一半挡掉
    cat_n, cat_drop, summ = s.get("catalog_n", 0), s.get("catalog_dropped_sum", 0), s.get("summary_layer_sum", 0)
    c_off, c_on = s.get("catalog_off_n", 0), s.get("catalog_on_n", 0)
    cat_parts = []
    if cat_n:
        cat_parts.append(f"目录层均 {s['catalog_sum'] / cat_n:.0f} 篇（只计带目录层的轮）")
    if c_off:
        cat_parts.append("目录层已关闭（relevance.fine_catalog=false）" if not c_on
                         else f"另有 {c_off} 轮目录层已关闭")
    if cat_drop:
        cat_parts.append(f"超预算丢弃 {cat_drop} 篇（{s.get('catalog_dropped_rounds', 0)} 轮）")
    if cat_parts or summ:
        line = "  候选：" + "，".join(cat_parts)
        if summ:
            line += ("；" if cat_parts else "") + f"摘要层累计 {summ} 篇"
        lines.append(line)
    reads, rinj = s.get("vault_reads_sum", 0), s.get("vault_reads_injected_sum", 0)
    if reads:
        lines.append(f"主模型读取 vault 笔记 {reads} 次，其中读的是本会话已注入篇 {rinj} 次（{rinj / reads:.1%}）")
    else:
        lines.append("主模型读取 vault 笔记：0 次（只在 mod 在场时记录，claude -p 与 VS Code 面板里不记）")
    ann = s.get("supp_ann") or {}
    rel, irr = ann.get("relevant", 0), ann.get("irrelevant", 0)
    if rel + irr:
        lines.append(f"补充标注：相关 {rel} / 不相关 {irr}（无关率 {irr / (rel + irr):.1%}，"
                     f"另有「不确定」{ann.get('unsure', 0)} 条不计）")
    if s.get("diagnostics"):
        lines.append("精排诊断（CLI / 请求模型 / 回报模型 / 结果）")
        for label, count in sorted(s["diagnostics"].items()):
            lines.append(f"  {label} × {count}")
    deg = s.get("degraded_dist") or {}
    if deg:
        lines.append(f"降级码分布：{dict(sorted(deg.items()))}")
    return lines


def supp_annotation_counts(home: Path, runtimes) -> dict:
    """精排补充（kind=llm_supplement）人工标注的判断分布，按命名空间合并。只读。"""
    c: Counter = Counter()
    for runtime in runtimes:
        _metrics.configure_context(runtime)
        for (kind, _path), verdict in load_annotations(home).items():
            if kind == "llm_supplement":
                c[verdict] += 1
    return dict(c)


def _render_span(s: dict) -> str:
    """「实际渲染几篇」的文案 —— 按记录里落盘的 `max_notes` 真值，不硬编码默认值。

    ⚠️ 这里此前写死「实际渲染 ≤4 篇」，**两处都错**：
    ① 全文那篇是**计入** `max_notes` 之内的（`build_injection_text_ups` 全文分支里
       `rest = [...][: max_notes - 1]` 那行，加上 ft 恰好 max_notes 篇），
       写成「max_notes 条清单 + 至多 1 篇全文」等于把全文额外加了一次；
    ② `max_notes` 可配（`_config_loader.py:28` 默认 3），硬编码 3 或 4 都会在用户
       改配置后开始说假话 —— 而这一行恰恰是「口径订正」那笔改动的招牌行。
    """
    dist = s.get("max_notes_dist") or {}
    if not dist:
        text = "实际渲染篇数见配置 user_prompt_submit.max_notes —— 旧记录未落该字段"
    else:
        mn = max(dist, key=lambda k: dist[k])       # 最常见值
        if len(dist) > 1:
            text = (f"实际渲染 ≤{mn} 篇（含全文那篇；样本期内该配置变动过："
                    f"{dict(sorted(dist.items()))}）")
        else:
            text = f"实际渲染 ≤{mn} 篇（含全文那篇，不是额外加一篇）"
    # pinned 独占名额不占 max_notes 配额（spec §2.5），单独在末尾点破，避免读者把
    # 「实际渲染 ≤N 篇」误解为已经含 pinned 那几篇。三个分支共用这一处追加，
    # 避免同一条件在多个 return 里各写一份、日后改口径漏改。
    if s.get("pin_rounds", 0) > 0:
        text += (f"，另有 {s['pin_rounds']} 轮追加 pinned（共 "
                f"{s.get('pin_injected_sum', 0)} 篇，独占名额）")
    return text


def render_report(s: dict, show_paths: bool = False) -> str:
    if not s.get("n_events"):
        # 无数据时早退：否则会打出「新口径只统计本版之后落盘的记录」这类
        # 暗示「你有数据、只是太旧」的解释语，以及零路径时毫无意义的
        # 「路径已隐去」——两句都在把「没开」误导成「开了但没内容」。
        return "\n".join([
            INJECTION_NOTICE, "", "📊 vault-loader 指标报表", "",
            "无数据。metrics 默认关闭 —— 在 config.json 设 `metrics.enabled: true` "
            "后再提问若干轮，再回来看这份报表。"])

    n_ok = s.get("n_ok", 0)
    inj_n, inj_total = s.get("inj_chars_n", 0), s.get("inj_chars_total", 0)
    lines = [INJECTION_NOTICE, "", "📊 vault-loader 指标报表", "",
             # 「累计入选」曾被读成「注入了这么多篇」。它是**候选池**累计：
             # 真实数据 mean 73.1 / median 62.0 篇/轮（下面这行算的是 mean），
             # 而真正渲染给用户的只有 max_notes 篇（见 _render_span）。
             f"事件数 {s['n_events']}（走到打分 {n_ok}） · "
             f"候选池累计 {s['n_admitted']} 篇"
             + (f"（均 {s['n_admitted'] / n_ok:.0f} 篇/轮，{_render_span(s)}）"
                if n_ok else ""), ""]
    lines.append(f"全文注入 {s.get('n_fulltext', 0)} 次 = 走到打分轮次的 "
                 f"{s['fulltext_rate']:.1%}")
    _skip_line = _render_slash_skip(s)
    if _skip_line:
        lines.append(_skip_line)
    lines.append(_render_topic(s))
    lines.append(_render_pin(s))
    lines.append(_render_pool(s))
    lines.extend(_render_fine(s))
    if inj_n:
        # 标明「UPS」：SessionStart 通道完全不落 metrics（该文件对 _metrics 引用数为 0），
        # 不标注的话读者会把这个数当成 vault-loader 的注入开销总量。
        lines.append(f"UPS 注入正文 {inj_total:,} 字符 / {inj_n} 轮 "
                     f"= 均 {inj_total / inj_n:.0f} 字符每轮"
                     + ("" if s.get("ss_n") else
                        "（不含 SessionStart 通道，它不落 metrics）"))
    if s.get("ss_n"):
        _ss_avg = s["ss_inj_chars"] / s["ss_n"] if s["ss_n"] else 0
        lines.append(f"SessionStart 注入 {s['ss_inj_chars']:,} 字符 / "
                     f"{s['ss_n']} 次会话 = 均 {_ss_avg:,.0f} 字符每次")
    else:
        lines.append("UPS 注入正文字符数: 无数据（该字段自 0.9.1 起记录，旧记录没有）")
    # 来源分布：黑名单判据的自观测出口。`_is_human_src` 默认放行，所以「harness 开始
    # 下发一个新的自动化来源值」这件事本身是静默的 —— 打出来至少让它可见。
    # 目前实测恒为 `(空)`（promptSource 不在 hook stdin payload 里）。
    src_dist = s.get("src_dist") or {}
    if src_dist and set(src_dist) != {"(空)"}:
        lines.append(f"来源分布: {src_dist}"
                     f"（非 {list(_NON_HUMAN_SRC)} 的值都会进 --review 的人类标注池）")
    _n_full, _n_leg = s.get("n_dedup_full", 0), s.get("n_dedup_legacy", 0)
    if _n_full:
        _cov = _n_full / (_n_full + _n_leg) * 100 if (_n_full + _n_leg) else 100.0
        lines.append("")
        _shown = {("打分不够" if not _k else _DEDUP_LABELS.get(_k, _k)): _v
                  for _k, _v in (s.get("dedup_full") or {}).items()}
        lines.append(f"excluded 成因分布（全量口径，覆盖 {_n_full}/{_n_full + _n_leg} "
                     f"= {_cov:.1f}% 的记录）: {_shown}")
        if _n_leg:
            lines.append(f"  ⚠️ 另有 {_n_leg} 条旧记录只有被截断的 top-k 窗口样本，"
                         f"其 dedup 占比会被结构性放大，未并入上行")
    _ftt = s.get("ft_by_threshold") or {}
    if len(_ftt) > 1:
        lines.append("")
        lines.append("全文注入率按阈值分期（合并值跨制度、不描述任何一个时期）:")
        for _k in sorted(_ftt, key=lambda x: (x == "(未记录)", x)):
            _rounds, _n = _ftt[_k]
            _pct = _n / _rounds * 100 if _rounds else 0.0
            lines.append(f"    阈值 {_k}: {_n}/{_rounds} = {_pct:.1f}%")
    lines += ["", f"闸门分布: {s['gate_dist']}", f"入选臂分布: {s['arm_dist']}",
              # 成因分布是**全量口径**（含旧记录），与下面两榜的总体不同 —— 不标注的话
              # 读者会把三组数当成同一批样本的切分。且其「打分不够」桶正是本轮论证为
              # 「有系统性偏斜」的那批残差（旧记录的 near_miss 样本被去重条目挤占）。
              f"near-miss 成因分布（**被截断的 top-k 窗口口径**，非全量 excluded；"
              f"共 {sum((s.get('near_miss_dedup_dist') or {}).values())} 个条目）: "
              f"{s.get('near_miss_dedup_dist', {})}",
              "  ⚠️ 该窗口按 topical 降序取样，而去重条目的 topical 天然更高"
              "（不看分就被排除），故其中 dedup 类占比被结构性放大"
              + ("；真实占比以上方「全量口径」行为准"
                 if s.get("n_dedup_full") else
                 "；当前全部记录都是旧格式，没有可用的全量口径数据"),
              ""]
    if s.get("n_pre_epoch"):
        lines += [f"⚠️ {s['n_pre_epoch']} 条记录（共 {s['n_events']} 条）产自 gate 埋点前，"
                  f"那时被闸门拦下的轮次一条都不落盘 —— 上面「走到打分」的占比因此被"
                  f"系统性抬高，按同时代口径重算才可比", ""]

    legacy = s.get("n_legacy_near_records", 0)
    lines.append("near-miss · 真·擦肩（够不着精度闸门，调 tags/keywords 可能救回来）:")
    for p, c in s.get("near_miss_top", []):
        lines.append(f"  {c:>4} 次  {_shown_path(p, show_paths)}")
    if not s.get("near_miss_top"):
        lines.append("  （无。新口径只统计本版之后落盘的记录）")
    if legacy:
        lines.append(f"  ⚠️ 另有 {legacy} 条旧记录未纳入本榜——它们落盘时未区分成因，"
                     f"且样本已被去重条目挤占，过滤只会得到偏斜的残差")

    sup = s.get("near_miss_suppressed_top", [])
    if sup:
        lines.append("")
        # 两榜同源（都只统计新格式记录），才当得起「对照」二字 —— 见 summarize 里
        # suppressed 的 `is_new` 条件。
        #
        # ⚠️ 但「同源」只保证了**记录集**相同，不保证**采样窗口**相同，而两栏的
        # `N 次` 正是从两个饱和度截然不同的窗口里数出来的（真实语料实测：
        # near_miss 窗口 314/314 = 100% 恒满，near_miss_scorelow 仅 33/314 = 11%）。
        # 于是本榜的 N 实际含义是「该笔记在多少轮里挤进了 top-k 窗口」——被窗口
        # 硬性截断的下界；而上榜的 N 才接近真实出现次数。两个量纲不同的数并排
        # 渲染成同一种「N 次」，读者会直接比大小。
        lines.append("对照 · 被去重抑制（其实已经成功召回过，**不是**漏召回）:")
        lines.append("  ⚠️ 本栏 N 是「挤进 top-k 窗口的轮次数」，受窗口截断影响、是下界；"
                     "与上一栏的 N 量纲不同，两栏不可直接比大小")
        for p, c in sup:
            lines.append(f"  {c:>4} 次  {_shown_path(p, show_paths)}")
    if not show_paths and (s.get("near_miss_top") or sup):
        lines.append("  （路径已隐去，加 --show-paths 展开）")
    return "\n".join(lines)


# dedup 写端取值 → 报表标签。未登记的取值原样显示。
_DEDUP_LABELS = {USER_EXCLUDED: "用户本会话排除"}

# 四类标注（定义在 `_annotations.KINDS`，本模块再导出）：near_miss 问「该不该被召回」；
# 两个 admitted_* 问「机械打分打得对不对」，分开是因为代价不对等——全文注入单篇上限
# 8192 字节，清单条目只有一行 summary，混成一个桶之后「全文错了 30%」与「清单错了 30%」
# 在数据里长得一模一样；llm_pinned 问的是另一个问题——「LLM 精排这次点名点对了没有」
# （点名条目强制入选、不参与机械打分，故不能并进 admitted_* 任何一桶）。

# kind → 「该记录里这篇是否以该 kind 出现」。**显式、全覆盖**：此前 `sample_admitted_events` 与
# `sample_events_with_hits` 各写一条 if/elif 链、末尾 `else` 兜 near_miss——加第 5 个 kind 时漏改一处
# 不报错、静默按 near_miss 匹配，`--review` 抽到的上下文属于另一类事件而人工标注不可再生
# （1A-M3 / 1B-M-5，终审 I-1 就是这个缺陷类）。未登记的 kind 一律不命中：公开入口已在前面
# `kind not in KINDS` 校验，这里的 None 只是响的失败面。守卫 test_pin_report.py::test_kind_tables_cover_every_kind。
_KIND_HIT = {
    "admitted_fulltext": lambda r, p: (r.get("ft") or {}).get("path") == p,
    "admitted_list": lambda r, p: any(isinstance(a, dict) and a.get("path") == p
                                      for a in (r.get("admitted") or [])),
    "llm_pinned": lambda r, p: p in (r.get("llm_pinned") or []),
    "llm_supplement": lambda r, p: p in (r.get("supp_shown") or []),
    "near_miss": lambda r, p: any(isinstance(nm, dict) and nm.get("path") == p
                                  for nm in (r.get("near_miss_scorelow") or [])),
}
# kind → 标注池配额桶（`_apply_kind_quota`）。同样显式、全覆盖；桶的取值见那边的 docstring。
_KIND_BUCKET = {
    "admitted_fulltext": "fulltext",
    "llm_pinned": "pinned",
    "llm_supplement": "supp",
    "admitted_list": "list",
    "near_miss": "list",
}


def _kind_hits_path(r: dict, path: str, kind: str) -> bool:
    fn = _KIND_HIT.get(kind)
    return bool(fn(r, path)) if fn else False


def _transcript_index(home: Path) -> dict[str, Path]:
    """session_id -> transcript 文件。只扫一次，`--review` 全程复用。

    transcript 落在 `~/.claude/projects/<项目目录编码>/<session_id>.jsonl`，
    文件名即 session_id —— 所以不需要把 `transcript_path` 落进 metrics
    （那个路径含项目目录名，而 `cwd` 特意只落了 hash，落它是隐私回退）。
    实测本机 387/388 = 99.7% 的 metrics session 能在这里找到对应文件。
    """
    idx: dict[str, Path] = {}
    root = home / ".claude" / "projects"
    if not root.is_dir():
        return idx
    try:
        for d in root.iterdir():
            if not d.is_dir():
                continue
            for f in d.glob("*.jsonl"):
                idx.setdefault(f.stem, f)
    except OSError:
        pass
    return idx


def _iter_user_texts(f: Path):
    """产出 transcript 里每条 user message 的纯文本。坏行跳过，不抛。"""
    try:
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(o, dict) or o.get("type") != "user":
                    continue
                msg = o.get("message")
                c = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(c, list):
                    text = " ".join(x.get("text", "") for x in c
                                    if isinstance(x, dict) and x.get("type") == "text")
                elif isinstance(c, str):
                    text = c
                else:
                    continue
                if text:
                    yield text
    except OSError:
        return


def lookup_prompt(home: Path, session: str, prompt_h: str, salt: bytes,
                  index: dict[str, Path] | None = None) -> str:
    """按 (session_id, prompt_h) 从 transcript 精确取回 prompt 原文。取不到返回 ""。

    **这是标注能否成立的前提**：没有它，`--review` 只能显示「这篇被召回 N 次」，
    而「该不该被召回」这个问题在不知道当时问了什么时无法回答。

    精确匹配而非时间戳就近：对每条 user message 用**同一个盐**算 `_metrics.h`，
    与落盘的 `prompt_h` 比对。时间戳方案实测只有 82.8% 能唯一定位，剩下 17.2%
    落在「同一秒多条消息」的歧义里 —— 人工标注不可再生，不能建在猜上。

    隐私：prompt 原文始终只存在于 transcript（本来就在本机、本来就是全文），
    metrics 侧只有 hash。本函数在标注时**读**它，不写任何新文件。
    """
    if not (session and prompt_h):
        return ""
    idx = _transcript_index(home) if index is None else index
    f = idx.get(session)
    if f is None:
        return ""
    for text in _iter_user_texts(f):
        if _metrics.h(text, salt) == prompt_h:
            return text
    return ""


def sample_admitted_events(records: Iterable[dict], path: str, kind: str,
                           limit: int = 3) -> list[tuple[str, str]]:
    """取该笔记被召回的前 `limit` 次事件的 (session, prompt_h)，供 --review 展示上下文。

    只取前几次而不是全部：标注者需要的是「几个有代表性的场景」，
    63 次全列出来既读不完，也会把终端刷屏。
    """
    out: list[tuple[str, str]] = []
    for r in records:
        ph = r.get("prompt_h")
        s = r.get("session")
        if not (isinstance(ph, str) and ph and isinstance(s, str) and s):
            continue
        if _kind_hits_path(r, path, kind):
            out.append((s, ph))
            if len(out) >= limit:
                break
    return out


REPLACEMENT_CHAR = "\ufffd"


def sample_events_with_hits(records: Iterable[dict], path: str, kind: str,
                            limit: int = 12) -> list[tuple[str, str, list[str]]]:
    """同 `sample_admitted_events`，但附带该笔记当轮的命中词。

    **limit 默认给得比展示条数大**：`pick_readable_contexts` 要在其中筛可读的，
    而实测约 45.7% 的上下文行不可读（33.3% 乱码 + 12.4% 回查不到），候选池按 3
    取会经常挑不满。

    `hits` 只在 `admitted` 数组里有真实值——`_decision` 对 excluded 条目的
    hits 是**未计算的占位值** `[]`（性能护栏），所以 near_miss 一律返回空列表，
    不假装有。
    """
    out: list[tuple[str, str, list[str]]] = []
    for r in records:
        ph, s = r.get("prompt_h"), r.get("session")
        if not (isinstance(ph, str) and ph and isinstance(s, str) and s):
            continue
        if not _kind_hits_path(r, path, kind):
            continue
        hits: list[str] = []
        for a in (r.get("admitted") or []):
            if isinstance(a, dict) and a.get("path") == path:
                h = a.get("hits")
                if isinstance(h, list):
                    hits = [x for x in h if isinstance(x, str)]
                break
        out.append((s, ph, hits))
        if len(out) >= limit:
            break
    return out


def pick_readable_contexts(events, resolve, want: int = 3):
    """从候选事件里挑出**可读**的前 want 条，并分类统计不可读的成因。

    `resolve(session, prompt_h) -> str` 由调用方注入（生产传 `lookup_prompt`），
    使本函数保持可测的纯逻辑。

    两类不可读必须分开计数——它们的成因与可处置性完全不同，而此前被同一句
    「（transcript 里找不到，可能已被清理）」一并解释掉了：
    - `corrupt`：transcript 里存的就是 U+FFFD，写入方在存盘前已解码坏，不可逆；
    - `unresolved`：hash 对不上。实测 50 条里 48 条 transcript 就在盘上，
      真实原因是 hook 拿到原始 prompt、transcript 存的是 slash/skill 展开后的形态。

    凑够 want 条即停：每条都要回查一次 transcript，不能白扫。

    第三个返回值 `picked` 是**被选中那几条**的 `(session, prompt_h)`，与 `items`
    一一对应、顺序一致，供 `save_annotation` 落盘 —— 标注若不带 query 关联，
    就算不出任何排序指标（实测：已有 74 条标注正因缺这个而无法用作 ground truth）。
    只交出标识符、不交出原文：原文按需回查，落盘一份就等于作废「prompt 原文不落盘」契约。
    """
    items: list[tuple[str, list[str]]] = []
    picked: list[tuple[str, str]] = []
    reasons = {"corrupt": 0, "unresolved": 0}
    for s, ph, hits in events:
        if len(items) >= want:
            break
        text = resolve(s, ph)
        if not text:
            reasons["unresolved"] += 1
        elif REPLACEMENT_CHAR in text:
            reasons["corrupt"] += 1
        else:
            items.append((" ".join(text.split())[:160], hits))
            picked.append((s, ph))
    return items, reasons, picked


def format_context_lines(items, reasons) -> list[str]:
    """渲染标注上下文块。归因必须如实分类，见 `pick_readable_contexts`。"""
    lines: list[str] = []
    if items:
        lines.append("  ── 该笔记被召回时，你问的是 ──")
        for i, (text, hits) in enumerate(items, 1):
            lines.append(f"   {i}. {sanitize_injected_text(text, keep_newlines=False)}")
            if hits:
                # 命中词是「这篇为什么被召回」的直接答案，且早已明文落盘——
                # 在此之前 analyze_metrics 对它的引用数是 0，隐私代价白付了。
                shown = "、".join(sanitize_injected_text(h, keep_newlines=False)
                                  for h in hits[:8])
                lines.append(f"      命中词：{shown}")
    n_c = reasons.get("corrupt", 0)
    n_u = reasons.get("unresolved", 0)
    if n_c:
        lines.append(f"  ⚠️ 另有 {n_c} 轮的提问在写入 transcript 时就已编码损坏"
                     f"（含替换字符），原文不可恢复")
    if n_u:
        lines.append(f"  ⚠️ 另有 {n_u} 轮回查不到：hook 收到的是你敲的原文，而 "
                     f"transcript 存的是 slash command / skill 展开后的形态，"
                     f"两者 hash 对不上（**不是**历史被清掉了）")
    if not items and not (n_c or n_u):
        lines.append("  ── 无提问上下文（该条目写于 prompt_h 落盘之前）──")
    return lines


def session_entrypoint(session: str, tindex: dict) -> str:
    """按 session 从 transcript 取 entrypoint。取不到返回 ""。"""
    p = tindex.get(session)
    if p is None:
        return ""
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= 200:
                    return ""
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "user":
                    ep = rec.get("entrypoint")
                    return ep if isinstance(ep, str) else ""
    except OSError:
        return ""
    return ""


def human_records(records: Iterable[dict], tindex: dict) -> Iterator[dict]:
    """只放行人类交互会话的记录，供 `--review` 的抽样使用。

    **为什么写端闸门不够**：`_entrypoint.is_supported_session()` 只挡新产生的记录，
    而标注池吃的是历史语料 —— 实测 1103 个打分轮次里 35.3% 产自 `claude -p` 一类的
    程序化调用。用户实测反馈标注界面混进了不是他敲的内容（「先用 Bash 工具运行
    echo MODEL=…」），取证确认那条来自 `entrypoint='sdk-cli'` 的会话。拿派发指令去问
    「这篇该不该被召回」毫无意义，而人工标注不可再生。

    **未知来源一律保留**，与写端闸门同向：宁可漏禁，不可误删。误删一条人类样本的
    代价高于混进一条程序化样本，而 transcript 可达率实测 98.9%。

    判据常量从 `_entrypoint` 导入而非内联 —— 两处判据漂移是本仓库反复吃过亏的形态。
    """
    cache: dict[str, str] = {}
    for r in records:
        s = r.get("session")
        if not isinstance(s, str) or not s:
            yield r
            continue
        if s not in cache:
            cache[s] = session_entrypoint(s, tindex)
        ep = cache[s]
        if ep and ep not in INTERACTIVE_ENTRYPOINTS:
            continue
        yield r


def attach_contexts(items, records_factory, resolve, want: int = 3):
    """给每个待标注条目附上可读的提问上下文；**一条都读不出来的直接剔除**。

    用户实测反馈：标注界面里出现「无提问上下文」的条目，只能盲标 unsure。这类
    条目对精度评估零贡献，却占满标注池的名额——而人工标注是这套机制里唯一不可
    再生的数据，名额该让给能判断的条目。

    `records_factory` 必须是**可重复调用**的工厂：`load_records` 是生成器、只能
    迭代一次，每个条目都要重新扫一遍（刻意不物化，那会重演已修的 574MB 峰值）。

    预取还顺带消掉一次重复扫描：此前 `--review` 构造 todo 时扫一遍、显示上下文时
    又扫一遍。
    """
    out = []
    for it in items:
        events = sample_events_with_hits(records_factory(), it["path"],
                                         it.get("kind", "near_miss"))
        ctxs, reasons, picked = pick_readable_contexts(events, resolve, want=want)
        if not ctxs:
            continue
        enriched = dict(it)
        enriched["contexts"] = ctxs
        enriched["unreadable"] = reasons
        # 标注落盘用：只带标识符，原文留在 contexts 里供展示、不落盘
        enriched["context_ids"] = picked
        out.append(enriched)
    return out


REVIEW_CSS = """
:root{--bg:#fbfbfa;--fg:#23221f;--mut:#6b6862;--line:#e3e0da;--card:#fff;
--ok:#2f7d5b;--no:#b4453a;--un:#8a7a3d;--acc:#3a5c9e}
@media(prefers-color-scheme:dark){:root:not([data-t=l]){--bg:#1a1a19;--fg:#e8e6e1;
--mut:#9b968d;--line:#33322e;--card:#232320;--ok:#5cb98d;--no:#e08076;--un:#c4ae63;
--acc:#7ba0dd}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.6 -apple-system,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:920px;margin:0 auto;padding:24px 16px 96px}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--mut);margin:0 0 20px}
.bar{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);
padding:10px 0;margin-bottom:16px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.bar button{font:inherit;padding:5px 10px;border:1px solid var(--line);border-radius:6px;
background:var(--card);color:var(--fg);cursor:pointer}
.bar button:hover{border-color:var(--acc)}
.prog{margin-left:auto;color:var(--mut);font-variant-numeric:tabular-nums}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:14px 16px;margin-bottom:12px}
.card.done{border-color:var(--acc)}
.path{font-weight:600;word-break:break-all}
.meta{color:var(--mut);font-size:12px;margin:2px 0 10px}
.tag{display:inline-block;padding:1px 7px;border:1px solid var(--line);border-radius:99px;
font-size:11px;margin-right:6px}
.ctx{border-left:2px solid var(--line);padding:2px 0 2px 10px;margin:8px 0}
.ctx p{margin:0 0 2px;word-break:break-word}
.hits{color:var(--mut);font-size:12px}
.hits b{color:var(--acc);font-weight:600}
.warn{color:var(--un);font-size:12px;margin-top:6px}
.opts{display:flex;gap:6px;margin-top:12px;flex-wrap:wrap}
.opts label{padding:5px 12px;border:1px solid var(--line);border-radius:6px;cursor:pointer;
font-size:13px;user-select:none}
.opts input{margin-right:5px}
.opts input:checked+span{font-weight:600}
.opts label:has(input[value=relevant]:checked){border-color:var(--ok);color:var(--ok)}
.opts label:has(input[value=irrelevant]:checked){border-color:var(--no);color:var(--no)}
.opts label:has(input[value=unsure]:checked){border-color:var(--un);color:var(--un)}
.foot{position:fixed;left:0;right:0;bottom:0;background:var(--card);
border-top:1px solid var(--line);padding:12px 16px;display:flex;justify-content:center;gap:12px}
.foot button{font:inherit;font-weight:600;padding:9px 22px;border-radius:8px;
border:1px solid var(--acc);background:var(--acc);color:#fff;cursor:pointer}
.note{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--mut);
border-radius:6px;padding:10px 14px;margin-bottom:18px;color:var(--mut);font-size:13px}
"""


def _esc(s) -> str:
    import html as _h
    return _h.escape("" if s is None else str(s), quote=True)


def build_review_html(items) -> str:
    """渲染标注页面。**所有外部内容都必须转义**。

    页面嵌入两类不可信内容：笔记路径（来自 Vault）与提问原文（来自 transcript）。
    二者都可能含 HTML 元字符，不转义就是注入面。内嵌 JSON 另外要把 `</` 打断，
    否则 `</script>` 会提前闭合标签、后面的内容被当 HTML 解析。

    表单本身零 JS 依赖（普通 POST）；JS 只做批量设置与进度显示，禁用了也能提交。
    """
    import json as _json

    cards = []
    for i, it in enumerate(items):
        ctx_html = []
        for text, hits in it.get("contexts") or []:
            hit_html = ""
            if hits:
                hit_html = ('<div class="hits">命中词：'
                            + "、".join(f"<b>{_esc(h)}</b>" for h in hits[:8])
                            + "</div>")
            ctx_html.append(f'<div class="ctx"><p>{_esc(text)}</p>{hit_html}</div>')
        un = it.get("unreadable") or {}
        warn = ""
        bits = []
        if un.get("corrupt"):
            bits.append(f"{un['corrupt']} 轮的提问在写入 transcript 时已编码损坏")
        if un.get("unresolved"):
            bits.append(f"{un['unresolved']} 轮回查不到（slash/skill 展开后 hash 对不上）")
        if bits:
            warn = f'<div class="warn">⚠️ 另有 {"；".join(_esc(b) for b in bits)}</div>'
        opts = "".join(
            f'<label><input type="radio" name="v{i}" value="{v}">'
            f'<span>{lbl}</span></label>'
            for v, lbl in (("relevant", "相关"), ("irrelevant", "不相关"),
                           ("unsure", "不确定")))
        cards.append(f"""<div class="card" data-i="{i}">
<div class="path">{_esc(it.get("path"))}</div>
<div class="meta"><span class="tag">{_esc(it.get("kind"))}</span>
被召回 {int(it.get("count") or 0)} 次 · topical≤{float(it.get("topical_max") or 0):.1f}</div>
{"".join(ctx_html)}{warn}
<input type="hidden" name="p{i}" value="{_esc(it.get("path"))}">
<input type="hidden" name="k{i}" value="{_esc(it.get("kind"))}">
<div class="opts">{opts}</div></div>""")

    payload = _json.dumps([{"path": it.get("path"), "kind": it.get("kind")}
                           for it in items], ensure_ascii=False).replace("</", "<\\/")
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>vault-loader 标注</title><style>{REVIEW_CSS}</style>
<script id="d" type="application/json">{payload}</script>
<div class="wrap"><h1>召回质量标注</h1>
<p class="sub">共 {len(items)} 条。勾选后点底部「提交」一次写入，可随时回改。</p>
<div class="note">「相关」= 这篇当时确实该被召回；「不相关」= 不该召回，属于误召；
「不确定」= 看了提问也判断不了。已标注过的条目不会再出现。</div>
<form method="post" action="/submit" id="f">
<div class="bar">
<button type="button" onclick="setAll('relevant')">全标相关</button>
<button type="button" onclick="setAll('irrelevant')">全标不相关</button>
<button type="button" onclick="setAll('')">清空</button>
<span class="prog" id="pg"></span></div>
{"".join(cards)}
<div class="foot"><button type="submit">提交</button></div></form></div>
<script>
const f=document.getElementById('f');
function setAll(v){{f.querySelectorAll('input[type=radio]').forEach(r=>{{
r.checked = v ? r.value===v : false;}});upd();}}
function upd(){{const n=document.querySelectorAll('.card').length;let d=0;
document.querySelectorAll('.card').forEach(c=>{{const on=c.querySelector('input:checked');
c.classList.toggle('done',!!on);if(on)d++;}});
document.getElementById('pg').textContent=`已标 ${{d}} / ${{n}}`;}}
f.addEventListener('change',upd);upd();
</script></html>"""


def apply_web_annotations(home: Path, payload, *, items=None) -> tuple[int, list[str]]:
    """把网页提交的标注写入 annotations.jsonl。返回 (保存条数, 错误列表)。

    **请求体来自浏览器，一律不可信**：verdict / kind 都必须对着白名单校验，
    非法值拒绝且不写入——`save_annotation` 自己也会 raise，但那会让整批中断，
    而这里要的是「坏条目跳过、好条目照存」。

    `context_ids` 同理**只从服务端自己的 `items` 里按 (path, kind) 查**，
    请求体里带的一概忽略：采信它等于让任何能访问该端口的人往这份不可再生的
    标注数据里写任意 session/prompt_h。按 (path, kind) 而非裸 path 配对，
    是因为同一篇笔记的两种 kind 本就是两个独立判断（见 `load_annotations`）。
    """
    id_map: dict[tuple, object] = {}
    for it in (items or []):
        if isinstance(it, dict):
            id_map[(it.get("path"), it.get("kind"))] = it.get("context_ids")
    saved, errs = 0, []
    for i, row in enumerate(payload or []):
        if not isinstance(row, dict):
            errs.append(f"#{i}: 不是对象")
            continue
        path, kind = row.get("path"), row.get("kind")
        verdict = row.get("verdict") or ""
        if not isinstance(path, str) or not path:
            errs.append(f"#{i}: path 非法")
            continue
        if not verdict:
            continue                       # 没勾选：跳过，不算错误
        if verdict not in VERDICTS:
            errs.append(f"#{i}: verdict 非法 {verdict!r}")
            continue
        if kind not in KINDS:
            errs.append(f"#{i}: kind 非法 {kind!r}")
            continue
        try:
            # 带写入时刻：mod 标注延迟投递、按 ts 合并，不带 ts 的这条会被迟到的旧判断压过
            save_annotation(home, path, verdict, kind=kind,
                            context_ids=id_map.get((path, kind)), ts=time.time())
            saved += 1
        except Exception as exc:           # noqa: BLE001
            errs.append(f"#{i}: 写入失败 {exc}")
    return saved, errs


def serve_review(home: Path, items, port: int = 0,
                 open_browser: bool = True) -> int:
    """起本地标注服务，提交后写盘并退出。只绑 127.0.0.1。

    绑定地址不可配：这个服务读写的是本机的标注数据，没有任何鉴权，暴露到
    0.0.0.0 等于把它交给同网段任何人。端口默认 0（由系统分配），避开占用。
    """
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs

    html = build_review_html(items)
    result = {"saved": 0, "errs": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):         # 不往 stderr 刷访问日志
            pass

        def _send(self, body: str, code: int = 200):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                self._send("<h1>404</h1>", 404)
                return
            self._send(html)

        def do_POST(self):
            if self.path != "/submit":
                self._send("<h1>404</h1>", 404)
                return
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            rows = []
            for i in range(len(items)):
                rows.append({"path": (form.get(f"p{i}") or [""])[0],
                             "kind": (form.get(f"k{i}") or [""])[0],
                             "verdict": (form.get(f"v{i}") or [""])[0]})
            # items 传服务端自己的那份：rows 里的 path/kind 来自表单、可被改动，
            # 查不到对应条目时 apply_web_annotations 会不落标识符而非编一个。
            saved, errs = apply_web_annotations(home, rows, items=items)
            result["saved"], result["errs"] = saved, errs
            msg = f"<h1>已保存 {saved} 条</h1>"
            if errs:
                msg += "<p>以下条目被拒绝：</p><ul>" + "".join(
                    f"<li>{_esc(e)}</li>" for e in errs) + "</ul>"
            self._send(f'<!doctype html><meta charset="utf-8">'
                       f'<style>{REVIEW_CSS}</style><div class="wrap">{msg}'
                       f'<p class="sub">可以关闭本页了。</p></div>')
            threading.Thread(target=srv.shutdown, daemon=True).start()

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"标注页已就绪：{url}")
    print("（在浏览器里勾选后点「提交」；提交后本服务自动退出）")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:                  # noqa: BLE001
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已取消，未写入任何标注")
        return 1
    finally:
        srv.server_close()
    if result["errs"]:
        print(f"已保存 {result['saved']} 条；{len(result['errs'])} 条被拒绝")
        return 1
    print(f"已保存 {result['saved']} 条标注")
    return 0


def collect_review_items(home: Path, tindex: dict, salt: bytes):
    """构造待标注条目（已剔除程序化来源与零可读上下文的），命令行版与网页版共用。

    抽成函数是因为两个入口的准备逻辑必须**逐字相同** —— 只要有一处漏了
    `human_records` 或 `attach_contexts`，那个入口的标注池就会重新混进程序化
    记录或盲条目，而人工标注不可再生。
    """
    done = load_annotations(home)
    todo = [x for x in sample_near_miss(human_records(load_records(home), tindex))
            if ("near_miss", x["path"]) not in done]
    for x in todo:
        x["kind"] = "near_miss"
    # 第二趟：精度侧。两类各自 k 条上限、不合并计数。
    # load_records 是生成器、只能迭代一次，所以这里**刻意**再扫一遍文件——
    # 用 IO 换内存，绝不改成一趟物化（会重演 574MB 峰值那个已修的回归）。
    todo += [x for x in sample_admitted(human_records(load_records(home), tindex))
             if (x["kind"], x["path"]) not in done]
    # 预取上下文：一条都读不出来的条目直接剔除（盲标只会产出 unsure）
    return attach_contexts(
        todo, lambda: human_records(load_records(home), tindex),
        lambda _s, _ph: lookup_prompt(home, _s, _ph, salt, tindex))


def sample_near_miss(records: Iterable[dict], k: int = 20) -> list[dict]:
    """按出现次数降序取 Top-K near-miss，供召回侧人工标注。纯函数、无 IO。

    **判据走 `_metrics.scorelow_entries`**，与 `summarize` 榜单、`flush` 的 nudge
    计数共用同一个出口。人工标注是唯一不可再生的数据：在污染池上抽样，等于让人
    对着「其实早就成功注入过」的笔记回答「它该不该被召回」——那是恒真判断，既浪费
    判断力，又会把这条通道的表观精度虚高。
    实测改动前的 20 个候选里 13 个以去重抑制为主，其中若干条 score-low 次数为 0。

    **上一版这里内联了一份判据、漏掉 topical 下限**，于是 topical=0 的条目照样进池——
    对一篇压根不相关的笔记问「它该不该被召回」，答案恒为否，标注者的判断力被白白消耗，
    而这份数据删了就再也生不回来。用 `scorelow_entries` 之后，池子与榜单、nudge 计数
    严格同源。
    """
    agg: dict[str, dict] = {}
    for r in records:
        if not isinstance(r.get("near_miss_scorelow"), list):
            continue        # 旧记录：样本已被挤占，理由见 _metrics.scorelow_entries
        for p, t in _metrics.scorelow_entries(r):
            cur = agg.setdefault(p, {"path": p, "count": 0, "topical_max": 0.0})
            cur["count"] += 1
            cur["topical_max"] = max(cur["topical_max"], t)
    return sorted(agg.values(), key=lambda x: (-x["count"], -x["topical_max"]))[:k]


# 非人类来源（需要排除的自动化轮次）。**判据从"白名单"翻转为"黑名单"**：
#
# 原实现是白名单 `("typed","queued","suggestion_accepted")`，配 `not in` 短路。
# 那组枚举值连同上一版注释里「事件级实测（259 条）：typed 113 / sdk 93 / ...」的
# 分布，都是从 **transcript**（`~/.claude/projects/*/*.jsonl` 的 user message）统计
# 来的 —— 那里确实有 `promptSource`。但 hook 的 **stdin payload 从不下发该键**
# （Claude Code 2.1.220 二进制实证：UserPromptSubmit 的 payload 构造里没有它），
# 于是 `build_record` 落盘的 `src` 恒为 `""`，白名单**一条都放不过**。
# 后果：本函数自 0.9.0 上线起对真实数据恒返回 []，精度标注通道 100% 空转，
# 而两条守卫用例手工构造 `src="typed"` 的 record，永远发现不了（生产中从无该形态）。
#
# 翻转成黑名单后与写端注释对齐 —— `build_record` 明写「'' 是合法取值（空串按用户
# 输入处理）」。harness 日后真的下发时，`sdk`/`system` 会被自动排除，无需再改代码。
_NON_HUMAN_SRC = ("sdk", "system")


def _is_human_src(src: object) -> bool:
    """src 是否可归因为人类提问。缺失/空串 = harness 未下发 ⇒ 按用户输入处理。"""
    return src not in _NON_HUMAN_SRC


def sample_admitted(records: Iterable[dict], k: int = 20) -> list[dict]:
    """按出现次数降序取 Top-K **已注入**条目，供精度侧人工标注。纯函数、无 IO。

    与 `sample_near_miss` 互补：那边问「该不该被召回」（漏召回），这边问
    「召回得对不对」（精度）。改动前只有前者，于是「注入了不相关笔记」这类
    问题在数据上完全不可见。

    评判对象是**用户实际看到的**——全文主候选 + top-3 清单，不是 admitted 全集
    （实测 n_admitted 中位数 66，而渲染出去的只有 max_notes=3 条 + 至多 1 篇全文，
    对全集标注 95% 的条目从未进过模型上下文）。

    有界聚合：按 (kind, path) 累加标量，**绝不物化 records**——`load_records`
    是生成器，物化会重演已修复的 574MB 峰值回归。
    """
    agg: dict[tuple[str, str], dict] = {}

    def _bump(kind: str, path: str, topical: float) -> None:
        if not isinstance(path, str) or not path:
            return
        cur = agg.setdefault((kind, path),
                             {"path": path, "kind": kind,
                              "count": 0, "topical_max": 0.0})
        cur["count"] += 1
        # topical 来自嵌套的 admitted 数组，不在 load_records 的顶层 coerce 范围内。
        # 磁盘 jsonl 可被手工编辑：实测 "high" 抛 ValueError、{} 抛 TypeError，
        # 而 --review 是人工标注入口，崩在这里等于整轮标注白做。
        try:
            t = float(topical or 0)
        except (TypeError, ValueError):
            t = 0.0
        cur["topical_max"] = max(cur["topical_max"], t)

    for r in records:
        # 只排除**确知**是自动化的来源；缺失/空串按人类处理（见 _NON_HUMAN_SRC 说明）。
        # 改动前是白名单 `not in _HUMAN_SRC`，而 src 在真实数据里恒为空 ⇒ 恒短路。
        if not _is_human_src(r.get("src")):
            continue
        ft_path = (r.get("ft") or {}).get("path") or ""
        admitted = r.get("admitted") or []
        by_path = {a.get("path"): a for a in admitted}
        if ft_path:
            # ft 按 topical 选、admitted 按 total 截断到 admitted_k，实测 12/170
            # 的 ft 不在落盘样本内 ⇒ 取不到 topical 时按 0 记，不要假定能 join 上
            _bump("admitted_fulltext", ft_path,
                  (by_path.get(ft_path) or {}).get("topical") or 0)
        # 2.4.0 起记录自带渲染层落盘的权威清单 `shown`，直接取它；下面按 admitted 重建只服务于没有该键的旧记录。
        # 清单侧取多少条，必须与渲染层一致 —— 本函数的 docstring 明写「评判对象是
        # 用户**实际看到的**」。
        # ⚠️ 此前硬编码取 3「以覆盖有/无全文两种形态」，那是错的：有全文时渲染层是
        # `rest = [...][: max_notes - 1]`（全文计入 max_notes 之内），只渲染 2 条清单，
        # 于是每个 ft 轮次都会有 1 条**从未进过模型上下文**的条目混进标注池——
        # 而人工标注是这套机制里唯一不可再生的数据。用户把 max_notes 调成 1 时偏差扩大到 2。
        shown_paths = r.get("shown")
        if isinstance(shown_paths, list):
            # 2.4.0（F31）：渲染层落盘的「用户实际看到的」清单就是评判对象；粗排关时它是 []，
            # 此时不抽清单侧——按 admitted 截取会把从未渲染的条目混进不可再生的标注池
            for p in shown_paths:
                if isinstance(p, str) and p and p != ft_path:
                    _bump("admitted_list", p, (by_path.get(p) or {}).get("topical") or 0)
        else:
            mn = r.get("max_notes")
            if isinstance(mn, int) and not isinstance(mn, bool) and mn == 0:
                limit = 0                    # `max_notes=0`：渲染层不展示清单（合法配置值），不能当缺失回落到 3
            else:
                if not (isinstance(mn, int) and not isinstance(mn, bool) and mn > 0):
                    mn = 3                   # 旧记录未落该字段，回退到当时的默认值
                limit = mn - 1 if ft_path else mn
            shown = 0
            for a in admitted:
                if shown >= limit:
                    break
                if not isinstance(a, dict) or a.get("path") == ft_path:
                    continue
                _bump("admitted_list", a.get("path") or "", a.get("topical") or 0)
                shown += 1
        # LLM 点名强制入选的条目不参与常规打分，没有 topical 可言，记 0——
        # 标注问的是「点名点对了没有」，不是「打分打得对不对」。
        for p in (r.get("llm_pinned") or []):
            if isinstance(p, str) and p:
                _bump("llm_pinned", p, 0)
        # 精排补充（2.4.0）：只在投递那一轮出现，同 llm_pinned 不参与机械打分，topical 记 0。
        # 先判 list：坏记录里是字符串时 `or []` 挡不住，会逐字符迭代出一批单字符「路径」
        supp = r.get("supp_shown")
        for p in (supp if isinstance(supp, list) else []):
            if isinstance(p, str) and p:
                _bump("llm_supplement", p, 0)
    ranked = sorted(agg.values(),
                    key=lambda x: (-x["count"], -x["topical_max"]))
    return _apply_kind_quota(ranked, k)


def _apply_kind_quota(ranked: list[dict], k: int) -> list[dict]:
    """按 kind 分配额取样，两侧互相回填。`ranked` 须已按优先级降序。

    **为什么不能用全局 top-k**：清单侧每轮贡献 max_notes-1 条、全文侧每轮至多 1
    条，于是清单侧的 count 系统性更高。本机实测（0.9.1 后 283 轮）清单侧 497 个
    条目、count 最大 74，全文侧 209 个条目、count 最大 17，而全局 top20 的门槛是
    22 —— 全文侧一条都进不去，admitted_fulltext 的人工标注恒为 0。0.9.0 分出这个
    kind 的理由是「代价差一个量级……混成一类之后就分不出是哪边错了」，分了 kind
    却不分配额，那个理由就没有兑现。

    **互相回填**：某一侧不足配额时另一侧补满，否则数据少时池子会平白缩水 ——
    抽样池本就只有 k 条，而人工标注不可再生。

    全文优先排前：标注者中途停手时，先标到的是代价最大的那一类（单篇上限 8192
    字节，占 42% 的轮次）。

    `llm_pinned` 需要独立配额：pinned 条目每会话只记一次（对账一次性）、
    `topical` 恒记 0，count 几乎恒为 1，与清单侧同桶按 `(-count, -topical_max)`
    竞争必被压死——真实数据实测（3315 条记录、1 条含 `llm_pinned`）
    `sample_admitted(k=10/20/40)` 一条都进不了池，spec §2.5「否则 pinned 永不进
    标注池」的目的没有兑现。故单独切一个桶，其余两侧照旧互相回填，各桶都不足时
    互相补齐。2.4.0 起精排补充（`llm_supplement`）同理另切一桶，共四个桶。
    """
    # 桶按 `_KIND_BUCKET` **显式**分派（1B-M-5）：此前 lists 用 `not in (...)` 排除法取，下一个新
    # kind 会静默掉进清单桶按 count 竞争（I-1 的形态）。未登记的 kind 在这里 KeyError——宁可响。
    buckets: dict[str, list] = {"fulltext": [], "pinned": [], "supp": [], "list": []}
    for x in ranked:
        buckets[_KIND_BUCKET[x["kind"]]].append(x)
    fts, pins, lists = buckets["fulltext"], buckets["pinned"], buckets["list"]
    supps = buckets["supp"]
    # llm_pinned 每会话只记一次、topical 恒 0，与清单侧同桶必被 count 压死（终审 I-1 实测
    # 3315 条真实记录一条都进不了池）；给它独立配额 k//4（至少 1，否则 k<4 时永远进不了池——
    # k ≤ 4 时 pinned 优先于全文是刻意的），余下全文 / 清单对半；回填顺序 清单 ← 全文缺口、
    # 全文 ← 清单缺口、pinned ← 两侧缺口、补充 ← 其余缺口。下面各行的取值与顺序是承重的（1A-L6：读起来像
    # 重赋值，其实是「先切上限、再按序回填」），别为了「一次算清」改顺序。已知：k ≤ 1 且点名与补充同时
    # 存在时，那一个名额给了补充（pinned 回填扣掉了补充的保底名额），与上面「pinned 优先」的说法不同。
    n_pin = min(len(pins), max(1, k // 4)) if pins else 0
    # 精排补充（2.4.0）与点名同理：每篇只在投递那一轮出现、topical 恒 0，同桶必被清单压死，给独立配额
    # k//4（至少 1）。没有补充条目时 n_supp 恒 0，下面每一行的取值与 2.3.0 逐条相同（守卫
    # test_quota_without_supp_items_is_unchanged）；回填两行加 max(0, …)，防 k 小于两个保底名额之和时
    # 出现负数切片（`pins[:-1]` 会取走几乎全部）。
    n_supp = min(len(supps), max(1, k // 4)) if supps else 0
    rest = max(0, k - n_pin - n_supp)
    n_ft = min(len(fts), rest // 2)
    n_list = min(len(lists), rest - n_ft)      # 清单 ← 全文缺口
    n_ft = min(len(fts), rest - n_list)        # 全文 ← 清单缺口
    n_pin = max(0, min(len(pins), k - n_ft - n_list - n_supp))   # pinned ← 两侧缺口
    n_supp = max(0, min(len(supps), k - n_ft - n_list - n_pin))  # 补充 ← 其余缺口
    return fts[:n_ft] + pins[:n_pin] + supps[:n_supp] + lists[:n_list]


def _distinct_runtimes(runtimes: tuple[str, ...], home: Path) -> tuple[str, ...]:
    """去掉映射后指向同一 `metrics_dir` 的命名空间，保留先出现的那个。

    判据是 `configure_context` 之后的实际目录，不是命名空间的名字：claude 是否
    映射回 legacy 由 `use_canonical_namespace` 决定，在这里重写一遍会与它分叉。
    比较前 `resolve()`，一个目录是另一个的链接时也只处理一次。
    """
    seen: set[Path] = set()
    out: list[str] = []
    for runtime in runtimes:
        _metrics.configure_context(runtime)
        d = _metrics.metrics_dir(home).resolve()
        if d not in seen:
            seen.add(d)
            out.append(runtime)
    return tuple(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    # 三个动作互斥（L-PY4）。原先靠下面 if/elif 的书写顺序决定优先级，
    # `--purge --review` 会让 **purge 静默胜出**——而 purge 是不可逆的：
    # 用户以为要去标注，实际把包括人工标注在内的全部数据删了，且没有任何提示。
    # 交给 argparse 在解析阶段直接报错退出，比任何执行期优先级都安全。
    action = ap.add_mutually_exclusive_group()
    action.add_argument("--report", action="store_true")
    action.add_argument("--replay", metavar="VAULT", help="只读复核 Codex 历史粗排展示，参数为知识库目录")
    action.add_argument("--purge", action="store_true")
    action.add_argument("--review", action="store_true")
    action.add_argument("--review-web", action="store_true",
                        help="在浏览器里批量标注（本地服务，只绑 127.0.0.1）")
    # 只清 near-miss 累计计数这一份**派生**数据，不碰事件记录与人工标注。
    # 与 --purge 分开是因为二者代价差一个量级：purge 会删掉不可再生的 annotations。
    action.add_argument("--reset-counts", action="store_true")
    # --show-paths 是 --report 的修饰项，不参与互斥
    ap.add_argument("--show-paths", action="store_true")
    ap.add_argument(
        "--runtime", choices=("auto", "legacy", "claude", "codex", "all"), default="auto",
        help="metrics 命名空间。auto：canonical 配置存在时等同 all，否则等同 legacy。"
             "all：legacy、claude 与 codex v2；旧 codex 数据保留原位，不自动迁移或删除。",
    )
    args = ap.parse_args()
    home = Path.home()
    canonical_exists = (home / ".context-vault" / "config.json").exists()
    selected = args.runtime
    if selected == "auto":
        selected = "all" if canonical_exists else "legacy"
    # `all` **必须包含 legacy**。迁移是「复制」不是「移动」，legacy 目录在迁移后
    # 原样留在盘上（含加盐 hash、明文笔记路径、明文 session id、不可再生的人工标注）。
    # 漏掉它时 `--purge` 只清一半却报告「已清空 N 个数据文件」，`--report` 也看不到
    # 那半边——「没有数据」与「数据在另一个命名空间」不可区分。
    runtimes = _metrics.ACTIVE_RUNTIMES if selected == "all" else (selected,)
    # 按映射后的实际目录去重：canonical config 存在而迁移未提交时，`configure_context`
    # 把 claude 映射回 legacy，两项指向同一个目录——不去重时 `--report` 的事件数翻倍，
    # `--purge` 把同一目录扫两遍并打印两次（full-review P2B-E1）。退役目录仍按 `selected` 判。
    runtimes = _distinct_runtimes(runtimes, home)
    if selected == "all" and (args.review or args.review_web):
        # 尚未使用 Codex 的 Claude 用户保留原有交互入口；不以空的新增目录制造歧义。
        used = []
        for runtime in runtimes:
            _metrics.configure_context(runtime)
            if runtime != "codex" or _metrics.metrics_dir(home).exists():
                used.append(runtime)
        runtimes = tuple(used)

    def all_records():
        for runtime in runtimes:
            _metrics.configure_context(runtime)
            yield from load_records(home)

    if args.replay is not None:
        if selected != "codex":
            ap.error("--replay 需指定 --runtime codex")
        from scripts._replay import local_report
        _metrics.configure_context("codex")
        try:
            print(local_report(all_records(), home, args.replay))
        except (OSError, ValueError):
            ap.error("无法读取回放所需的指标、盐或索引")
        return 0

    if args.reset_counts:
        n = 0
        for runtime in runtimes:
            _metrics.configure_context(runtime)
            n += _metrics.reset_counts(home)
        if selected == "all":
            # 退役的 codex 命名空间（2.0.0）按路径处理，见 _metrics.RETIRED_NAMESPACES
            n += _metrics.reset_retired_counts(home)
        print(f"已清空 near-miss 累计计数（{n} 条）与 nudge 冷却戳。"
              f"事件记录与人工标注未受影响。")
        return 0
    if args.purge:
        # 先读标注条数——purge 之后就读不到了，而这是唯一不可重新生成的数据
        n_ann = 0
        n = 0
        scanned: list[str] = []
        try:
            for runtime in runtimes:
                _metrics.configure_context(runtime)
                scanned.append(str(_metrics.metrics_dir(home)))
                n_ann += _metrics.count_annotations(home)
                n += _metrics.purge(home)
            if selected == "all":
                # 退役的 codex 命名空间（2.0.0）按路径整目录删除，见 _metrics.RETIRED_NAMESPACES
                r_n, r_ann, r_dirs = _metrics.purge_retired(home)
                n += r_n
                n_ann += r_ann
                scanned.extend(r_dirs)
        except OSError as exc:
            print(f"metrics 清理失败，仍有数据保留：{exc}", file=sys.stderr)
            return 2
        n_live = 0
        try:
            from scripts import _session_ops
            if selected != "codex":
                n_live = _session_ops.purge_live(home)
        except Exception as exc:  # noqa: BLE001
            print(f"会话快照清理失败：{exc}", file=sys.stderr)
        n_fine = 0
        try:
            # 2.4.0 的 per-session 精排状态（spec 2026-10-13 §7 F57）：含本会话已注入的笔记路径，
            # 「一键清空」不能留它
            from scripts import _fine_state
            # metrics 的目录去重不代表 fine 的目录去重；Claude 既有两套清理范围保留。
            fine_runtimes = (_metrics.ACTIVE_RUNTIMES if selected == "all"
                             else ("codex",) if selected == "codex" else ("claude", "legacy"))
            n_fine = _fine_state.purge_fine(home, runtimes=fine_runtimes)
        except Exception as exc:  # noqa: BLE001
            print(f"精排状态清理失败：{exc}", file=sys.stderr)
            if selected == "codex":
                return 2
        # 把实际扫过的目录打出来：这是不可逆删除，用户必须能看出「漏了哪一个」。
        # 只报一个总数时，「清了 0 个」与「压根没扫到那个目录」完全不可区分。
        msg = f"已清空 {n} 个数据文件（扫描目录：{'、'.join(scanned)}）"
        if n_ann:
            # 按非空行数计，不解析 JSON、不去重、不分类：near-miss 与精度两类
            # 混在同一个数里。刻意保持不解析——test_count_annotations_tolerates_
            # invalid_utf8 钉住了「文件损坏时仍能报出数量」，而这是不可逆删除前
            # 的最后一道知情提示，此时最不该因一行坏 JSON 报错或少报。
            msg += (f"（其中 {n_ann} 条人工标注已删除，不可恢复；"
                    f"含 near-miss 与精度两类，未去重）")
        if n_live:
            msg += f"（另清除会话快照 {n_live} 个）"
        if n_fine:
            msg += f"（另清除精排状态 {n_fine} 个）"
        print(msg)
        return 0
    if args.review_web:
        if len(runtimes) != 1:
            print("--review-web 必须显式指定 --runtime legacy|claude|codex",
                  file=sys.stderr)
            return 2
        _metrics.configure_context(runtimes[0])
        tindex = _transcript_index(home)
        try:
            salt = _metrics.get_salt(home)
        except OSError as exc:
            print(f"读取盐失败，无法回查提问上下文：{exc}", file=sys.stderr)
            return 2
        todo = collect_review_items(home, tindex, salt)
        if not todo:
            print("没有待标注的条目（有上下文可判断的都已标注完）")
            return 0
        return serve_review(home, todo)

    if args.review:
        if len(runtimes) != 1:
            print("--review 必须显式指定 --runtime legacy|claude|codex", file=sys.stderr)
            return 2
        _metrics.configure_context(runtimes[0])
        # 下面两条是**假设没有这层护栏**、裸 input() 会撞上的失败形态——正是这层
        # isatty() 检查想防的东西。都发生在无人能应答的环境里：
        #   stdin=DEVNULL      -> input() 立刻抛 EOFError，无兜底则整条堆栈打到
        #                         stderr、退出码 1（脚本里常见的显式重定向）
        #   stdin=空闲的 PIPE  -> **真实挂起**，实测 6 秒仍不退出，直到对端关闭
        # 后者最危险：CI/自动化继承一个没人写入的管道就会卡死，且毫无提示。
        # ⚠️ 但这层护栏本身不可靠：Windows 上 stdin=DEVNULL 时 `sys.stdin.isatty()`
        # 实测返回 True（NUL 是字符设备，`_isatty()` 对任意字符设备都判真）——
        # 这恰是自动化/CI 里最常见的重定向形态，此时护栏形同虚设。真正兜底不在
        # 这里，而在下面循环体内的 EOFError 分支：不管这层判断触没触发，「非交互
        # 环境下返回 2、且不误写任何标注」这条退出码契约都必须成立。
        if not sys.stdin.isatty():
            print("--review 需要交互式终端；当前 stdin 不是 TTY，已中止。",
                  file=sys.stderr)
            return 2
        # transcript 索引：既用于按 (session, prompt_h) 取回提问原文，也用于
        # `human_records` 按 session 判来源。**必须在抽样之前建好** —— 抽样已经
        # 依赖它了。索引与盐都只取一次，全程复用。
        tindex = _transcript_index(home)
        try:
            salt = _metrics.get_salt(home)
        except OSError as exc:
            print(f"读取盐失败，无法回查提问上下文：{exc}", file=sys.stderr)
            return 2
        todo = collect_review_items(home, tindex, salt)
        if not todo:
            print("没有待标注的条目（有上下文可判断的都已标注完）")
            return 0
        print(f"待标注 {len(todo)} 条。输入 r=相关 / i=不相关 / u=不确定 / q=退出")
        try:
            salt = _metrics.get_salt(home)
        except OSError:
            salt = b""
        code = {"r": "relevant", "i": "irrelevant", "u": "unsure"}
        saved = 0
        for item in todo:
            shown = sanitize_injected_text(item["path"], keep_newlines=False)[:100]
            # 每条重新扫一遍 records：load_records 是生成器、只能迭代一次，
            # 且这里刻意不物化（P3 修复，旧实现实测 574MB 峰值）。--review 是人工
            # 交互命令，每条多花几十毫秒 IO 换取不重演那个内存回归，是划算的。
            print("")
            for _ln in format_context_lines(item["contexts"], item["unreadable"]):
                print(_ln)
            try:
                # isatty() 撒谎时（见上方 Windows DEVNULL 案例）会一路执行到这里，
                # 第一次 input() 立刻 EOFError。区分两种 EOFError：
                #   一条都没保存过 -> 这是非交互环境，不是用户真在交互，退出码
                #                     必须与上面的护栏一致（2），否则调用方按
                #                     返回码判断「是否成功中止」会拿到错误信号
                #   已保存过至少一条 -> 用户交互到一半按 Ctrl-D 正常退出，维持 0
                ans = input(f"[{item['kind']}] [{item['count']}次 "
                            f"topical≤{item['topical_max']:.1f}] "
                            f"{shown} > ").strip().lower()
            except EOFError:
                if saved == 0:
                    print("--review 需要交互式终端；当前 stdin 不是 TTY，已中止。",
                          file=sys.stderr)
                    return 2
                print("\n输入流已结束，中止标注。", file=sys.stderr)
                break
            if ans == "q":
                break
            if ans in code:
                try:
                    # ts 同 apply_web_annotations：按 ts 合并时这条更新的判断才不会被迟到的 mod 标注压过
                    save_annotation(home, item["path"], code[ans], kind=item["kind"],
                                    context_ids=item.get("context_ids"), ts=time.time())
                except TimeoutError:
                    # 标注文件的锁被别的写者（mod 投递、另一个 --review）占着
                    print("标注文件正被占用，本条未保存；稍后重跑 --review 可再标。",
                          file=sys.stderr)
                    continue
                saved += 1
        print(f"已标注，结果在 {annotations_path(home)}")
        return 0
    summary = summarize(all_records())
    summary["supp_ann"] = supp_annotation_counts(home, runtimes)
    print(render_report(summary, show_paths=args.show_paths))
    return 0


if __name__ == "__main__":
    # 报表首行是 📊，--purge 的输出含中文：控制台编码不是 UTF-8（中文 Windows 默认 GBK）时 print 会崩（同 migrate_config）
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except Exception:  # noqa: BLE001 — 被替换成不支持 reconfigure 的流时保持原样
            pass
    raise SystemExit(main())
