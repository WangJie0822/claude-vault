# AGENTS.md

本文件是 Codex 的项目指引。先读 [共享项目指引](CLAUDE.md)，遵守其中的写入约定、架构与数据契约、硬约束、分发边界和测试命令。修改共同规则时维护共享指引和对应正文，避免两套规则漂移。

## 按需读取

Codex 不依赖规则自动注入。按共享指引的硬约束索引，修改前主动读取 [规则目录](.claude/rules/) 下的对应正文。跨子系统时分别核对。

- 改会话总结或清理前读 [总结规则](.claude/rules/summarize-session.md)。精确匹配当前主会话，禁止按目录更新时间猜测。工作树删除须独立确认。
- 改测试前读 [测试规则](.claude/rules/testing.md)。分开运行各 pytest 根，隔离用户目录及 Git 环境。
- 改分发内容前读 [分发规则](.claude/rules/distribution.md)。仅根级 AGENTS.md 作为项目入口，禁止发布开发历史。

## 宿主约束

保持 Python 3.9 及 macOS、Linux、Windows 兼容。两宿主共享知识库，运行状态按宿主隔离。Hook 异常时放行。召回端只读，写入由 summarize-session 负责。优先从当前加载的 SKILL.md 绝对路径定位同级脚本，禁止跨宿主取缓存。PowerShell 使用脚本绝对路径。
