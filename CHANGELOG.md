# Changelog

本文件记录 Context Vault（原 claude-vault）的用户可见变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

## [2.7.5] - 2026-12-16

- `/summarize-session -c` 可识别本机 PowerShell 同行创建工作树后的固定只读诊断，包括文件读取、文本筛选、文件统计管道和远端地址查询。
- 在拆行前检查脚本和 Git 回执的行界，遇到异常分隔符时保留工作树。仍支持 Windows Git 的签出进度刷新，删除前仍需单独确认。

## [2.7.4] - 2026-12-16

- `/summarize-session -c` 支持识别 SSH 单行批次中带固定只读检查的工作树创建命令。创建后须用 `&&` 串联同一工作树的 `git status -sb`，并核对完整起点、分支及原始输出。
- 并行调用无法唯一配对、回执不完整或存在未识别的连接诊断时保留工作树。删除仍需单独确认。

## [2.7.3] - 2026-12-16

- `/summarize-session -c` 可识别本机 PowerShell 中用分号分隔的固定创建命令、同仓前置 `status -sb` 和工作树路径写在 `-b` 前的形式。
- 本机和 SSH 清理预览列出 Git 忽略项。确认删除工作树时，这些内容会一起永久删除，不另行备份。受跟踪改动和未忽略的新文件仍阻止删除。预览后或移位期间内容变化时停止。
- Linux 本机清理使用登记出生时间核对归属，避免后续提交修改元数据时间导致误判。

## [2.7.2] - 2026-12-15

- 修复 `/summarize-session -c` 无法识别直连 SSH 固定名单循环的问题。支持多仓路径拼接、已核实的远端工作目录和主分支分流，逐仓核对创建回执。
- SSH 登记缺少高精度创建时间、回执截断位置不明或无法证明连续归属时保留工作树。删除仍需逐项核验并单独确认。
- 随仓库提供 Codex 项目指引，共用现有项目规则。

## [2.7.1] - 2026-12-14

- `/summarize-session -c` 支持可核验的本机 PowerShell 与直连 SSH 多语句创建记录，恢复已合入工作树的清理预览。
- 清理预览会列出仍阻塞的 Git 忽略项。移出构建产物后可重新预览，删除工作树和分支仍需单独确认。

## [2.7.0] - 2026-12-14

- Codex 多会话面板共用本地端口，按会话独立授权、读写和关闭。
- 复合提问优先展示同时匹配上下文和其他独立主题的笔记。

## [2.6.2] - 2026-12-10

- `/summarize-session -c` 支持预览并经单独确认清理本会话通过 SSH 创建、且已合入的远程 Git 工作树和分支。预览显示 SSH 端点及待清理对象，执行前重新核对。连接中断时报告结果未知，保留可供只读回查的暂存路径。

## [2.6.1] - 2026-12-09

- `/summarize-session -c` 在会话总结成功后预览可清理的 Git 工作树和本地分支。只处理本会话通过 `git worktree add -b` 创建并已合入的工作树与分支。使用 `-f -c` 可跳过总结计划确认，实际删除仍需单独确认。

## [2.6.0] - 2026-12-07

### 新增

- Codex 精排按 CLI 版本、请求模型、回报模型及错误类别汇总诊断。模型未回报或无法安全展示时显示 `unknown`。
- 增加本地历史回放命令 `analyze_metrics.py --runtime codex --replay "<知识库根目录>"`，复核原展示条目并统计无法匹配的轮次。

### 调整与修复

- Codex 启动与粗排清单的摘要上限调整为 80 字，保留笔记路径。粗排减少单一流程词触发的展示，同等证据优先本项目。
- 连续两次 Codex 网络错误后，精排冷却缩短至五分钟。Windows 入口复用宿主 PowerShell，单轮内复用关键词匹配结果。
- Windows 改用进程句柄检查锁属主是否退出。Claude 面板布局测试适配宿主新增的外层容器。

### 性能预算

Windows Codex 的粗排、面板、指标记录、常规精排、大输入精排和首轮提问共用 1,000 毫秒预算。原来五项提问场景中有四项超过 650 毫秒，最高中位数为 798 毫秒。指标记录复测为 779 毫秒，超过原 750 毫秒。新预算按约 25% 余量取整。启动和 Claude 指标沿用 750 毫秒，Claude 普通提问沿用 650 毫秒。macOS 和 Linux 提问为 300 毫秒，启动与指标为 500 毫秒。

在 `skills/vault-loader` 下运行 `python -m pytest tests/test_perf_budget.py tests/integration/test_perf.py`。以 500 篇合成笔记预热一次，随后七次采样的中位数须严格低于预算。计时覆盖声明入口至 Hook 返回，异步模型完成时间另计。

## [2.5.0] - 2026-11-02

### 新增

- 恢复 Codex 支持：专用插件声明与本地市场，使用独立 v2 状态、精确主线程来源和压缩代际，接入自动召回、手动检索及会话沉淀。保留 Claude hooks/mod。
- Codex 本地面板与文本控制支持启动上下文、提问召回分组、来源解释、排除/撤销、钉住、相关性标注、模型补充及八项会话设置；操作区分 queued 与 applied 回执，压缩后保留控制意图。
- 桌面会话启动 hook 向主模型提供打开提示，由模型在首轮回答前打开该聊天的应用内网页；页面使用一次性启动票据，打开后清除票据。双会话页面与操作队列隔离已验收。
- 兼容旧显式模型配置，增加 Codex 模型/profile/provider、任务与会话覆盖；Codex 精排和逐轮补充默认关闭，保留 Claude 默认值。
- Codex 结构化 `read-note` 的成功读取观测，失败不计、重复去重；指标关闭不新增访问记录。

### 修复

- Windows 桌面传入扩展路径时，按等价路径比较会话来源；保留实际 I/O 路径及身份、根目录、库外路径和链接保护。
- 启动捕获保留首个真实提问额度，超时清理有界；快照随提问更新，未知精排状态、继承模型输入和跨代际取消点名意图正确呈现。
- 共享 Vault 的索引/cache 重建和精确提交串行执行；锁失败退出不报成功；Codex auth/config/session 路径硬排除先于归集文档白名单。

### 验收范围与已知限制

- Windows 桌面引擎 0.166.0-alpha.5.1：已有聊天恢复时的真实 SessionStart 提示、模型自动打开应用内面板，以及实际手输提问后现有页面更新已验收。修复后全新创建聊天的首次启动未另行验收。此前 CLI 0.153.0 和桌面引擎 0.163.0-alpha.10.2 的合成 provider 链路已测；这些版本不是最低版本声明。
- 本版提供应用内网页，不声明支持 Codex 原生 renderer、原生面板按钮或 AbovePrompt 常驻条。macOS / Linux 的 Codex 入口未做真机验收；真实付费精排及语义相关性未验收。
- **Windows 性能预算仍未达标，按已知限制发布。** 500 篇合成笔记、每路径 7 个计时样本的声明入口测试中，startup、coarse、panel、metrics、fine、fine-large、first 七项超过原 0.65～0.75 秒预算；完整套件另有 Claude 精排新稳态与大 payload 稳态两项超过 0.65 秒预算。未放宽阈值，未纳入实验性启动器改动。复跑：在 `skills/vault-loader/` 执行 `python -m pytest tests/integration/test_perf.py tests/test_perf_budget.py -q`；耗时随环境变化，功能验收不代表性能预算通过。

## [2.4.0] - 2026-10-19

> **升级前请读：默认外发范围扩大，升级时没有任何提示。** 2.3.0 每会话只在首轮外发一次；2.4.0 默认每个通过闸门的提问都可能发起一次 LLM 精排，外发内容另有目录层（全部未归档、未排除笔记的文件名）、最近几轮手输的提问与本项目近期工作日志的条目标题。config 里没写这些键的，升级后直接按新默认运行。收窄：`relevance.fine_catalog: false`（不送目录）、`fine_recent_prompts: 0`、`fine_supplement: false`（只保留首轮）、`fine_rank: false`（全关），逐篇用 `private` tag。完整外发清单见 README「2.4.0 起外发给模型的内容」，升级与回退的注意事项见 [docs/MIGRATION.md](docs/MIGRATION.md)「2.3.0 → 2.4.0」。

### 行为变更

- **默认不再自动注入全文**：注入行改为「标题 + 摘要 + 笔记绝对路径」，主模型需要细节时自己 Read（免确认读取的权限写法见 README「按需全文与读取权限」）。`relevance.auto_fulltext: true` 回到 2.3.0 的行为。
- **LLM 精排逐轮化**：首轮点名之后，每个通过闸门的提问都会再发起一次精排，判断要不要补充（「🔎 精排补充」，只出现一次）。候选从「粗排结果前 30 篇 + 项目笔记」改为**全量文件名目录 + 宽召回摘要层**，被粗排过滤掉的笔记也能被选中。每会话调用上限 `relevance.fine_max_calls`（默认 20）、累计外发上限 `relevance.fine_session_max_bytes`（默认 1,000,000 字节），两者都是发起前的检查、不是硬上限，例外见 vault-loader SKILL.md「频率与上限」。外发内容的变化见 README「安全提示」。
- 「继续」「ok」这类指代型提问与关键词太少的提问不投递精排补充；到期的补充留给下一个提问，按时效判。
- 逐轮补充的提示词要求模型对承接性提问（继续、同意或确认前面的选项、开始执行、对前面问题的简短作答，没有引入新话题）返回 NONE。这类提问仍会发起一次精排调用、照常外发。不想要逐轮补充时设 `relevance.fine_supplement: false`。
- 精排记住本会话已注入过哪些笔记（至多 300 篇，存在每会话的精排状态里），不再把它们当候选；`/clear`、`/compact` 后清空。
- **工作日志不再进粗排与精排候选**；SessionStart 的近期工作日志、精排的「最近工作」背景与 `/vault` 手动检索照旧。
- 首轮提炼失败不再「本窗口内不再重试」：下一轮继续走首轮点名；连续 2 次失败停用本会话的精排发起（首轮点名与逐轮补充都不再发起），30 分钟后或在面板里重新打开精排时恢复。
- 精排子进程加 `--setting-sources ""`、`--strict-mcp-config`、`--disable-slash-commands`（与 2.3.0 的摘要补全同一组隔离参数），超时杀整棵进程树。
- 各处注入（SessionStart、粗排清单、首轮点名、手动钉住、精排补充）统一为每行 `- 「标题」附注 — 摘要 ‖ 路径：<绝对路径>`。

### 新增

