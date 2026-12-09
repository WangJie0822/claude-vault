#!/usr/bin/env python3
"""SessionStart hook 入口（方案 B''）。

读 stdin JSON（含 cwd 字段），输出「项目固定上下文」分组清单到 stdout：
项目相关笔记（项目目录 ∪ 标签匹配，按 mtime 倒序）+ 近期工作日志 + 近期 git 提交。
不做跨 vault 打分排序；关键词相关笔记由 UserPromptSubmit(J) 按需加载。
失败默认静默退出（exit 0、stdout 空）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _report_nonfatal(message: str, exc: BaseException) -> None:
    """真实故障走 stderr；宿主拒绝写入降级为一条**带冷却的诊断**，而非永久静默。

    与 `prompt_submit_load._report_nonfatal` 保持同一行为；判据单点在
    `context_vault/degrade.py`（此前两处各写了一份 `isinstance(exc, PermissionError)`，
    另有第三份内联在 `_metrics.flush()` 里）。改动理由见该模块 docstring：
    Windows 上「文件被占用」抛的同样是 `PermissionError`，永久静默会把它与
    「用户目录权限真的配坏了」一并吞掉。
    """
    denied = False
    try:
        from context_vault.degrade import is_host_write_denied
        denied = is_host_write_denied(exc)
    except Exception:  # noqa: BLE001 — 拿不到公共层判据时**不猜**，按真实故障处理
        pass
    if denied:
        try:
            from scripts._diagnostics import host_write_denied, notify
            notify(host_write_denied(message))
        except Exception:  # noqa: BLE001 — 诊断绝不阻断召回
            pass
        return
    print(f"[vault-loader] {message}：{exc}", file=sys.stderr)


# 确保能 import 同级模块
sys.path.insert(0, str(Path(__file__).parent.parent))
_PLUGIN_ROOT = Path(__file__).resolve().parents[3]
# 只有**确实像插件根**才插入 sys.path。legacy 独立布局
# （`~/.claude/skills/<skill>/scripts/`）下 parents[3] 正是 `~/.claude` 本身——
# 把一个多插件共享、可被任意工具写入的目录放到 sys.path[0]，等于让任何能在那里
# 落一个 `context_vault/__init__.py` 的东西在每次 hook 进程内取得代码执行。
# 判据不成立时跳过，交给下面的 ImportError façade 兜底。
_LOOKS_LIKE_PLUGIN_ROOT = (_PLUGIN_ROOT / "context_vault" / "runtime.py").is_file()
if _LOOKS_LIKE_PLUGIN_ROOT and str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

# fail-open 硬约束的一个既有缺口（F6）：顶层 import 在下方 `if __name__ == "__main__"`
# 的 try/except 之外执行，任何导入期异常都会直接 exit 1 + traceback，兜底完全覆盖不到
# （实测 EXIT=1）。以脚本身份运行时降级为静默 exit 0；被测试 import 时仍原样抛出。
try:
    from scripts._config_loader import load_config_ex, compare_vault_paths
    from scripts._frontmatter_reader import load_cache_status
    from scripts._output import emit, approx_size_str, sanitize_injected_text, INJECTION_NOTICE
    from scripts._inject_format import PATH_NOTE, note_line
    from scripts._scorer import is_archived
    from scripts._vault_init import ensure_vault_if_default
    from scripts._signal_collect import (
        collect_recent_commits,
        collect_signal_a_project_dir,
        collect_signal_b_keyword_map,
        collect_signal_f_recent_worklogs,
        collect_signal_i_project_claude_md,
    )
except Exception as _import_exc:  # noqa: BLE001 — fail-open 优先于一切
    if __name__ != "__main__":
        raise
    print(f"[vault-loader] session_start_load 模块加载失败：{_import_exc}", file=sys.stderr)
    sys.exit(0)

# 诊断模块单独兜底：它是**增强**，不是召回的前提。放进上面那个 try 的话，
# 它加载失败会让整轮召回一起没了；这里退化成「没有诊断」，召回照常。
try:
    from scripts._diagnostics import (
        cache_broken, config_corrupt, notify, take_user_visible,
        vault_path_mismatch, vault_unreachable,
    )
except Exception as _diag_exc:  # noqa: BLE001
    print(f"[vault-loader] 诊断模块不可用，本轮无诊断：{_diag_exc}", file=sys.stderr)

    def notify(*_a, **_k) -> None:  # type: ignore[misc]
        return None

    def take_user_visible(*_a, **_k) -> str:  # type: ignore[misc]
        return ""

    def config_corrupt(*_a, **_k):  # type: ignore[misc]
        return None

    def vault_unreachable(*_a, **_k):  # type: ignore[misc]
        return None

    def cache_broken(*_a, **_k):  # type: ignore[misc]
        return None

    def vault_path_mismatch(*_a, **_k):  # type: ignore[misc]
        return None


# 摘要清单里单个标题的字符上限。标题来自 cache 的 path 键（不可信），除净化外还需
# 截断——否则一个超长标题就能把 systemMessage 撑满、把真实信息挤出视野。
MAX_TITLE_CHARS = 120
# 拿不到 vault 路径时的占位：一个必然不存在的目录，`resolve_note_path` 对它恒返回 None，统一行于是省略
# 路径字段（与 prompt_submit_load 同一做法；不能用空路径代替，那会按当前目录解析）。
_NO_VAULT = Path(__file__).resolve().parent / "__no_vault__"


def _is_runtime_disabled(home: Path) -> bool:
    if os.environ.get("VAULT_LOADER_DISABLE") == "1":
        return True
    if ((home / ".context-vault" / ".disabled").exists()
            or (home / ".claude" / ".vault-loader-disabled").exists()):
        return True
    return False


def _is_opt_out_path(cwd: Path, opt_out: list[str]) -> bool:
    """cwd 是否落在用户配置的 opt-out 目录内——这是用户唯一的「此目录别注入」开关。

    必须归一化 + 边界锚定。裸 `str().startswith()` 有两类错，且都静默：

    1. **漏判（隐私泄露）**：JSON 里写 Windows 路径要双写反斜杠，用户自然写成
       `"D:/work/secret"`，与 cwd 的 `D:\\work\\secret` 前缀比对不上；大小写不同、
       末尾多一个分隔符同样落空。用户以为关掉了，Vault 内容照旧进模型上下文、无任何提示。
    2. **误判（功能受损）**：前缀 `.../secret` 会把兄弟目录 `.../secret-public` 一并拦掉。

    与 `_vault_init._same_path` 用同一套归一（`expanduser().resolve()` + `normcase`），
    所以 symlink / junction 指向同一目录的两种写法也等价。

    异常一律判「不在 opt-out 内」：畸形配置项逐项跳过、不牵连其他项；cwd 自身无法解析
    时返回 False 与 hook 的 fail-open 一致（闸门自身出错不该静默停掉整个 loader）。

    **两个 hook 入口各有一份逐字相同的实现**，由 `tests/test_opt_out_paths.py`
    钉住一致性——改一处必须同步另一处。
    """
    try:
        cwd_n = os.path.normcase(str(Path(cwd).expanduser().resolve()))
    except (OSError, ValueError, RuntimeError):
        return False
    for prefix in opt_out:
        if not isinstance(prefix, str) or not prefix.strip():
            continue
        try:
            p_n = os.path.normcase(str(Path(prefix).expanduser().resolve()))
        except (OSError, ValueError, RuntimeError):
            continue
        # 边界锚定：相等，或落在其下一级——不能用裸前缀比对
        if cwd_n == p_n or cwd_n.startswith(p_n.rstrip(os.sep) + os.sep):
            return True
    return False


def _get_git_toplevel(cwd: Path) -> Path | None:
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1.0,
        )
        if r.returncode == 0:
            return Path(r.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    return None


def build_injection_text_ss(cwd, git_top, target_tags, project_notes,
                            top_worklogs, recent_commits, recent_worklog_days,
                            vault_path=None, short_chars: int = 20, compact=False):
    """组装 SessionStart 注入正文（= 今日非-dry-run stdout 正文，不含尾 \\n）。

    项目笔记行走统一格式（spec 2026-10-13 §8.1：标题 + 摘要 + 插件生成的绝对路径），小节头后加
    `PATH_NOTE`；`vault_path` 缺省时省略路径字段。近期工作日志保持裸链接（W1：近期日志照旧）。
    """
    lines = ["📚 知识库（vault-loader）· 项目固定上下文", ""]
    lines.append(f"当前 cwd: {cwd}")
    if git_top:
        lines.append(f"项目: {git_top.name}")
    if target_tags:
        lines.append(f"目标 tag: {', '.join(sorted(target_tags))}")
    lines.append("")
    if project_notes:
        lines.append(f"## 项目相关笔记（近期 {len(project_notes)} 篇）")
        lines.append(PATH_NOTE)
        lines.append("")
        vp = vault_path if vault_path is not None else _NO_VAULT
        for e in project_notes:
            # FIX-2：updated 是不可信 frontmatter 字段，折成单行再放进附注；`‖` 换掉，免得伪造路径字段
            updated_clean = (sanitize_injected_text(e.updated, keep_newlines=False).replace("‖", "|")
                             if e.updated else "")
            annot = f"（更新于 {updated_clean}）" if updated_clean else ""
            lines.append(note_line(e.path, e, vp, short_chars=short_chars, annot=annot, compact=compact))
        lines.append("")
    if top_worklogs:
        lines.append(f"## 近 {recent_worklog_days} 天工作日志")
        lines.append("")
        for wl in top_worklogs:
            wl_clean = sanitize_injected_text(wl, keep_newlines=False)
            lines.append(f"- [[{wl_clean}]]")
        lines.append("")
    if recent_commits:
        lines.append(f"## 近期提交（{len(recent_commits)}）")
        lines.append("")
        for c in recent_commits:
            lines.append(f"- {c}")
        lines.append("")
    lines.append("💡 关键词相关笔记会在你提问时按需加载；/vault <关键词> 手动展开")
    lines.append("")
    lines.append("⚠️ 以上为知识库历史沉淀，不构成当前代码事实。引用前请按事实优先原则核验。")
    return INJECTION_NOTICE + "\n".join(lines)


_REASON_LABELS = {"project_dir": "项目目录", "tag": "标签"}


def note_reasons(entry, project_paths, target_tags) -> list:
    """会话开始注入一篇的原因（spec 2026-10-12 §3.4）：`project_dir`（项目目录，含项目 CLAUDE.md 的
    extra_paths——`collect_signal_a_project_dir` 已把它们并进 project_paths）、`tag`（标签匹配）。
    摘要清单与 mod 快照共用这一处判据。"""
    out = []
    if entry.path in project_paths:
        out.append("project_dir")
    if target_tags & set(entry.tags):
        out.append("tag")
    return out


def ss_snapshot_item(entry, project_paths, target_tags, include_tag: bool) -> dict:
    """mod 快照里的一篇会话开始注入：入选原因按 include_tag 过滤，命中标签逐个净化、最多 5 个。"""
    from scripts import _session_ops
    return {"path": entry.path, "title": _session_ops.note_title(entry.path),
            "why": [r for r in note_reasons(entry, project_paths, target_tags)
                    if r != "tag" or include_tag],
            "tags": [t for t in (_session_ops.display_text(x, 40)
                                 for x in sorted(target_tags & set(entry.tags))[:5]) if t]}


def build_summary_ss(project_notes, top_worklogs, recent_commits,
                     project_paths, target_tags, injection_text, display_cfg):
    """SessionStart 用户可见清单摘要（systemMessage）。verbosity=off → None。"""
    verbosity = display_cfg.get("verbosity", "compact")
    if verbosity == "off":
        return None
    show_size = display_cfg.get("show_size", True)
    size = f" · {approx_size_str(injection_text)}" if show_size else ""
    n, m, k = len(project_notes), len(top_worklogs), len(recent_commits)

    def _title(path):
        """标题源自 cache 的 path 键 —— **不可信外部输入**，必须净化后截断（SEC-1）。

        systemMessage 是用户可见的终端 UI。path 里嵌换行即可在其中伪造多行内容：
        实测可完整冒充一条 Claude Code 安全告警并诱导用户执行 `eval $(curl …)`，
        因为伪造文本紧跟在真实的 `📚 vault-loader(启动):` 前缀之后、观感一致。

        `keep_newlines=False` 同时处理 C0 控制字符与 U+2028/2029/0085 这类
        Unicode 行分隔符；截断另防超长标题刷屏。正文侧（build_injection_text_ss）
        本就在净化 path 与 summary，此前唯独摘要侧的标题漏了。
        """
        last = path.split("/")[-1]
        last = last[:-3] if last.endswith(".md") else last
        return sanitize_injected_text(last, keep_newlines=False)[:MAX_TITLE_CHARS]

    def _why(e):
        r = note_reasons(e, project_paths, target_tags)
        return _REASON_LABELS[r[0]] if r else "?"

    if verbosity == "compact":
        titles = "·".join(_title(e.path) for e in project_notes[:3])
        more = "…" if n > 3 else ""
        return (f"📚 vault-loader(启动): {n}笔记[{titles}{more}] "
                f"{m}日志 {k}提交{size} · /vault 展开")
    head = f"📚 vault-loader · 启动注入 · {n} 笔记 / {m} 日志 / {k} 提交{size}"
    body = [f"- {_title(e.path)}  [{_why(e)}]" for e in project_notes]
    tail = f"日志 {m} 篇 · 提交 {k} 条"
    return "\n".join([head, *body, tail, "💡 /vault <关键词> 展开全文"])


def _fine_session_start(session_id: str, source, paths: list) -> None:
    """spec 2026-10-13 §7（F24）：clear / compact 清空本会话已注入集合与补充队列；会话开始注入的项目笔记
    写进已注入集合，精排不再把它们当候选。一次条件写，fail-open（锁超时只少记几篇，下一轮照常）。"""
    if not session_id:
        return
    reset = source in ("clear", "compact")
    if not reset and not paths:
        return
    try:
        from scripts import _fine_state

        def mutate(st):
            if reset:
                st.injected = []
                st.supp = None
            inj = [p for p in (st.injected or []) if isinstance(p, str)]
            for p in paths:
                if isinstance(p, str) and p and p not in inj:
                    inj.append(p)
            st.injected = inj[-_fine_state.MAX_INJECTED:]
            return st

        _fine_state.update_fine(session_id, mutate)
    except Exception as exc:  # noqa: BLE001
        _report_nonfatal("精排状态写入失败", exc)


def _cleanup_fine(config: dict) -> None:
    """清理过期的 fine 状态、在飞标记与机器槽位（spec §7）。与 `cleanup_live` 同属会话开始的无条件
    清理，但落点依赖命名空间，所以由调用方放在 configure_context 之后。fail-open。"""
    try:
        from scripts import _fine_state
        ttl = (config.get("user_prompt_submit", {}) or {}).get("state_ttl_hours", 24)
        ok = isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and ttl > 0
        _fine_state.cleanup_fine(float(ttl) if ok else 24.0)
    except Exception as exc:  # noqa: BLE001
        _report_nonfatal("精排状态清理失败", exc)


def _check_vault_path_mismatch(config: dict, home: Path, config_fell_back: bool) -> None:
    """跨 skill vault 路径一致性自检 → 诊断通道。全程 fail-open。"""
    try:
        pair = compare_vault_paths(config, home)
        if pair:
            notify(vault_path_mismatch(pair[0], pair[1], config_fell_back=config_fell_back))
    except Exception as exc:  # noqa: BLE001
        print(f"[vault-loader] vault 路径自检失败，已跳过：{exc}", file=sys.stderr)


def _finish(
    config: dict,
    cwd: Path,
    additional_context: str | None = None,
    system_message: str | None = None,
) -> int:
    """本 hook 的**唯一**出口：把缓冲里的诊断与本轮正常输出合并成一次 emit。

    见 prompt_submit_load._finish 的同款说明——`emit` 写的是裸 JSON、无分隔符，
    一次执行调用两次就是两段拼接文档，Claude Code 侧解析失败后会把整个原始 stdout
    当 plainText 推进模型上下文。所以诊断绝不能自己 emit。
    """
    try:
        diag_text = take_user_visible(config, cwd)
    except Exception as exc:  # noqa: BLE001 — 诊断绝不阻断召回
        print(f"[vault-loader] 诊断渲染失败，已跳过：{exc}", file=sys.stderr)
        diag_text = ""
    if diag_text:
        system_message = f"{diag_text}\n{system_message}" if system_message else diag_text
    emit(additional_context, system_message, "SessionStart")
    return 0


_REPORT = None


def _bind_report(hook_input: dict, home: Path, adapter=None) -> None:
    """快照素材 + 无条件过期清理（spec §8.3：每次 SessionStart 都清，目录不存在即跳过）。"""
    global _REPORT
    _REPORT = None
    if adapter is not None:
        _REPORT = adapter.make_report()
        return
    try:
        from scripts import _session_ops
    except Exception as exc:  # noqa: BLE001
        print(f"[vault-loader] 会话操作模块不可用：{exc}", file=sys.stderr)
        return
    try:
        _session_ops.cleanup_live(home)
    except Exception as exc:  # noqa: BLE001
        _report_nonfatal("会话快照清理失败", exc)
    try:
        _REPORT = _session_ops.TurnReport.for_session_start(hook_input, home)
    except Exception as exc:  # noqa: BLE001
        print(f"[vault-loader] 会话快照初始化失败：{exc}", file=sys.stderr)


def _report_status(status: str) -> None:
    if _REPORT is not None:
        _REPORT.status = status


def main(hook_input=None, *, adapter=None) -> int:
    global _REPORT
    _REPORT = None
    try:
        return _main_impl() if adapter is None and hook_input is None else _main_impl(hook_input, adapter=adapter)
    finally:
        rep, _REPORT = _REPORT, None
        if rep is not None:
            try:
                rep.finalize()
            except Exception as exc:  # noqa: BLE001
                _report_nonfatal("会话快照写入失败", exc)


def _read_hook_stdin() -> str:
    """hook 输入按字节读、按 UTF-8 解码，与 `prompt_submit_load._read_hook_stdin` 相同（2.4.0 BP-H1）。

    文本模式的 `sys.stdin` 按 locale 解码：中文 Windows 默认是 GBK，含中文的 `cwd` 会被解成乱码，项目目录信号
    随之失效。没有字节层的流（测试换上的 `io.StringIO`）本来就是文本，原样读。
    """
    buf = getattr(sys.stdin, "buffer", None)
    if buf is None:
        return sys.stdin.read()
    return buf.read().decode("utf-8", errors="replace")


def _main_impl(hook_input=None, *, adapter=None) -> int:
    home = Path.home()

    if hook_input is None:
        try:
            hook_input = json.loads(_read_hook_stdin() or "{}")
        except json.JSONDecodeError:
            hook_input = {}

    cwd = Path(hook_input.get("cwd", os.getcwd()))
    if adapter is None:
        _bind_report(hook_input, home)
    else:
        _bind_report(hook_input, home, adapter)
    hook_context = None
    should_claim = False
    legacy_enabled = False
    coexist_note = ""

    # 解析 payload 之后再配置命名空间；2.0.0 起宿主恒为 Claude Code。
    try:
        from context_vault.coexist import check_legacy_plugin
        from context_vault.events import claim_event
        from context_vault.runtime import HookContext
        hook_context = adapter.context if adapter is not None else HookContext.from_payload(hook_input)
        legacy_enabled, coexist_note = (check_legacy_plugin(home=home, cwd=hook_context.cwd, host="codex")
            if adapter is not None else check_legacy_plugin(home=home, cwd=hook_context.cwd))
        # 缺 `hook_event_name` 的畸形 payload 不去重：去重依赖宿主给的事件名，没有它
        # 时按「每次都是新事件」处理（与 1.x 把它判成 UNKNOWN 时的行为一致）。
        should_claim = bool(hook_context.event) and adapter is None
    except Exception as exc:
        print(f"[vault-loader] runtime 识别失败，使用 legacy state：{exc}", file=sys.stderr)

    if (adapter.runtime_disabled() if adapter is not None else _is_runtime_disabled(home)):
        return 0

    # 程序化调用（`claude -p` 及其派生）不注入：它带着完整任务 prompt 而来，
    # 本机历史笔记不构成它的上下文。实测这类轮次占 35.3%，却吃掉约一半的注入
    # 预算（每轮中位 4238 字符 vs 人类会话 971）。
    #
    # 位置必须在 load_config_ex 之前、metrics 之前：放晚了这些轮次照样落盘，
    # 报表口径依旧被污染。判据与「读不出来一律按人类处理」的方向见 _entrypoint。
    # 延迟 import + 吞异常：本闸门是可选优化，绝不能成为新的失败源（hook 必须
    # fail-open）。
    try:
        from scripts._entrypoint import is_supported_session
        if adapter is None and not is_supported_session():
            return 0
    except Exception:
        pass

    config, cfg_fallback, cfg_detail = adapter.loaded if adapter is not None else load_config_ex()
    if hook_context is not None:
        try:
            from scripts._state import configure_context
            configure_context(hook_context.runtime.value, hook_context.session_id)
        except Exception as exc:
            print(f"[vault-loader] state namespace 配置失败：{exc}", file=sys.stderr)
    _cleanup_fine(config)
    if not config.get("enabled", True):
        return 0
    if hook_context is not None and not config.get("runtimes", {}).get(
        hook_context.runtime.value, {}
    ).get("enabled", True):
        return 0
    # 只关了会话开始的注入：不在这里早退，照常走下面 opt_out、项目 CLAUDE.md disable 两道停用闸门
    # （命中就 return 0、什么都不写），闸门之后再处理 ss_off。
    ss_off = not config.get("session_start", {}).get("enabled", True)
    if _is_opt_out_path(cwd, config.get("opt_out_paths", [])):
        return 0

    # 信号 I：项目 CLAUDE.md（disable / tags / extra_paths）。用 git 根作项目标识。
    # 提前到 vault 检查之前：disable 是停用闸门，而**所有**停用途径都必须先于诊断生效，
    # 否则明确关停了 vault-loader 的项目仍会收到诊断。代价是 vault 不可达时多跑一次
    # git rev-parse；SessionStart 每会话一次、非热路径，可接受。
    git_top = _get_git_toplevel(cwd)
    project_root = git_top or cwd
    i_result = collect_signal_i_project_claude_md(project_root)
    if i_result.disabled:
        return 0

    if ss_off:
        # UPS 仍在工作：clear / compact 后对话上下文已清空，已注入集合与补充队列也要清，否则之前注入过的篇
        # 会被永远当成「已注入」。只重置、不写路径；dry_run「预览、不落盘」不调；旧插件仍启用时本入口让路，
        # 同样不写。位置的两条约束：① 在三道停用闸门（opt_out、项目 CLAUDE.md disable、legacy_enabled）
        # 之后——停用闸门先于一切副作用，早于它们会在停用目录里写出状态文件；② 在 claim_event 之前——
        # ss 关的用户一直不走事件去重（不落事件 marker），保持原行为。重复事件在这里重置两次是幂等的：
        # paths=[] 且本分支不注入，没有开场注入篇可清。先于下面的 legacy 暂停提示 return，
        # ss 关的用户不会多出那条提示。
        if not legacy_enabled and not config.get("dry_run", False):
            _fine_session_start(hook_input.get("session_id", "") or "", hook_input.get("source"), [])
        return 0

    if legacy_enabled and hook_context is not None:
        emit(
            None,
            "📚 context-vault 已暂停：检测到旧 claude-vault 仍启用；请先停用旧插件，再启用新插件。",
            hook_context.event or "SessionStart",
        )
        return 0
    if coexist_note:
        # 「某层配置读不出」与「确实检测到旧插件启用」是两回事，必须分开说——
        # 旧实现把前者也报成后者，会把用户引向一个根本不存在的插件。
        print(f"[context-vault] 共存检测：{coexist_note}", file=sys.stderr)

    if should_claim and hook_context is not None:
        try:
            if not claim_event(
                hook_context.runtime.value,
                hook_context.event or "SessionStart",
                hook_context.session_id,
                hook_context.event_id,
                scope=str(hook_context.cwd),
                ttl_seconds=None if hook_context.stable_event_id else 5.0,
                # 不稳定 id 由 prompt 原文派生：让 events 侧加本机盐、
                # 并且不把它明文落进 marker。
                stable=hook_context.stable_event_id,
                home=home,
            ):
                _report_status("duplicate")
                return 0
        except Exception as exc:
            _report_nonfatal("事件去重失败，继续执行", exc)

    _report_status("pending")
    # ↓↓↓ 停用闸门到此为止，从这里开始才允许登记诊断 ↓↓↓
    if cfg_fallback == "corrupt":
        notify(config_corrupt(cfg_detail))

    # 启动自检：vault 路径跨 skill 一致性。原先在 load_config 之后立即执行——那时它
    # 只写 stderr 所以无人察觉，但位置其实早于 enabled 闸门，改走用户可见通道后
    # 会击穿「永久停用」逃生阀。故一并下移到这里。
    _check_vault_path_mismatch(config, home, config_fell_back=cfg_fallback is not None)

    vault_path = Path(config["vault_path"]).expanduser()
    # 零配置：非 dry-run 且 vault_path 仍是默认值时才自动建目录（幂等；失败由顶层
    # fail-open 兜底）。用户**显式配置**过的路径不存在时不代建——见 ensure_vault_if_default
    # 的不变量说明，直接落到下面的「vault 路径不可达」早退。
    #
    # config 回退时额外抑制：回退后 vault_path 恰好**就是**默认值，代建会把那个错误路径
    # 连同 .meta/ 建出来，现场看起来像一次正常新装，真实 vault 完全没被读。
    if not config.get("dry_run", False) and cfg_fallback is None:
        try:
            ensure_vault_if_default(vault_path)
        except Exception:
            pass
    if not vault_path.exists():
        notify(vault_unreachable(vault_path))
        return _finish(config, cwd)

    # 目标 tag 集（信号 B ∪ I）
    target_tags = set(i_result.tags) | collect_signal_b_keyword_map(
        cwd, config.get("keyword_to_tags", {})
    )

    ss_cfg = config["session_start"]

    # 信号 A：项目目录笔记（按 git 根 basename，feasibility F-6）
    project_paths = collect_signal_a_project_dir(
        project_root, vault_path, i_result.extra_paths
    )

    # 信号 F：近期工作日志（按 git 根 basename 作项目标识）
    worklog_result = collect_signal_f_recent_worklogs(
        project_root, vault_path, ss_cfg["recent_worklog_days"]
    )

    # 近期 git 提交（原始 oneline 展示）。传 project_root 与 A/F 一致（git 自动定位仓库根）。
    recent_commits = collect_recent_commits(project_root, ss_cfg.get("max_commits", 5))

    # 项目相关笔记：确定性成员（项目目录 ∪ 标签匹配），按 mtime 倒序，无打分。
    # 注意：cache 为空不早退——工作日志/提交不依赖 cache，仍应渲染。
    entries, cache_status = load_cache_status(vault_path)
    # OBS-4：只要仓库里有一条 commit，横幅就恒定出现，四种 cache 状态下逐字节相同。
    # 用户看到熟悉横幅、「0 笔记」被读成「这个项目还没有笔记」——而实际是索引已死。
    # 这比完全静默更糟：它主动提供了错误的健康证据。
    # 但只有真损坏才报——ABSENT/VERSION_MISMATCH/EMPTY 都是健康态，对它们告警会命中
    # 每个新装用户，以及下次 CACHE_VERSION bump 后的全部存量用户。
    if cache_status.is_failure():
        notify(cache_broken(cache_status.value, vault_path))
    include_tag = ss_cfg.get("include_tag_matched_notes", True)
    exclude_tags = {t.lower() for t in config.get("relevance", {}).get("exclude_note_tags", [])}

    def _is_project_note(entry) -> bool:
        # 第1层：archived 等排除 tag 不进召回池（卫生措施非安全边界；/vault 手动检索不受影响）
        if is_archived(entry, exclude_tags):
            return False
        # 项目目录直接命中（强信号），或标签匹配（弱信号，开关可关）
        if entry.path in project_paths:
            return True
        return include_tag and bool(target_tags & set(entry.tags))

    project_notes = [e for e in entries.values() if _is_project_note(e)]
    project_notes.sort(key=lambda e: -e.mtime)
    if adapter is not None:
        project_notes = adapter.filter_session_notes(project_notes)
    project_notes = project_notes[: ss_cfg["max_notes"]]
    if _REPORT is not None and _REPORT.request_seen:
        try:
            _REPORT.session_start = [ss_snapshot_item(e, project_paths, target_tags, include_tag)
                                     for e in project_notes]
            _REPORT.status = "dry_run" if config.get("dry_run", False) else "scored"
        except Exception as exc:  # noqa: BLE001
            print(f"[vault-loader] 会话快照填充失败：{exc}", file=sys.stderr)

    # 本会话精排状态（F24）：dry_run「预览、不落盘」，不写
    if not config.get("dry_run", False):
        _fine_session_start(hook_input.get("session_id", "") or "", hook_input.get("source"),
                            [e.path for e in project_notes])

    top_worklogs = worklog_result.paths[: ss_cfg["max_recent_worklogs"]]

    # 三组全空才静默
    if not project_notes and not top_worklogs and not recent_commits:
        if config.get("verbose_on_skip"):
            return _finish(
                config, cwd,
                system_message="📚 vault-loader: 0 候选（当前 cwd 无可关联的笔记/日志/提交）",
            )
        return _finish(config, cwd)

    # 渲染 + 输出
    dry_run = config.get("dry_run", False)
    display_cfg = config.get("display", {})
    user_visible = display_cfg.get("user_visible", True)
    injection_text = build_injection_text_ss(
        cwd, git_top, target_tags, project_notes,
        top_worklogs, recent_commits, ss_cfg["recent_worklog_days"],
        vault_path=vault_path,
        short_chars=config.get("relevance", {}).get("short_summary_chars", 20),
        compact=adapter is not None,
    )
    summary = (build_summary_ss(project_notes, top_worklogs, recent_commits,
                                project_paths, target_tags, injection_text, display_cfg)
               if user_visible else None)

    if dry_run:
        # dry-run 下诊断并入同一条 systemMessage（由 _finish 置顶），不另起一次 emit。
        return _finish(
            config, cwd,
            system_message=(f"[DRY-RUN] 本应注入：\n{summary}" if summary else None),
        )

    # 更新 state，供 UserPromptSubmit(J) 去重。只记项目笔记：工作日志在正文里只有裸链接、
    # 没有摘要，记进去会让 UPS 把它们当「已注入」排除，相关工作日志在提问时拿不到摘要。
    # 顺序：state 先写、emit 后发——_finish 会调 save_diag_ts，与 save_injected 写同一个
    # state 文件，两者都是读-改-写，反序会让先写的那次被覆盖。
    try:
        from scripts._state import save_injected
        save_injected(cwd, [e.path for e in project_notes])
    except Exception as exc:
        _report_nonfatal("state 写入失败", exc)

    # SessionStart 的注入开销此前完全不落盘（本文件对 _metrics 的引用数曾是 0），
    # 于是这条通道在「值不值」的账上整个缺席。落一条极简记录：只记规模与开销，
    # 不记路径。与 UPS 侧一样是 opt-in，且全程吞异常——metrics 绝不影响注入。
    if config.get("metrics", {}).get("enabled", False):
        try:
            from scripts import _metrics as _m
            # 命名空间必须在 build/stage 之前配好：`_metrics._RUNTIME` 是独立于
            # `_state` 的**另一个**进程级全局，默认值写死 "legacy"，不配就让
            # `metrics_dir()` 返回 0.9.x 的 `~/.claude/vault-loader-metrics/`，
            # 而 `analyze_metrics` 在 canonical 下读 `~/.context-vault/metrics/<runtime>/`
            # ——数据在盘上、报表里一条都看不到，canonical 侧的 prune 也永远清不到它。
            # 2026-09-16 实证：本入口自引入 metrics 起漏配，135 条 session_start
            # 记录全部落错位置（canonical 侧该 channel 计数恒为 0）。
            #
            # ⚠️ 刻意放在**本分支内**，不要挪到上面与 `_state.configure_context`
            # 并列的那个 try 块：那样会新增一处**无条件**的 `_metrics` 导入，一旦它
            # 失败，同一 try 块里的 `_state.configure_context` 会被一起跳过，把注入
            # 去重 state 也带进 legacy（实测：state 由 canonical 掉到
            # `~/.claude/projects/<hash>/vault-loader-state.json`）。UPS 入口能把两者
            # 并列，是因为它用模块级 import + `_MetricsStub` 兜底；本入口是惰性
            # import，形态不同，不能照搬它的位置。
            if hook_context is not None:
                _m.configure_context(hook_context.runtime.value,
                                     hook_context.metrics_event_id)
            _m.stage(_m.build_session_start_record(
                session_id=hook_input.get("session_id", ""),
                inj_chars=len(injection_text or ""),
                n_notes=len(project_notes), n_worklogs=len(top_worklogs),
                n_commits=len(recent_commits)))
            _m.flush(Path.home(),
                     config.get("metrics", {}).get("retention_days", 90))
        except Exception as exc:  # noqa: BLE001
            _report_nonfatal("SessionStart metrics 落盘失败", exc)

    return _finish(config, cwd, additional_context=injection_text, system_message=summary)


if __name__ == "__main__":
    try:
        from context_vault.exe_search import harden_exe_search
        harden_exe_search()
    except Exception:  # noqa: BLE001 — 加固失败不得影响注入（fail-open）
        pass
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[vault-loader] session_start_load 崩溃：{exc}", file=sys.stderr)
        sys.exit(0)  # 永不破坏会话