- 配置键（均在 `relevance.` 下）：`coarse_inject`、`fine_rank`、`fine_supplement`、`auto_fulltext`、`fine_pin_max`、`fine_max_notes`、`fine_model`、`fine_timeout_sec`、`fine_max_calls`、`fine_session_max_bytes`、`fine_catalog`、`fine_catalog_max_chars`、`fine_recent_prompts`、`fine_exclude_tags`；其中 `fine_session_max_bytes`、`fine_catalog`、`fine_catalog_max_chars`、`fine_recent_prompts`、`fine_exclude_tags` 与 `session_topic_*` 一样是隐私旋钮，改动需显式确认。
- `/vault-injected` 面板新增「精排补充」与「设置」两节：会话内切换开关与篇数、切换精排模型，「设为默认」只允许往收窄的方向写进 config；补充篇可标注（kind `llm_supplement`）。
- 输入框上方一行增加「精排补充 N」计数，末尾新增「面板」按钮（键盘路径与窄终端表现尚未在真实终端核实，见 README「注入可见与可控」）。
- mod 观测主模型对 vault 笔记的 Read，metrics 开启时落 `vault_reads` / `n_vault_reads`。
- `analyze_metrics.py --report` 新增 LLM 精排段：每会话调用次数分布、NONE 率、补充的产生 / 时效丢弃 / 复核丢弃 / 投递、补充标注无关率、vault 读取次数、目录丢弃数、降级码分布。
- `migrate_config.py --doctor` 提示免确认读取笔记的窄范围权限写法。

### 变更

- `relevance.session_topic` 由 `relevance.fine_rank` 取代、`relevance.session_pin_max` 由 `relevance.fine_pin_max` 取代：旧键仍兼容读取（`session_topic: false` 照样关闭精排）；`/config` 显示「已由 X 取代，当前仍生效」并拒写旧键，写新键时删掉对应旧键。
- `/config`：读 config 改为 `utf-8-sig`，带 BOM 的文件不再被当成读不出；读不出的 config 拒绝写入（此前会写成只含一个键的文件）；写入在锁内读改写；备份只保留最近 20 份；`--restore` 拒绝顶层不是 JSON 对象的备份文件，不写盘。
- config 读不出、整份回落默认值的那一轮不发起 LLM 精排（默认值里精排与目录层是开的，读坏的 config 里你可能关过它们）；粗排召回与已生成补充的投递照常，「config 解析失败」的提示照旧。
- `migrate_config.py --apply` 不再删除显式写成 `1` 的 `relevance.session_pin_max`。
- `migrate_config.py` 不带 `--path` 时改为操作 hook 实际读取的那份 config（`~/.context-vault/config.json` 存在时用它）。此前恒为 `~/.claude/skills/vault-loader/config.json`：1.0 起的用户 `--restore` 报「已还原」却没有生效，并可能把 state 与 metrics 切回旧目录，`--doctor` 报「config 不存在」。
- metrics：新增自描述字段 `coarse_on`、`fine_on`、`supp_on`、`catalog_on`、`ft_on`、`fine_model`、`pin_max`、`supp_max`、`fmt`；`sample_admitted` 按渲染层落盘的 `shown` 抽样。
- tag 排除（`fine_exclude_tags`、`exclude_note_tags`）改为大小写不敏感、忽略前导 `#`、认嵌套 tag（`private/journal`）。排除 tag 非空时，tag 读不全的笔记（`tags` 写成映射或数字、超过 32 个、单个超过 128 字）不再送给精排。`fine_exclude_tags` 写成单个字符串时当一个 tag，其他非 list 值回落默认 `["private"]`。只认 frontmatter 的 tags，工作日志标题不受 tag 控制。
- 未装 PyYAML 时 `rebuild_index` 认 YAML 块序列（`tags:` 换行写 `- private`）。`frontmatter-cache.json` 顶层新增写端解析器修订号 `_parser`（`_version` 仍是 1）：升级后跑一次 `/summarize-session`，其中的 `rebuild_index` 会忽略 mtime 全量重解析一次索引，之后照常增量。未装 PyYAML、用块序列写 tags 的旧笔记，以及 frontmatter 超过 2000 字符的旧笔记，要等这次重解析之后 private 等排除 tag 才生效；标量、`#` 前缀与嵌套写法由读端处理，升级后立即生效。在那之前的提问已经会按旧索引发起精排，在新会话里跑 `/summarize-session` 的那一轮本身也是（精排在 skill 重建索引之前就发起）；要避开，升级后先把 `relevance.fine_rank` 设为 `false` 再跑 `/summarize-session`、之后改回，或开会话之前在终端跑一次 `rebuild_index.py`，见 docs/MIGRATION.md「2.3.0 → 2.4.0」。
- `rebuild_index` 读 frontmatter 时读到结束行 `---` 为止，最多读文件前 65536 个字符；此前只读前 2000 个字符，结束行落在这之外时整段 frontmatter 读不到，带 `private` 的笔记照样外发。读满仍没有结束行的笔记，cache 里记 `fm_truncated`（`_version` 仍是 1），精排按 tag 读不全处理、不外发。
- 粗排行为的两处变化：`tags: a, b`、`tags: a` 这类标量写法的 tag 此前被读端整个丢弃，现在参与 tag 匹配与打分；`#x` 与 `x` 视为同一个 tag。
- 读端净化剥除 Unicode Cf 类字符（零宽、bidi、tag 字符等）。笔记相对路径在任何文件系统调用之前先过纯字符串判据（拒盘符、绝对路径、`..`、`:`、UNC 与 `\\?\` 前缀）。
- 精排或快照相关模块加载失败只影响精排与快照，粗排召回照常。
- 精排子进程的输入改经临时文件交接，输入较长（长提问、本会话已注入较多笔记）时不再拖慢提问。
- 未设 UTF-8 环境变量的中文 Windows 上：提问与含中文的工作目录不再被读成乱码（此前中文提问基本召回不到笔记）；`/config`、`analyze_metrics.py --report` / `--purge`，以及 `/summarize-session` 用到的 `obsidian_cli.py`、`scan_sessions.py --parse` 不再因输出含 emoji 或 GBK 以外的字符而崩溃；`scripts/context_vault_doctor.py` 与 `scripts/migrate_settings.py` 在用户目录路径含 GBK 以外的字符时同样不再崩溃。

### 已知

- 回退到 2.3.0 或更早时，kind 为 `llm_supplement` 的人工标注会被旧版 `load_annotations` 计为坏记录并在 stderr 报出（不影响其它标注）。
- 回退到 2.3.0 会静默重新打开 LLM 外发：2.3.0 只认 `relevance.session_topic`，而在 2.4.0 里经 `/config` 或面板「设为默认」写 `fine_rank` 时这个旧键已被删掉，回退后精排按 2.3.0 的默认开启；2.3.0 也没有 `fine_exclude_tags`，`private` 笔记会进首轮候选。想在回退后保持精排关闭的，回退前手工在 config 的 `relevance` 段写上 `"session_topic": false`（`/config` 拒写这个旧键）。回退期间改动过的笔记按 2.3.0 的口径进索引，再升级回 2.4.0 时不会全量重解析。详见 docs/MIGRATION.md「回退到 2.3.0」。
- 与文件名、tag、摘要、keywords 都没有词面关联的笔记，精排只能凭文件名判断，基本召不回；工作日志以外的纯日期文件名笔记在目录层信息量低。
- 逐轮补充的相关性还没达到设计目标：发布前用作者本机 10 个会话做了两轮离线回放、逐条人工判定，补充没有一条判为相关（第二轮投递的 4 篇都是文件名或摘要与提问表面撞词）。默认仍开启，后续版本改进选篇；不需要时设 `relevance.fine_supplement: false`。
- 精排还没写回、第 N+2 次提问就到了时，第 N 次提问产生的补充按时效丢弃；精排在跑期间到来的提问不会再发起新的精排。
- 精排状态写回遇到锁超时的那一轮，下一轮可能把同一份补充再投一次（持续超时则持续重投，直到某一轮写回成功）。

### 原始需求中留给下一版的部分

- 按笔记正文语义打分（向量检索 / embedding、正文全文检索）与离题判据：本版未做。

## [2.3.0] - 2026-10-14

### 新增

- **摘要缺口的三条防线**：归集透传净化、`/summarize-session` 收尾零调用补缺（`summary_gap.py`）、付费补存量与优化（`enrich_summary.py`，入口 `/vault-summary` 与 `--summaries` 模式）。
- `frontmatter-cache.json` 的 entry 新增可选键 `summary_src`（`fm` / `h1`），区分 frontmatter 写的摘要与标题兜底；读端忽略该键，不变更 `_version`。
- `rebuild_index` 报告新增 `summary_gap`、`summary_optimizable`、`summary_no_frontmatter`、`summary_coverage`。
- 摘要写入的安全网：每篇写前备份到 `.meta/summary-backups/`，`enrich_summary.py --restore` 按字段回滚；每篇最多尝试 3 次（`.meta/summary-attempts.json`，模型不可用不计），`--reset-attempts` 重置；付费批次单实例锁（`.meta/enrich-summary.lock`，持锁进程已退出时自动接管）、连续 3 次模型调用失败即熔断（退出码 4）；`--propose` 的对照写在 `.meta/summary-proposals/`。

### 变更

- `enrich_keywords.py` 与新的 `enrich_summary.py` 调用 `claude -p` 时加 `--setting-sources ""`、`--strict-mcp-config`、`--disable-slash-commands`，并在空临时目录运行：不加载你的 CLAUDE.md、hooks、MCP 与 skill（单样本实测输入 token 约降到四分之一）。
- `git_commit_vault.commit_vault` 新增关键字参数 `paths=`、`prefix=`；git 子进程剥离继承的 `GIT_*`。
- keywords 覆盖率的工作日志豁免改为「路径首段或 category 为工作日志」。
- frontmatter 边界判据写端与读端统一：闭合行允许尾随空白；块标量里缩进的 `---` 不再被当作闭合。未安装 PyYAML 时的降级解析器支持块标量（`>` / `|` 及修饰符），此前这类字段读出来是 `>-`。
- `commit_vault(paths=)` 的路径按字面匹配，文件名里的 `[ ]` 不再被当成通配符。
- 归集文档的摘要先清洗再截 200 字（删除 markdown 符号、引号、反斜杠，换行折成空格）。

### 修复

- 归集 spec/plan 时 pending-docs 的 `context` 含换行会在 frontmatter 注入新键。
- `enrich_keywords.py` 经 npm 的 `claude.CMD` 垫片调用时，超时只杀直接子进程，真正干活的孙进程照常跑完并计费；现在超时杀整棵进程树。
- `rebuild_index.py`、`keywords_gap.py` 的输出跟随控制台编码，中文 Windows 未设 `PYTHONIOENCODING` 时是 GBK，按 UTF-8 读的调用方（含 Claude Code）拿到乱码；现在固定 UTF-8。

### 已知

- 2.3.0 单独发布期间，工作日志的模板摘要仍会被 vault-loader 注入；2.4.0 起工作日志不进粗排与精排。

## [2.2.0] - 2026-10-13

### 行为变更

- **会话快照不论 metrics 开关都写命中的提问关键词与 LLM 主题词明文**（此前只在 metrics 开启时写命中词）：
  `/vault-injected` 面板据此说明每篇注入是怎么来的。快照在 `~/.context-vault/state/live/`，超过 24 小时后在
  下一次会话开始时清理；同样内容也进 Claude Code 的 `$.state`（其文档写明任何插件可读）。不想写：插件配置项
  `mod_enabled` 设为 `false`。

### 新增

- `/vault-injected` 面板改为每篇一行：Enter 展开 / 收起，展开后显示来源（脚本粗排的打分方式、topical 与阈值、
  命中的提问词与 LLM 主题词；LLM 点名在粗排中的名次；会话开始注入的入选原因）与操作，操作带单字母热键。
- 面板新增「LLM 精排」一节：提炼状态（未开启 / 尚未发起 / 无法发起 / 提炼中 / 已完成 / 失败及原因）、主题词、
  点名篇数。
- 输入框上方一行改为来源计数（粗排 / 精排点名 / 手动钉住 / 排除）与精排状态简标在前、标题在后，并与上方会话
  内容隔一行（宿主给的高度不足 3 行时不加）。

### 变更

- 面板加左右边距、小节间空行与标题层次；长标题按列宽截断为一行。
- 会话主题词记录增加 `state` / `fail` 字段；旧记录按「有词即完成，否则按时间推断」兼容，升级后 24 小时内
  「成功但 0 词」的旧记录可能显示为结果丢失。
- 会话主题词记录的时间戳不是有限数、或比本机时钟超前 5 分钟以上时视为无效：读取时当作没有记录，写入时清掉。
  本机时钟大幅回拨后会多发起一次提炼。
- dry_run 下面板的精排状态显示「dry_run 下不发起提炼」；面板遇到本版不认识的精排状态值显示「未知」，不沿用上一次的状态。
- 快照里的阈值与 topical 遇到非有限数值（配置写成 `Infinity` / `NaN`）时写 `null`，面板显示「未知」，
  不再让整份快照失效。

### 修复

- 一个项目里积累了 32 条时间戳在未来的会话主题词记录时（伪造或时钟异常），新会话写入的记录会被立即挤掉，
  之后每一轮都重新发起一次付费的主题词提炼。现在写入时不淘汰本会话，并清掉时间戳无效的记录。

## [2.1.0] - 2026-10-10

### 行为变更（升级前请读）

- **macOS / Linux：hook 可能从本版起才真正运行。** 旧版命令直接执行 `hooks/run-hook.cmd`，而该文件在
  仓库里没有可执行位；在没有补可执行位的安装上，此前每次 hook 都被拒绝（`Permission denied`），插件
  实际没有工作。判断方法：`ls -l ~/.claude/plugins/cache/*/*vault/*/hooks/run-hook.cmd`，权限位里没有
  `x` 即旧版 hook 从未执行。这类安装更新后：
  - 会话开始与每次提问都会注入相关笔记，并显示一行注入提示；
  - `session_topic` 默认开启：每个会话在首次有召回候选的那一轮，把这一轮的提问原文与至多 50 篇候选
    笔记的路径和摘要交给 `claude -p --model haiku` 提炼主题词。需要 PATH 上有 `claude`；走与主会话
    相同的服务端点、消耗你的额度；失败后在 `state_ttl_hours`（默认 24 小时）窗口内不重试。关闭：配置
    `relevance.session_topic: false`；
  - 首次运行会创建 `~/.context-vault/`（配置、默认 Vault 目录与 state）。

  不想要这些变化时，整体停用见 README「停用逃生阀」。曾在 `~/.claude/settings.json` 手工注册过同名
  hook 的，按 `docs/MIGRATION.md` 移除，否则会与插件 hook 一起执行。
- **Windows：hook 声明 `"shell": "bash"`，需要 Git for Windows。** 没装 Git Bash 的 Windows 不受支持
  （此前在这类机器上同样不能运行，只是报 PowerShell 解析错误）。
- **交互终端里会出现新目录 `~/.context-vault/state/live/`**：mod 与 Python 之间的按轮请求与会话快照
  （最近一次注入、钉住、排除的笔记路径与标题；metrics 开启时另有命中词与提问的加盐 hash）。快照 24 小时、
  请求与临时文件 1 小时后由会话开始时清理，`--purge` 一并清除；`claude -p` 等没有绘制界面的会话不写。
  另有 Claude Code 配置目录下 `plugins/store/` 里的一个 store 文件（mod 的待写入标注，7 天过期），
  `--purge` 与卸载都不清它。
- **新增插件配置项 `mod_enabled`**（默认开）：关掉后 band 与 `/vault-injected` 都不出现，召回照常。它在
  插件的 `userConfig` 里，不在 `~/.context-vault/config.json` 里；按 Claude Code 2.1.293 的插件文档可在
  `/config` 里改（未实测）。
- band 与 `/vault-injected` 需要能加载 mod 的 Claude Code。本插件的 mod 只在 2.1.293 上验证过
  （`claude plugin validate` / `claude plugin test`）；用同样声明 `modules` / `types` / `userConfig` 的最小
  探针插件验证过 2.1.286、2.1.250、2.1.220 都不因这些新字段拒绝插件、命令 hook 照常执行，其中后两者
  不加载 mod。本插件本身没有在这三个版本上安装运行过。
- 注入正文新增一个小节头「📌 本会话手动钉住（/vault-injected 里操作）：」，只在手动钉住过的会话出现
  （模型可见）。

### 新增

- 输入框上方常驻显示最近一次 vault 注入（篇数、标题、钉住与排除数；没有召回的轮次保留上一次并标注）。
- `/vault-injected` 面板：本会话排除、手动钉住、取消 LLM 自动点名、撤销；metrics 开启时可把注入的笔记
  标为有用 / 无用，按 metrics 里那一轮的记录核对后写入 `annotations.jsonl`。被拒收的标注从队列删除、不再
  重投（metrics 已关闭、找不到那一轮的记录、条目格式不对）；配置读坏、dry_run、会话 metrics 文件读不到、
  标注文件被占用时留在队列里下次再投。详见 README「注入可见与可控」。
- `analyze_metrics.py --report`：用户本会话排除单列为「用户排除」，不再计入「被跨轮去重压掉」与对照榜。
- metrics 记录新增 `user_pinned` / `user_pinned_injected`（手动钉住时），跨轮去重字段新增取值
  `user_excluded`。

### 修复

- `scan_sessions.py` 在 Python 3.9 上导入即失败（1.1.0 起；函数签名里用了 `X | Y` 标注），
  `/summarize-session` 里所有调用它的步骤（时段推断、改动仓库扫描、标记已总结、`--catch-up`
  列表）都不可用。
- `scan_sessions.py` 在 Python 3.10 及以下解析不了 transcript 里带 `Z` 的时间戳，会话日期静默
  回落为文件修改时间。
- hook 命令改为 `/bin/sh "<插件根>/hooks/run-hook.cmd" <脚本> || exit 1`：不再依赖可执行位（见上），
  插件根缺失时以退出码 1 失败（非阻断，不会拦截提交）。
- `analyze_metrics.py`：有 `~/.context-vault/config.json` 但还没迁移的机器上，`--report` 把 legacy
  metrics 统计两遍（事件数等全部翻倍），`--purge` 把同一目录扫两遍并打印两次。现在映射到同一目录的
  命名空间只处理一次；这种机器上 `--review` / `--review-web` 也不再要求显式 `--runtime`。

### 安全

- 当前目录劫持（CWE-427），hook 的当前目录是你打开的仓库：
  - Windows：wrapper 与各 CLI 不再**隐式**从当前目录解析 `py`、`python`、`git`、`claude`、`obsidian`
    等程序名。在 Claude Code 里运行 hook 时宿主已设置防护变量；本次补上 CLI 在普通终端里运行、以及
    Python 3.9–3.11 的 `shutil.which` 不认该变量两处。
  - 所有平台：wrapper 探测 Python 之前、以及各 CLI 在 macOS / Linux 上启动时，丢弃 PATH 里的空条目、
    `.` 与相对条目（如 `./node_modules/.bin`）——它们都指向当前目录。macOS / Linux 上 hook 自本版起才
    真正运行，这一面随之首次可达，本版一并修复。
  - 命令串首词改为绝对路径 `/bin/sh`，不再按 PATH 查找 `sh`。
  - 边界：直接用 cmd.exe 运行 wrapper（不是 hook 的执行路径）时，PATH 里显式写的 `.` 仍会生效。

### 文档

- README「跨平台」节写明最低支持 Python 3.9、Windows 需要 Git for Windows；「停用逃生阀」补上项目
  CLAUDE.md 注释与插件层停用两种方式。
- `docs/MIGRATION.md` 增加本版升级与回退到 2.0.0 的说明。

### 内部

- 新增守卫 `tests/test_python_floor.py`：按 3.9 对本仓库的 `.py` 做 best-effort 静态检查（语法、
  会在运行期求值的 `X | Y`、3.10–3.12 放宽的若干写法）。
- 新增守卫：命令串形态（首词 `/bin/sh`、`shell` 字段、不得有 `args`、两个事件各自指向自己的入口）；
  有 WSL 时用 dash 端到端执行命令串，并对 sh 段做 bashism 静态检查；PATH 含空 / 相对条目时不执行预置
  程序；两份 `_exe_search` 的一致性、裸 `shutil.which` 调用点白名单、`__main__` 加固的静态与运行时检查。
- 标注读写抽到 `_annotations.py`：`--review` / `--review-web` 与 mod 三个写者共用 `lease_lock`，带 `id`
  的标注只写一次；三个写者都写 `ts`，两条都带 `ts` 时按时间取新（mod 的标注晚于点击时刻才投递），
  本版之前写入、不带 `ts` 的旧记录仍按文件顺序后写覆盖。mod 的投递整批只取一次锁、最多等 0.25 秒；
  `--review` 遇到锁被占用时提示后跳过该条，不再中断。
- 新增 mod 测试（`tests/mod/`，`claude plugin test`）与静态守卫 `tests/test_mod_static.py`：`modules`
  指向受跟踪的文件、manifest 形态、`claude plugin validate` 列出的调用只在白名单内（mod 不起子进程、不联网）、
  mod 读取的快照字段都在契约夹具里。

## [2.0.0] - 2026-10-08

### 破坏性变更

- **不再支持 Codex。** 删除 Codex 插件清单、Codex 发布构建器、Codex 会话扫描与 Codex 模型后端；
  v1.4.2 是最后支持 Codex 的版本。已在 Codex 中安装 1.x 的用户执行
  `codex plugin remove context-vault@<marketplace>` 卸载（marketplace 名用 `codex plugin list` 查）。
  Codex 继续用 1.4.2 的用户，清理任何数据前先读 `docs/MIGRATION.md` 的 2.0.0 一节。
- `runtimes.codex.enabled` 失效（`/config` 清单标为已废弃，`config_set` 拒绝写入）。
- `analyze_metrics.py --runtime codex`、`enrich_keywords.py --backend codex`、
  `scan_sessions.py --codex-dir`、doctor 的 `--runtime codex` 移除。`scan_sessions.py --runtime claude`
  仍被接受（隐藏参数），旧版 SKILL.md 与新版脚本组合时不会报错。

### 行为变更（升级前请读）

- 1.x 在部分 Claude Code 版本上把 SessionStart 误判为 Codex（见「修复」）。这类会话升级后：
  - SessionStart 与 UserPromptSubmit 共用注入去重集，首轮提问不再重复注入会话开头的项目笔记；
  - `runtimes.claude.enabled=false` 能关掉 SessionStart；
  - 旧插件 `claude-vault` 仍启用时，SessionStart 会提示「已暂停」并停止注入；
  - 诊断提示的冷却在两个入口之间共享。

  1.x 已正确识别的会话，这几条行为不变。
- 所有会话：SessionStart 不再把工作日志记入注入去重集（会话开头只给链接），提问时相关工作日志
  可能再以摘要形式注入一次。
- 此前用 `runtimes.codex.enabled=false` 关掉 SessionStart 的用户，升级后 SessionStart 注入会恢复，
  请改用 `session_start.enabled`。
- 2.0.0 之前落在 `metrics/codex/` 的 SessionStart 记录不再出现在报表里。报表里的去重计数会变化：
  误判会话的项目笔记进入去重集使它增加，工作日志不再计入使它减少。
- `analyze_metrics.py --runtime all`（或 canonical 配置存在时的 `auto`）会一并处理退役的
  `~/.context-vault/metrics/codex/`：`--purge` 整目录删除（含 `.salt`，链接与 junction 不跟随），
  `--reset-counts` 只删其中两份计数文件。Codex 里还在用 1.4.2 时不要这样做，见 `docs/MIGRATION.md`。
- hook wrapper 不再采信 `PLUGIN_ROOT`，候选根只剩 `CLAUDE_PLUGIN_ROOT` 与 wrapper 自身位置：环境里把
  `PLUGIN_ROOT` 指向另一份本插件（例如本地开发副本）的用户，升级后执行的是 Claude Code 加载的那份。
- doctor 的 JSON 输出删除 `manifests.codex` 与 `environment.PLUGIN_ROOT`；旧插件共存检测不再读
  `~/.codex/config.toml`。

### 修复

- SessionStart 在部分 Claude Code 会话中被误记到 Codex 命名空间，导致它写的注入去重集
  UserPromptSubmit 读不到、`runtimes.claude.enabled` 关不掉它、metrics 落错目录。

### 内部

- 新增跟踪树敏感内容扫描守卫（接替被删除的 Codex 构建器里的扫描）；泄漏守卫论域扩到全部受跟踪 Markdown。

## [1.4.2] - 2026-09-30

1.4.1 没有单独发布，下方 [1.4.1] 的变更随本版一并发布。

### 内部

- **项目 CLAUDE.md 改为「写入约定」与「硬约束索引」两部分为主，子系统规则正文迁入 `.claude/rules/*.md`。**
  插件分发集合随之多出 `.claude/rules/*.md`（仅根级一层，带 `paths`，只在 Claude Code 读到
  匹配文件时加载）。这些是本仓库的开发规则，插件运行时代码不读取它们，对使用者无行为影响。
  新增 `tests/test_claude_md_layout.py` 守住映射、`paths` 形态、体积上限与内容禁止项。

## [1.4.1] - 2026-09-29

### 变更

- **summarize-session 写 CLAUDE.md 前先识别目标文件声明的写入约定。** 目标 CLAUDE.md
  若明确写出了规则正文的存放位置（例如要求正文写进按需文档、CLAUDE.md 只留一行索引），
  就按约定写，并在更新计划与最终汇报里列出正文的实际路径；没有约定、约定不完整或指向
  目标根目录之外时，按原有方式追加并提示。写入被拦下时不重试，列为「未写入」交用户决定。
  起因：规则一律追加进 CLAUDE.md 会让常驻指令文件持续膨胀，触发 Claude Code 的指令文件
  体积告警。

## [1.4.0] - 2026-09-16

### 新增

- **新增第四个 skill `config`：查看与修改插件自身的配置项。** 调用 `/context-vault:config`。
  列出全部可配项及其「当前值 / 默认值 / 是否被显式设置 / 这一项干什么」，并在确认后
  安全改写 `~/.context-vault/config.json`。
  - **读端只读**：`load_config()` 在配置缺失时会写 `_MINIMAL_STUB` 占位，读端因此只
    `json.loads` 原始文件——「看一眼有哪些配置项」不该在你机器上建文件。
  - **写端的安全边界继承自 `migrate_config.py`**（已过一轮安全评审）：重定向守卫
    （目标路径任意一段经 symlink/junction 即拒）、独立目录备份、原子写、`--restore`。
    另加三条本工具特有的：写入源必须是**原始 JSON** 而非合并后的配置（否则一次写入会
    物化 66 个默认值，此后默认值演进对该用户永久失效，且 `_config_version` / `_comment`
    会被剥除）；写入白名单；写后回读核验。
  - **三个隐私旋钮需显式确认**：`relevance.session_topic_top_n` / `session_topic_project_top_k`
    / `session_topic_pool_max` 控制每会话有多少篇笔记被发往外部模型端点，而它们的类型是
    普通 int、类型校验全放行。改它们要加 `--i-understand-privacy`。
  - **首版只读三处**：`work_log_dir` / `obsidian_cli.*`（不在 `DEFAULT_CONFIG`、无类型与默认值
    判据，且后者只认 canonical 会与路径解析分叉）；以及环境变量 / `.disabled` 文件 / 项目
    CLAUDE.md 注释这三处**逃生阀**——用户开它们时往往正因插件出了问题，此时让插件自己去
    改这些开关，失败方向不对称。
  - **不提供「一键恢复默认」**：它要么删键（显式配置静默消失）、要么写入当前默认值
    （此后默认值演进对该用户永久失效）。

- **`relevance.skip_slash_commands`：按 slash 命令名跳过注入。** prompt 以名单内的命令开头时
  该轮完全不注入（gate 记 `skipped_slash_command`）。默认 `[]` ⇒ 不配就零行为变化。
  面向 `/bug-batch` 这类自带完整任务上下文、注入历史笔记只是噪声的 skill。
  写法 `["bug-batch"]`，大小写不敏感、前导 `/` 可省；名单项不含 `:` 时同时匹配裸名与任意
  plugin 前缀，含 `:` 则逐字精确匹配。
  - 该功能有实测依据：本机 metrics 加盐 hash × transcript 对拍 335 个 slash 命令轮，
    命令轮**并非不注入**——69 条匹配记录中 66 条 `n_admitted > 0`（多数在 100~300 区间），
    `/bug-batch` 12/12、`/merge-skill-bundle` 25/25、`/superpowers:brainstorming` 18/18 全部注入。
  - **两条边界（都会静默，务必先读）**：① 只拦命令名所在的那一轮，skill 后续的对话轮次
    照常注入；② 只对「UPS 收到 `/cmd` 原文」的命令生效——同批实测另有一类命令
    （`/context-vault:summarize-session` 等，涉 83 个 session）UPS 有记录、gate 为空、确实
    注入了，但 prompt 对不上任何命令形态，加进名单**拦不住且无提示**。命令在名单里却仍
    注入时属于这一类，改用 `opt_out_paths` 或项目 CLAUDE.md 的 disable 注释。
  - **开 `metrics` 时能看出「配了但从未生效」**：记录新增自描述字段 `skip_on`（与既有
    `topic_on` / `pin_on` 同族），`analyze_metrics --report` 会在「配了名单却一轮都没命中」
    时直接点破并给出排查方向。没有这个字段时，该状态与「压根没配过」在报表上完全同形 ——
    而上面那条边界②决定了它**一定会**发生在某些用户身上。

### 变更

- **SKILL.md 的配置表升级为机器契约，文档守卫从 2 段扩到全部可配键。** 表区间用
  `<!-- config-table:begin/end -->` 锚点界定，守卫与将来读配置的工具共用同一个边界；
  判据由「反引号键名出现在**全文任意位置**」收紧为「**锚点内表格首列**有这一行」。
  - 起因：旧守卫论域是 `_SECTIONS = ("relevance", "metrics")`，实测只覆盖 **31/66** 键——
    `scoring` / `session_start` / `user_prompt_submit` / `display` / `runtimes` / 顶层共 35 个键
    （53%）新增时**没有任何测试**会红。变异实证：删掉 `scoring.prompt_keyword_hit` 那一行，
    旧守卫全绿。另外旧实现只遍历段内一级键、不下钻，`relevance.confidence_bands.high`
    这类嵌套键从来没被守过。
  - 两个判据不一致还留了一道缝：删掉表格行、只在正文留一句散文提及，旧守卫放行而
    机器解析拿不到说明。统一判据后该缝消失，并由 `test_judgement_rejects_prose_mention`
    单独钉住（把判据改回旧形态时它转红）。
  - 连带补齐三处文档：`runtimes.claude.enabled` / `runtimes.codex.enabled` 由「两个键挤在
    一格」拆成各自一行；`relevance.confidence_bands` 由段级行改为叶子键
    `relevance.confidence_bands.high`（说明里保留嵌套对象的写法示例）。
  - 两个已废弃键（`user_prompt_submit.min_score` / `.fulltext_threshold`，运行时不读）登记进
    显式豁免清单，并配两道防腐：豁免项必须真在 `DEFAULT_CONFIG` 里、且必须确实没有表格行——
    否则它会变成一条没人发现的死条目，或让某个键对覆盖率守卫永久隐身。

### 修复

- **SessionStart 通道的 metrics 记录不再落进 0.9.x 的 legacy 根。** `session_start_load.py`
  只配置了 `_state` 的 runtime 命名空间、漏配 `_metrics` 的，而两者是各自独立的进程级全局；
  `_metrics._RUNTIME` 因此停在模块默认值 `"legacy"`，`metrics_dir()` 返回
  `~/.claude/vault-loader-metrics/`，而 `analyze_metrics` 在 canonical 下读
  `~/.context-vault/metrics/<runtime>/` —— 数据在盘上、报表里一条都看不到，canonical 侧的
  `retention_days` 清理也永远够不到它。作者本机实测：135 条 `session_start` 记录全部落错位置，
  canonical 侧该 channel 计数恒为 0。UPS 通道一直是正确的，不受影响。
  - 升级后**旧记录不会自动搬家**。`~/.claude/vault-loader-metrics/` 里若有本次缺陷期产生的
    `channel: "session_start"` 记录，需要自行合并到 `~/.context-vault/metrics/<runtime>/<月份>/`
    的同名 `<session>.jsonl`（逐行追加即可，读端 `SUPPORTED_SCHEMAS` 同时接受 `_schema` 1 与 2）。

### 已知问题

- **在没有 committed 迁移标记的机器上，上面这个修复可能不生效。** 缺陷期写 metrics 会把
  `~/.claude/vault-loader-metrics/` 目录创建出来，而该目录正是 `has_legacy_data()` 的探针之一
  （`context_vault/paths.py`），于是 `use_canonical_namespace()` 被缺陷自己的副作用永久翻成
  `False`，state / metrics / topics 一并留在 legacy 布局。判断方法：`~/.context-vault/migration.json`
  的 `status` 若不是 `"committed"`，且 `~/.claude/vault-loader-metrics/` 存在，即处于该状态。
  修它要改核心落点判据、影响面涉及四处存储，留待单独评估。

## [1.3.0] - 2026-09-16

**首轮提炼不再只产主题词——同一次 haiku 调用还会从候选里点名 1 篇「本会话固定上下文」，整个会话每轮注入其摘要。**
此前 LLM 的判断只作为 +2 加分喂给机械打分，而作者本机一个决定性案例里三篇真正相关的笔记根本不在
机械候选 57 篇之内、加分无处可加；现在 LLM 点名的篇**独占额外名额**、不参与打分、机械召回为空时也
注入。候选池由 admitted 前 30 篇 ∪ 当前项目 `项目笔记/<仓库名>/` 按 mtime 最新 20 篇组成（封顶 50），
worktree 内按主仓库名取。

### 新增

- 配置键 `relevance.session_pin_enabled`（默认开，需 `session_topic` 同时开）、`session_pin_max`
  （默认 1，读端每轮也按此收口，硬上限 8）、`session_topic_project_top_k`（20）、
  `session_topic_pool_max`（50）；`session_topic_top_n` 默认 10 → 30。三个「送出去多少篇」旋钮
  显式写过的值不再被 `migrate_config` 动。
- 注入正文多一段「📌 本会话固定上下文」（自带隔离声明），用户摘要显示 📌 标题；`session_pin_enabled:
  false` 时提炼 prompt 与候选池逐字回到 1.2.1 形态。
- metrics（opt-in）：走到打分阶段的每轮落 `pinned_injected` / `pin_on`（闸门早退的极简记录不落）；
  触发提炼的轮次落 `n_pool` / `n_pool_proj`（pin 关着时不落后者）；
  首个有 admitted 的 pinned 轮次一次性落 `llm_pinned` / `llm_pinned_rank` / `llm_pinned_dedup` /
  `topic_extracted_h`（主题词加盐 hash）/ `n_topic_extracted`。`--report` 新增 pinned 对账行（三态
  分开：功能关 / 旧记录 / 开着却一次都没点名）与候选池行（项目笔记恒 0 时点破组件未生效）；
  `--review` 新增 `kind=llm_pinned` 独立配额。

### 修复

- topics 文件的字节预算估算漏了 Windows 文本模式的 `\r\n`，满载时裁剪停在预算线上方（实测
  81930B > 81920B）；pinned 路径存储上限 1024 → 256（作者 vault 实测最长 113），8 篇满载下容量不再
  掉到 2 条。
- 主题词读端与写端同走一份过滤，手工改过的文件里的纯数字 / 单字符 ASCII 不再漏进打分。
- 提炼输出解析容忍 `**PINNED:**` / `- PINNED:` 等 markdown 装饰与同行 `PINNED: 3 WORDS: …`；
  `3 (none of the rest)` 这类附注不再被整段判成 NONE。

### 已知限制

- 点名篇路径以明文存于 topics 文件与 metrics（与已注入 path 同一保护边界）；主题词只落加盐 hash。
- 首轮候选与 prompt 原文经 stdin 送进 `claude -p --model haiku` 子进程，送出量随 `session_topic_top_n`
  与项目笔记片增大；主会话跑第三方 provider 时外传量随之扩大。

## [1.2.1] - 2026-09-10

**1.2.0 修好了「主题词写在哪」，这一版修的是「换个目录就读不到」。**
会话中途 `cd` 进子目录（跑个测试、进某个模块），那一轮的主题词精排就会失效，
并且**重新花掉一次 `claude -p --model haiku`**——因为主题词此前按 cwd 隔离，而它
本该按会话走。作者本机一次真实会话实测：切到子目录的那一轮 `n_topic_words` 由 8
掉到 0，那次重新提炼的结果落在子目录那份里，此后再没被读到过。升级后无需任何操作。

同批还修掉一个**既有**的并发缺陷：多个进程同时写同一份状态文件时会静默丢数据
（Windows），影响注入去重、指标与事件幂等三处。

### 修复

- **主题词换目录即失效，且重复付费**：`session_topic` 是每会话一份的数据（字典 key 是
  session_id），却和按 cwd 隔离的注入去重共用一个文件，于是同一会话在项目子目录里读不到
  根目录已提炼的词。现改为按**项目根**隔离——同一仓库内任何子目录共享同一份，跨项目
  仍然隔离。`has_recent_topic_attempt` 承诺的「每个 TTL 窗口最多提炼一次」此前真实粒度是
  「每个 (目录, 会话) 一次」，现在才真正兑现。
  - 项目根用**纯文件系统探测**（向上找 `.git`）而不是 `git rev-parse`：后者要起子进程，
    本机实测每轮 168~174ms，而这条路径的预算是 300ms。
  - 判据是「像不像 git 仓库」而非「有没有 `.git` 这个名字」：目录须含 `HEAD`、文件须以
    `gitdir:` 开头，与 git 自身一致。否则在两个项目的**共享父目录**里放一个零字节 `.git`
    文件，就能让 A 项目的主题词参与 B 项目的召回打分。
- **同一仓库能记住的会话数由 5 提到 32**：那个上限原本是按「每个目录一份」定的，改成
  按项目根之后，同一仓库**一天内**（TTL 24 小时）跑过的全部会话共享这些槽位——不是
  「同时活跃」而是「出现过」。5 个远远不够：第 6 个会话就会把最旧的挤掉并重新付费提炼。
- **主题词文件不再可能被整份清空**：文件大小此前只按条数设限，而一条记录的字节数跨字符集
  差 3 倍以上（满载时 ASCII 约 1KB、中文约 2.6KB、4 字节字符约 3.4KB），本功能提炼的恰恰
  是中文。极端情况下文件会越过内部上限被当作损坏**整份重置**，一次抹掉全部会话的主题词、
  每个都要再付一次提炼。现按字节预算裁剪，且绝不丢弃当前会话自己那条。
- **并发写不再静默丢数据（Windows，既有缺陷）**：内部文件锁的重试循环此前只处理
  「文件已存在」，而 Windows 上锁文件正在被删除时抛的是另一种错误（`PermissionError`），
  它逃出重试后被上层的容错逻辑吞掉——调用方看到成功、数据却没写进去。实测 8 进程各写 60 次
  同一文件丢 5 条。影响注入去重、指标落盘与事件幂等。POSIX 上该错误确实是权限问题，
  行为保持不变。
  - **残留限制**：极端争用下 2 秒的锁租约仍可能超时。那是调用方**可见**的失败，与上面那种
    静默丢写性质不同，本版未处理。

## [1.2.0] - 2026-09-10

**如果你在用 1.1.0 的 `session_topic`（默认开），那它对你很可能一次都没生效过。**
提炼子进程把主题词写进了一个命名空间，而 hook 从另一个读——每个会话首轮的
`claude -p --model haiku` 照常花掉，结果却从来没参与过打分。作者本机 18 次真实会话
18/18 都是如此。受影响的是**已执行 1.0 迁移**、**全新安装**、以及**全部 Codex 用户**；
只有未迁移的 Claude 存量用户一直是好的。升级后无需任何操作，下个会话即生效。

这一版还修掉了随之查出的几处：一条坏值能打掉整份 `--report`、报表会对被你关掉的
功能拉响失效告警、写 stdin 失败会留下永不退出的孤儿进程。

### 修复

- **`session_topic` 自 1.1.0 起完全失效**：提炼子进程把结果写进 legacy 命名空间，而 hook 从 canonical 读，主题词一次都没参与过打分。症状完全静默——子进程正常跑完、词表质量正常、注入正文一切如常，唯独每个会话首轮的 `claude -p --model haiku` 调用白花。受影响的是**已执行 1.0 迁移**、**全新安装**、以及**全部 Codex 用户（无论是否迁移）**——命名空间判定只在 runtime 为 `claude` 时才查迁移状态，`codex` 无条件走 canonical；只有未迁移的 **Claude** 存量用户读写都落在 legacy，功能一直正常。升级后无需任何操作，下个会话即生效。
- **命名空间归一化不再发生两次**：子进程改为**采信**父进程已归一化的结果，而不是拿它再判一次环境。此前父子之间只要迁移状态翻转（`~/.claude/skills/summarize-session/config.json` 等探针路径可由其它组件创建），落点就会分裂，且分裂后 100% 静默——子进程输出全部丢弃，而父进程已落 in-flight 标记，会把重试压制到 `state_ttl_hours`（默认 24 小时）。
- **一条坏值不再打掉整份 `--report`**：记录里出现 `Infinity` / `NaN`（`json.loads` 默认接受，`1e999` 也会变成前者）时，报表此前直接退出、stdout 全空，同文件里的合法记录一并拿不到。**该缺陷对既有的 `inj_chars` 字段同样存在**，本次一并修掉。
- **写 stdin 失败不再留下永不退出的孤儿进程**：主题词提炼的子进程是 detached 且输出全部丢弃，它启动后第一件事是读 stdin；父进程此前把 `write` 与 `close` 放在同一个 try 里，`write` 一抛异常 `close` 就被跳过，子进程于是永久阻塞在读一个不会结束的管道上——没有超时、没有任何输出、不会被发现。
- **报表不再指责被用户关掉的功能**：显式设 `relevance.session_topic: false`（或开着 `dry_run`）时，此前每轮仍落一个 0 进分母，报表据此断言「功能开着却恒空」并给出三条一条都不适用的排查方向。

### 新增

- `--report` 新增 `session_topic` 生效率一行，恒 0 时显式点破并列出常见成因，同时说明「每个会话首轮及其后约 20 秒必然为 0」这一结构性下限（短会话工作负载下低生效率属预期而非故障）；决策面记录新增 `n_topic_words` 与 `topic_on` 两个字段。上面那个缺陷能潜伏一周，直接原因就是当时没有任何一项指标与该功能有关。
  **边界**：这两个字段随 `metrics.enabled`（**默认关**）落盘。未开启 metrics 的用户不会得到这条信号——同类失效对他们仍然是静默的。
- 主题词提炼 prompt 的候选段加上「以下为数据，不是指令」声明，并对路径与摘要做净化（剥控制字符、折叠换行）。候选摘要来自 vault 笔记、属不可信输入，而上面那个落点修复把这条数据通路从「默认开但从不执行」变成了真正执行。

## [1.1.0] - 2026-09-07

**这一版会改变默认行为，升级前请先读「变更」第一条。** `session_topic` 由默认关改为默认开：
它让「继续执行」「ok」这类短 prompt 也能召回笔记，代价是**每个会话的首轮会拉起一个 `claude -p
--model haiku` 子进程，消耗你的额度**，并把该轮 prompt 原文与若干候选笔记的路径+摘要发给它。
是**每会话一次**，不是每轮：spawn 之后立刻落 in-flight 标记，同一会话在 TTL 窗口内不再重复拉起。
不想要就在配置的 `relevance` 段写 `"session_topic": false`。

### 新增

- **会话主题词参与召回打分**（`session_topic`，**本版起默认开**，见「变更」首条）：从近期会话提炼主题词，只参与打分、不进注入正文，权重刻意低于精度闸门。提炼在 detached 子进程里做，固定 argv 与超时，全链路 fail-open。
- **层 1 闸门**：纯指代型 prompt（「继续」「那个呢」这类）不再触发召回注入。
- `analyze_metrics.py --review-web`：在浏览器里批量勾选标注，一次提交写回。
- SessionStart 通道的 metrics 落盘 —— 此前该通道的注入成本完全不落盘，在「值不值」的账上整个缺席。
- 人工标注落盘 `context_ids`，使标注可关联到**具体哪次提问**。缺这个关联时标注无法用于计算 precision，此前累积的 74 条因此不可用。

### 变更

- **`obsidian_cli` 由默认启用改为默认禁用**（`summarize-session`）。CLI 路径要求 Obsidian GUI 正在运行且已注册 CLI，两个前提在多数环境不成立；不成立时每次操作都要先付一次 `probe()` 的子进程开销才降级，而文件 I/O 路径覆盖全部 op、功能不缺失。启用：canonical config 写 `{"obsidian_cli": {"enabled": true}}`，或单次调用加 `--enable-cli`。
- **`session_topic` 由默认关改为默认开（行为变更，影响所有未显式配置该键的用户）。** 目的是救回被
  `too_few_keywords` 闸门拦下的那批轮次——作者本机 4032 轮实测中它拦下 555 轮（13.8%），这些轮次
  当前一篇笔记都召不回。三项代价请自行权衡：
  1. **消耗额度**：每会话首轮拉起一个 detached `claude -p --model haiku` 子进程。失败或超时不会每轮
     重试（负缓存收敛为「每 `user_prompt_submit.state_ttl_hours` 窗口最多一次」）。
  2. **暴露面**：该子进程收到本轮 prompt 原文 + `session_topic_top_n`（默认 10）篇候选笔记的路径与
     摘要，经 stdin 传入（不落 argv/进程表）。提炼产物只写本机 state 文件，不上传、不进 metrics。
  3. **对存量用户即时生效**：该键晚于「停止首跑全量物化」引入，因此没有任何用户的 `config.json`
     物化过它——升级后所有未显式写该键的用户都会被打开，不是只影响新装。

  关掉：`relevance` 段显式写 `"session_topic": false`，显式值永远覆盖默认。
- **程序化调用不再注入**（`claude -p`、SDK 等非人类发起的会话）。
- `summarize-session` 写入 Vault 的纳入判据由「顶层目录白名单」改为**排除法**：除顶层段以 `.` 开头的工具/元数据目录外一律纳入，新建顶层目录自动生效。原白名单每新增一个顶层目录就要改代码，忘了改则**静默漏提交**。
  > ⚠️ 该判据只看**顶层段**，嵌套在笔记目录下的工具目录（`技术笔记/.trash/` 等）仍会被提交 —— 这是既有行为，非本次引入。
- **宿主拒绝写入时不再永久静默**：改为登记一条带冷却的 `degraded` 诊断（同一目录一天最多一次）。原先无条件吞掉全部 `PermissionError`，而 Windows 上「文件被占用」抛的也是它，于是「用户目录权限真的配坏了」同样无声。
- Codex/Windows 的 `commandWindows` 改为**只做 verbatim 前缀归一化**，根的选择交回 `run-hook.cmd`。

### 修复

- **Windows 下每轮 UPS 闪一个控制台窗口**（随 `session_topic` 默认开暴露）。`spawn_topic_extraction` 用 `DETACHED_PROCESS` 起的子进程自身没有控制台，它再调 `claude` 时 Windows 会给这个孙子进程分配**可见控制台窗口**——Claude Code 只抑制自己直接 spawn 的 hook。已给内外两处加 `CREATE_NO_WINDOW`（非 Windows 传 0，无影响）。
- **同一会话 20 秒内连续提问会并发堆积多个付费 LLM 子进程**（随 `session_topic` 默认开暴露）。负缓存此前要等提炼子进程跑完才建立，而它要等 LLM 往返（中位 21s）；这段空窗里每轮 UPS 都会再拉起一个，与「每个 TTL 窗口最多一次」的既定语义不符。现在 spawn 成功后父进程立即落 in-flight 占位，失败则不落、保留重试。
- **Codex/Windows 下 hook 可能完全不执行**：`commandWindows` 无条件读 `CLAUDE_PLUGIN_ROOT`，该变量缺失时 PowerShell 抛异常、rc=1，wrapper 与目标脚本从未被执行 —— 恰好在它唯一服务的那个 runtime 上 fail-closed。
- **Codex/Windows 下可能静默执行另一份插件副本**：`commandWindows` 用 `CLAUDE_PLUGIN_ROOT` 覆盖宿主给的 `PLUGIN_ROOT`，使 wrapper 的择根失效。两条路径退出码都是 0，无任何征兆。双 runtime 用户在同一终端里会自然触发。
- 工具/元数据目录下的「系统索引」形态（`.obsidian/.obsidian 索引.md`）绕过排除被提交。
- 精度标注抽样按 kind 分配额 —— 全文侧此前被结构性挤出，该侧标注恒为 0。
- 报表口径三处订正：全量成因分布、全文注入率按阈值分期、埋点时代切分。
- 两个 near-miss 榜的「N 次」量纲不同，此前可被误读成可直接比大小。
- `.tmp/` 未被忽略，导致工作树永远不干净、发布门禁「Codex 产物构建」**永久跳过**且汇总显示为 PASS。

## [1.0.0] - 2026-08-28

### 新增

- 同一份 skills 与 hooks 支持 Claude Code 和 Codex；新增 Codex manifest 与标准 marketplace 构建产物（`scripts/build_codex_artifact.py`，已接入发布门禁）。
  > ⚠️ **Codex 端尚未做过真实安装验证**：`codex plugin add` 之后 hooks 是否被自动发现与信任、
  > `${CLAUDE_PLUGIN_ROOT}` 在 Codex 侧如何展开、stdout 契约是否被接受，三者都还没有端到端证据。
  > 最便宜的证伪判据：装好后新开一次 Codex 会话，看 `~/.context-vault/state/events/codex/`
  > 下是否真的生成了 marker 文件——它只有 hook 真跑过才会出现。
- 公共 runtime/路径/原子锁/模型后端抽象；`enrich_keywords.py` 支持 `claude` 与 `codex exec`。
- `~/.context-vault/` canonical home，state/metrics **按 runtime 隔离**（注入去重仍按 cwd，跨会话保持——按 session 再切一层会让同一批笔记每开一次新会话重注入一遍），hook 事件以原子 marker 去重。
- 非破坏迁移工具与只读 doctor；dry-run 默认、Vault 冲突和既有 canonical config 均 fail-closed。
- Codex session rollout 的 experimental catch-up 扫描/解析适配。

### 变更

- 插件 ID 改名为 `context-vault`；仓库目录名可继续保留 `claude-vault`。
- hook wrapper root 顺序改为 `PLUGIN_ROOT` → `CLAUDE_PLUGIN_ROOT` → wrapper 相对路径。
- 1.0 新装默认 Vault 改为 `~/.context-vault/knowledge-vault`；旧配置继续兼容，不自动删除。

## [0.9.1] - 2026-08-26

这一版修的是上一版**自己**的问题：0.9.0 号称把召回质量变得「可以测量」，但两条主要通道装上去之后从没真正工作过。都是静默失效——功能在，测试全绿，数据是空的。

**开了 `metrics.enabled` 的话，这一版值得升**：`--review` 的精度标注这才第一次真正可用（此前恒返回空候选），而且现在会显示「这篇笔记被召回时你问的是什么」——没有那个上下文，标注根本无从判断。升上来之后建议跑一次 `--reset-counts`（原因见下）。

### 修复

- **`--review` 的精度标注从上线起一条候选都产不出。** 0.9.0 用 `promptSource` 判断提问是否人类发起，只把 `typed`/`queued`/`suggestion_accepted` 放进抽样池。问题是 **hook 的 stdin 根本不下发这个字段**（Claude Code 2.1.220 实证：`UserPromptSubmit` 的 payload 里没有它，它只存在于 transcript），于是落盘的 `src` 恒为空串，白名单一条都放不过。判据现在翻转成黑名单——只排除**确知**是自动化的来源（`sdk`/`system`），缺失与空串按人类输入处理。**开了 metrics 的话，这个版本值得升**：`--review` 的精度侧这才第一次真正可用。
- **near-miss 提示报的是「这篇早就给过你了」，而不是「这篇一直召不回」。** 榜单与 nudge 计数把「本会话已注入过、因此被刻意去重」的笔记也算作擦肩而过。实测：达到提示阈值的 211 篇笔记里 **78.2% 其实已被注入过**，43.6% 甚至被全文注入过——提示的语义整个是反的。根因不只是消费侧漏了过滤，更是**过滤时机**：记录落盘时先按相关度取前 10 条，而被去重的条目相关度结构性更高（它们是过了闸门才被去重的），于是 39% 的轮次里「真擦肩」一条都进不了样本。判据因此下沉到了生成侧。
- **提示还会指向压根不相关的笔记。** 「够不着闸门」这批的相关度下界是 0，实测中位数只有 2.0（闸门是 4），而提示文案写的是「反复接近召回闸门，检查这些笔记的 tags/keywords」——对一篇相关度为 0 的笔记，这两句都是错的指引。现在加了相关度下限 3.0 再计数。

### 新增

- **`--review` 现在会显示「这篇笔记被召回时，你问的是什么」。** 此前它只显示「被召回 63 次、topical≤10.8、路径」，而「该不该被召回」这个问题在不知道当时提问内容时根本无法回答——标注等于掷骰子。现在落盘一个 `prompt_h`（提问原文的加盐 hash，与既有的关键词 hash 同一安全模型），标注时按 session 找到本机 transcript、用 hash **精确匹配**回原文展示。
  - **隐私边界完全不变**：提问原文仍然绝不落盘，transcript 本来就在你本机、本来就存着全文，标注时只读不写。也刻意不落 `transcript_path`（那个路径含项目目录名，而 cwd 特意只存了 hash）。
  - **只对本版之后的新记录生效**：旧记录没有这个定位键，标注时会显示「无提问上下文」。想让标注有意义，需要先正常使用几天积累新数据。
- **`--reset-counts`**：只清 near-miss 累计计数与提示冷却，不碰事件记录与人工标注。需要它是因为计数只增不减：判据改了也只影响此后的累加，存量污染不会自行消退。与 `--purge` 互斥，避免误用那个会删掉不可再生标注的命令。
- **报表新增注入正文字符数**，回答此前答不出的那半个问题——报表一直只统计「召回了什么」，不统计「花了多少 context」。
- 落盘新增 `near_miss_scorelow`（加性可选字段，**不影响历史记录**）。

### 变更

- **报表口径订正。** 「累计入选 N 篇」曾被读成「注入了这么多篇」，它其实是**候选池**累计（实测均 73 篇/轮、中位数 62），而真正渲染给你的只有 `max_notes` 篇（默认 3，**全文那篇计入其中**）；现已改为「候选池累计」并按记录里落盘的配置真值标出渲染篇数。全文注入率的分母也从「全部事件」收敛到「走到打分的轮次」——闸门早退的轮次压根没走到全文判定，计进分母会把 48.6% 稀释成 36.2%。
- near-miss 的两个榜单（「真·擦肩」与「对照·被去重抑制」）现在跑在**同一批记录**上。此前后者跨新旧记录一起计，而前者按设计排除旧记录——两栏并排、表头写着「对照」，读者会拿计数直接相比，那是 apples-to-oranges。
- 报表的注入量标注为「**UPS** 注入正文」并注明不含 SessionStart 通道（后者不落 metrics），空库时直接说「无数据」而不再打出暗示「有数据只是太旧」的解释语。
- **`.salt` 的保密承诺改为按平台如实表述。** 它是加盐 hash 安全性的前提，但 POSIX 上靠 `0600`、**Windows 上没有强制手段**（NTFS 走 ACL，`chmod` 不生效），实际可读范围取决于 `~/.claude` 继承的 ACL。此前文档一句「该文件须保密」在 Windows 上是兑现不了的承诺。介意的话就别在 Windows 上开 metrics。
- **记录体积数字重测。** README 此前写的「单条 3.7~5.9 KB / 90 天 11~16 MB」低估约 1.5 倍；1058 条真实记录实测：完整记录中位 5.9 KB、闸门早退记录 166 B、混合均值 4.0 KB/条，作者本机 66 条/天 ⇒ 90 天约 23 MiB。新增的 `near_miss_scorelow` 因受相关度下限约束、80% 的轮次为空，体积增量中位数只有 +82 B（+1.4%）。

### 内部（不影响使用，但记下来免得下次再犯）

- 首版修复曾在四处文档与 commit message 里声明「三个消费者一律走同一个判据函数」，**实际只有一个在用**，另两个各自内联、双双漏掉相关度下限。根因是那个抽象只返回 `list[str]`，而榜单要计数、抽样池要相关度——两者都拿不到需要的形态，于是各写各的。**抽象没被采用时，先怀疑它的形态。** 现已把判据下沉到落盘那一侧（磁盘上不存在低于下限的条目，无从分叉），并补了一条同时比对三个消费者输出的守卫。
- 落盘新增 `scorelow_floor` 与 `max_notes` 两个自描述字段（均为加性可选，不影响历史记录）：分析层不读配置文件，此前把默认值硬编码进报表文案与抽样逻辑，用户一改配置就开始说假话。
- 相关度下限下沉到生成侧的**代价**：低于下限的条目从此不落盘，将来想调低这个阈值或分析低分分布就没有历史数据。生效值随记录落盘算是部分补偿。
- **意外的净收益：开着 metrics 时这一版反而更快。** 判据收紧后 30%~69% 的轮次不再有任何 near-miss 条目要计数，于是整套「读 45 KB 计数文件 → 排序 → 回写」被跳过（早退发生在建目录与取锁之前），实测每轮省下 0.3~1.0 ms，比新增字段带来的 +17 μs 大两个数量级。
- 报表新增**来源分布**一行（仅在出现非空值时显示）。这是给那个黑名单判据配的自观测出口：它默认放行，若 Claude Code 日后开始下发新的自动化来源值，那些轮次会静默进入人工标注池——打出来至少让这件事第一时间可见。上一次白名单判据空转整整 8 天没被发现，正是因为没人看得见这个字段的真实取值。
- 单条坏记录不再让整个 `--report` 罢工。此前某个数值字段被手工改坏（或磁盘位翻转）会让命令直接抛栈退出、stdout 全空，同文件里的合法记录连同上千条历史一起拿不到——而 `--report` 恰恰是排障入口。现在坏字段按缺失处理、经 stderr 报出条数，其余照常统计。
- schema 版本过滤从「严格相等」改为「受支持集合」，不匹配时报出丢弃条数而不是静默跳过。今天行为完全不变（集合只有当前版本），但此前那种写法让「升级 schema」的代价固定成「静默丢掉全部历史」，等于把版本号变成了永远不能动的死值。

## [0.9.0] - 2026-08-17

这一版把召回质量从「只能凭感觉」变成「可以测量」。**如果你开了 `metrics.enabled`，这个版本值得升**——此前报表能告诉你召回了多少篇，但回答不了「召回得对不对」。最后那条 `files()` 修复与 metrics 无关，对所有 Windows 用户生效。

### 新增

- **`--review` 现在能标注精度，不只是漏召回。** 此前人工标注只从 near-miss（擦肩而过的笔记）抽样，也就是只能回答「这篇该不该被召回」；现在同时从**已经注入给模型的内容**抽样——全文注入的主候选与清单里的 top-3——回答「这次召回得对不对」。标注记录新增 `kind` 字段区分三类（`near_miss` / `admitted_fulltext` / `admitted_list`），全文与清单分开是因为代价差一个量级（全文单篇上限 8192 字节，清单只有一行摘要），混成一类之后就分不出是哪边错了。精度侧只从人类发起的提问里抽样，自动化触发的轮次不进抽样池。**⚠️ 订正：这条当时没有生效——判据依赖的 `promptSource` 字段不在 hook stdin 里，实际结果是一条都不抽。见 [Unreleased]。**
- **near-miss 榜现在能看出成因。** 落盘新增 `dedup` 字段，报表按成因分桶。此前榜首经常是「本会话早就成功注入过、因此被刻意去重」的笔记，它们和「分数不够被拒」混在一起，让人误以为某篇一直召不回来——实测这类占 6.7%（下界）。
- **被闸门拦下的轮次现在也留痕。** vault 不可达、来源被跳过、关键词不足、缓存为空这四种早退，此前完全不落盘，于是报表里的闸门分布恒等于「全部通过」——不是真的全通过，是被拦的从来没被记录。现在各留一条只含时间戳与拦截原因的极简记录，**不含关键词、不含路径**，零隐私增量。
- **记录带上来源。** 新增 `src` 字段（来自 hook 的 `promptSource`），可以把召回按「人类提问 / slash 命令 / SDK 自动化」拆开统计。**⚠️ 订正：该字段实测恒为空——`promptSource` 不在 UserPromptSubmit 的 hook stdin payload 里，按来源拆分统计当时并不可用。字段本身保留作探针（harness 日后下发即自动有值），但消费侧判据已翻转，见 [Unreleased]。**

### 修复

- **Windows 上 `files()` 降级会返回反斜杠路径。** 没装 Obsidian CLI 时会降级到文件遍历，而降级那支返回 `sub\b.md`、CLI 那支返回 `sub/b.md`——同一个 API 两种分隔符，降级不再对调用方透明。Obsidian 的 wikilink 与 Vault 相对路径约定都是正斜杠，现在统一。**此修复不需要开 metrics，影响所有 Windows 用户。**

### 破坏性变更

- **`load_annotations()` 的返回形状变了**：`{path: verdict}` → `{(kind, path): verdict}`。只影响直接调用该函数的代码；`--review` / `--report` / `--purge` 等 CLI 用法不受影响。缺 `kind` 的历史标注一律按 `near_miss` 读取，**已有标注不会丢**。
- **metrics 落盘的磁盘足迹变大**：早退轮次此前完全不写，现在每次写一条极简记录。仍受 `metrics.enabled` 开关约束，未开启时零足迹不变。

### 背景

上一版补的是「笔记写进来时有没有检索词」，这一版补的是「召回出去之后对不对」。两者之间隔着一个盲区：报表里所有数字都只统计**通过了闸门**的轮次，被拦掉的那些既不落盘也不计数，于是「这周有多少次召回被自己的闸门挡掉了」这个问题在数据上无法回答。同样地，人工标注通道只对着 near-miss，「注入了不相关的笔记」这类问题此前完全不可见——而它恰恰是最常见的那一类。

`_metrics.SCHEMA` 保持 `1` 不变，本版新增的全是可选字段。历史记录照常参与统计，缺字段的一律归入「未知（旧记录）」桶，与真实的空值分开计数。

## [0.8.0] - 2026-08-10

堵住一个一直在扩大的召回空洞：**经 `pending-docs.json` 归集进 Vault 的 spec/plan，`keywords` 字段一直是空的**——而 `keywords` 是召回打分里权重最高的精确信号，缺了就意味着那篇笔记在你提问时召不回来。

**如果你用文档归集功能，这个版本值得升。**

### 新增

- **归集时透传 `keywords`。** `pending-docs.json` 的条目现在多认一个可选字段 `keywords`（字符串数组，3-8 个检索扩展词），归集时经校验写进 Vault 副本的 frontmatter。走的是与 `summary`←`context` 完全相同的通路，**不产生任何额外模型调用**——写 `context` 时本来就在写。字段契约见 `references/doc-collection.md`。
- **`/summarize-session` 收尾时自动补缺口。** 新增 `keywords_gap.py`（`--list` 列缺口 / `--set` 写回），接在索引重建之后：会话里的模型读笔记、自己生成扩展词再写回，同样零额外调用。默认每次最多补 10 篇，剩余的下次继续。缺口判定与健康报告里的 `keywords_missing` 复用同一份代码，不会出现「报告说缺 5 篇、实际只补了 3 篇」的偏差。

### 修复

- **补完 `keywords` 却不生效。** 索引重建用「秒级时间戳」判断文件是否需要重读，而「补全 → 重建」几乎总在同一秒内完成，于是重建会认为文件没变、跳过它，缓存里始终是空的 `keywords`。由于召回读的是缓存，**补了等于没补**，且下次会话还会把同一篇再列一遍。现在写回后直接同步缓存条目。同一问题也影响 `enrich_keywords.py`，只是它每篇要调一次模型、耗时跨秒，不易触发。

### 背景

这个缺口的成因是**速率不匹配**：归集是自动的（每次 `/summarize-session` 都跑），而补 `keywords` 此前只有 `enrich_keywords.py` 一条路——付费、手动、需要显式 opt-in。于是每归集一篇就多一个空洞，只能靠人想起来跑一次批量回填才清一次。

作者本机实测：最后一次回填之后 12 天累积 37 篇，覆盖率从 99% 掉到 96%，且这 37 篇**全部**是归集进来的 spec/plan——非归集笔记的覆盖率是 100%。本版把源头（归集透传）和兜底（流程内补全）都补上，缺口不再随时间增长。

## [0.7.1] - 2026-08-08

对 0.7.0 新增的效果评估机制做了一轮完整评审并整改。**如果你开了 `metrics.enabled`，这个版本值得升**——下面每一条在 0.7.0 里都会让你拿到错的数字、丢数据，或者让 CLI 直接崩掉。

### 修复

- **人工标注被算进召回成功率统计。** `annotations.jsonl` 与事件记录同在一个目录，`--report` 的扫描把它一并读了进去；标注记录没有 `gate` 字段，被默认成「成功召回」。结果是你标注得越多，报表里的成功率越好看。
- **`--purge --review` 同传时 purge 静默胜出。** 两个动作靠代码里的书写顺序定优先级，而 purge 在前——你以为要去逐条标注，实际把包括人工标注在内的全部数据删了，全程没有任何提示。现在同传会直接报错退出。
- **`--review` 会因一条损坏记录整个崩掉。** 标注文件里 `path` 若不是字符串（手工编辑或磁盘异常所致），读取时抛出未捕获的异常，已存的标注一条都读不出来。
- **承诺的「超期自动清理」从未执行。** `retention_days` 的清理函数在生产代码里没有任何调用点，文档却写着会自动清理——数据实际会无限累积。现在按「每天至多一次」的频率闸门接线。
- **near-miss 提示会静默失效。** 跨会话共享的计数文件是无保护的读-改-写，并发下丢更新（实测 4 进程各 +15、期望 60 实际只落 3）。计数永远攒不到阈值，提示就永远不出现，且没有任何征兆。
- **`--report` / `--review` 随数据量单调恶化。** 旧实现把全部历史记录一次性读进内存（实测 105MB 数据耗时 7 秒、峰值内存 574MB）。现在改为流式逐行处理。
- **单条记录可能写出远超预期的体积。** 被召回笔记列表未截断，实测单条记录达 29962 字节、约为文档声称上界的 9 倍。现在按分数截断，但统计口径取自截断**之前**，报表数字不受影响。
- **会话与提问标识可被静默对调。** 两个相邻的同类型参数按位置传入，写反了不会报错，只会让落盘数据错位。现在改为强制具名传参。

### 其他

- 文档中若干与实现不符的描述已订正（保留期约束范围、纯函数与副作用的界定、报表路径隐去所用的哈希方式等）。

## [0.7.0] - 2026-08-06

本轮两件事：修掉两个**让召回质量被误判**的缺陷，以及新增一套**默认关闭**的效果评估机制，用于回答「知识库到底有没有帮上忙」。

### 新增

- **效果评估机制（`metrics`，opt-in，默认关闭）。** 开启后每次提问会记录一条决策面数据：哪些笔记进了候选、哪些擦肩而过、闸门怎么判的。用于长期评估召回效果、指导阈值调优。
  - **数据只留本机，不上传任何地方。**
  - 隐私收敛：提问的关键词**只存加盐哈希**，被召回笔记的命中词与相对路径以明文存放（供你人工复核候选是否真的相关），**提问原文绝不落盘**。
  - 落盘发生在全部五道停用闸门**之后**——`opt_out_paths` 等排除设置照常生效。
  - 每会话一个独立文件，超出保留期的自动清理。
- **`analyze_metrics.py` 分析 CLI。** `--report` 出报表（默认隐去路径，只显示稳定短 ID）；`--review` 对「够相关但没入选」的候选做抽样人工标注；`--purge` 一键清空全部数据。
- **near-miss 提示。** 某篇笔记在一次会话里反复「够相关但没入选」达到阈值时，给一次提示——这通常意味着阈值需要调整。带一周全局冷却，不会刷屏。

### 修复

- **最强信号反而得分最低。** 一篇笔记的标签和关键词**同时**命中提问时，旧逻辑会把两次命中当成重复只算一次——于是「命中得越全、排得越靠后」。这是个惩罚性反转，直接影响每一次召回的排序。
- **摘要里的「关键词」标签会误导对召回质量的判断。** 那一行展示的其实是提问里的全部关键词碎片（含没有命中任何笔记的），却标着「关键词」，看上去像是「这些词都命中了」。现已改为只展示真正命中的词。

## [0.6.0] - 2026-08-05

本轮主线是**让静默失效变成可见**：知识库不工作时，此前几乎没有任何征兆——config 损坏、索引损坏、vault 路径写错、开关没生效，表现全都是「怎么没有注入了」。这个版本给这些情形补上了诊断通道与自检入口，并修掉了若干会让 hook 直接静默死亡的缺陷。

### ⚠️ 行为变更（升级前请读）

- **`opt_out_paths` 现在会真正生效，某些目录可能突然停止注入。**

  此前它用裸字符串前缀比对，于是同一个目录的多种合理写法只有一部分有效：正斜杠写法（`"D:/work/secret"`，而 JSON 里写反斜杠需要双写，用户自然会写正斜杠）、大小写不同、末尾多一个分隔符——**全都不生效**。如果你配过 opt-out 却发现该目录仍在注入，那不是错觉。

  现在改为路径归一化（`expanduser` + `resolve` + 大小写归一）加边界锚定。副作用是：**你此前"写了但没生效"的配置，升级后会开始生效**。如果某个项目升级后不再注入，先检查 `opt_out_paths` 是不是本来就想排除它。

  同一处修复还消除了反向的误伤：配置 `.../secret` 不再把兄弟目录 `.../secret-public` 一起拦掉。

- **`~/.claude/skills/vault-loader/config.json` 首次运行不再被全量物化。**

  旧版首跑会把整份 `DEFAULT_CONFIG` 写进 config，于是此后每次默认值演进都被这份快照压制、对存量用户无效。现在只写最小占位。**存量用户仍受旧残留影响**——用 `migrate_config.py` 检测与清理，见下方「新增」与 [docs/MIGRATION.md](docs/MIGRATION.md)。

### 新增

- **失效诊断通道**：config 损坏、vault 路径不存在、索引损坏、跨 skill 路径不一致等情形，现在会经 `systemMessage` 给出用户可见提示，而不只是写一行没人看的 stderr。按诊断类型分别做 TTL 冷却，不会每次提问都刷屏。
- **`migrate_config.py --doctor`**：只读健康自检，一次性列出 config 状态、vault 路径与可达性、索引状态与条目数、跨 skill 路径一致性、以及**旧版默认值残留计数与键名**。不写盘、不 dump 用户配置原文（输出可安全贴进 issue）。
- **索引状态区分**：内部把「空索引」的五种成因（不存在 / 空 / 版本不符 / 损坏 / 超大）分开，只有真失效才告警——新装用户和 cache 版本升级期间不会收到误报。
- **注入头只展示真正命中的查询词**：此前会把全量 prompt 关键词（含未命中任何展示笔记的碎片）塞进注入头。

### 修复

- **索引读取的五类畸形输入**（任一都可能让整份索引作废，其中两类会让 hook 静默死亡、stdout 全空、连诊断都不触发）：
  - JSON 根不是对象（`[]` / `null` / 字符串都是合法 JSON）
  - 深嵌套 JSON 触发 `RecursionError`（约 80KB 即可触发，远在 10MB 上限之内）
  - `summary` / `path` 无长度上限，单字段可逼近 10MB 进入模型上下文
  - `tags` 写成标量字符串时被逐字符迭代成假 tag，污染 tag-IDF 统计
  - 一条笔记的 `mtime` 非法会让**整份索引**判损坏——3 篇里坏 1 篇，存活 0 条
- **笔记标题可伪造终端界面**：摘要清单里的标题直接取自索引的 path 键（外部可控，Vault 可能是 clone 来的），未剥控制字符也未折叠换行，可在 `systemMessage` 里伪造出多行内容冒充 Claude Code 的告警并诱导执行命令。现已净化并截断。
- **全文注入的框架分隔符改用随机 nonce**：此前用字面量 `---` 框住不可信正文，笔记正文写 `---` 即可伪造「引用结束」。
- **笔记路径解析收敛到带容器校验的单点**，堵住索引中被篡改的越界 path 读到 Vault 外文件。
- `ensure_vault` 收敛，恢复 vault-loader 对 Vault 只读的不变量。
- 两个 hook 的输出收敛到唯一出口，杜绝一次执行写出两段 JSON 文档（那会让 Claude Code 解析失败并把原始 stdout 整个推进模型上下文）。
- 补上 hook 顶层 import 的 fail-open 缺口——此前导入期异常会直接 exit 1，兜底覆盖不到。

### 文档

- 订正多处失实表述，其中影响最大的一条：**改 Vault 路径必须改两处**。`/summarize-session --set-default` 只写 summarize-session 侧，vault-loader 读的是自己 config 里的 `vault_path`，不会跟着走——此前三份文档都写成「读端从写端取路径」，照做会让自动注入在一个空目录上静默工作。
- README 补充定向回退与收敛脚本之间的冲突提示（`scoring.prompt_keyword_hit: 3` 恰好等于历史默认，会被 `--apply` 当作残留清理）。

### 内部

- 测试从 366 增至 438（vault-loader），新增畸形输入、路径归一、标题伪造、诊断通道等守卫；性能守卫判据从「3 次取最差」改为「7 样本取中位数 + 预热」，消除尖峰主导导致的误判。

## [0.5.0] - 2026-07-22

- tag 命中改按 IDF 加权，`keywords` 命中权重从 3 提到 5。
- 写端补齐 keywords 覆盖，`rebuild_index` 统计覆盖率并在过低时告警。
- 安全：笔记路径解析收敛到带容器校验的单点。
- 存量用户升级须知与 `migrate_config.py` 收敛脚本，见 [docs/MIGRATION.md](docs/MIGRATION.md)。

## [0.4.0] - 2026-07-02

- 中文查询改用 CJK bigram 分词（无词典滑窗 + 函数词停用表），中文问句与短词的召回明显改善。
- 召回池默认排除 `tags` 含 `archived` 的笔记（`/vault` 手动检索不受影响）。
- 安全：清单模式补隔离声明，注入文本净化控制字符（含 Unicode 行分隔符折叠）。

## [0.3.0] - 2026-07-01

- 移除 auto-mode 整套，插件瘦身。
- 新增归档笔记清理（`prune_archived`）。

## [0.2.0] - 2026-06-27

- 笔记 frontmatter 支持 `keywords` 字段作为检索扩展词，参与读端打分。

## [0.1.1] - 2026-06-24

- 修复 SKILL.md 中指向已退役源目录的脚本路径，改用插件 cache 定位器。

## [0.1.0] - 2026-06-23

- 首个插件版本：summarize-session / vault-loader / vault 三个 skill 与 SessionStart、UserPromptSubmit 两个 hook 打包分发。
