"""从已配对的 SSH 或本机 PowerShell 批次提取候选。输入只作数据，不执行。"""

import argparse
import json
import re
import shlex
from pathlib import Path, PurePosixPath, PureWindowsPath


def literal_path(value):
    path = PurePosixPath(value)
    if path.root != "/" or str(path) != value or ".." in path.parts or value == "/":
        raise ValueError("nonliteral_remote_path")
    return value


def stage_tokens(line):
    # 即使包裹在引号内也拒绝 shell 元字符，避免把展开后的路径误认作证据。
    if any(char in line for char in "$`\\;|&<>()*?[]{}"):
        raise ValueError("ambiguous_creation_stage")
    return shlex.split(line)


def creation_from_batch(script, output):
    """只从第一段 Git 输出提取归属线索，实际登记与时间由清理助手验证。"""
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    if lines and lines[0] in {"set -e", "set -eu", "set -euo pipefail"}:
        lines.pop(0)
    if not lines:
        raise ValueError("creation_stage_missing")
    folder = None
    tokens = stage_tokens(lines.pop(0))
    if tokens[:1] == ["cd"] and len(tokens) == 2 and lines:
        folder = literal_path(tokens[1])
        tokens = stage_tokens(lines.pop(0))
    if tokens[:2] == ["git", "-C"] and len(tokens) >= 3:
        if folder is not None:
            raise ValueError("ambiguous_creation_directory")
        folder = literal_path(tokens[2])
        tokens = ["git", *tokens[3:]]
    if folder is None or tokens[:4] != ["git", "worktree", "add", "-b"] or len(tokens) not in (6, 7):
        raise ValueError("creation_stage_missing")
    return creation_result(folder, tokens[4:], lines, output, literal_path)


def creation_result(folder, operands, lines, output, path_parser, *, local=False):
    """与本机路径共用 Git 参数和原生成功回执判据。"""
    branch, checkout = operands[:2]
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", branch):
        raise ValueError("invalid_branch")
    if len(operands) == 3 and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./^-]*", operands[2]):
        raise ValueError("nonliteral_starting_point")
    # 按 shell token 检查后续诊断，带引号或跨行的第二条命令同样造成歧义。
    suffix_text = powershell_suffix(lines) if local else "\n".join(lines)
    suffix = shlex.shlex(suffix_text.replace(chr(92) + "\n", ""), posix=not local,
                         punctuation_chars=";&|()")
    suffix.whitespace_split = True
    suffix_tokens = list(suffix)
    if local:
        suffix_tokens = [token.strip(chr(39) + chr(34)) for token in suffix_tokens]
        reject_local_lifecycle(suffix_tokens)
    if any((left, right) == ("worktree", "add") for left, right in zip(suffix_tokens, suffix_tokens[1:])):
        raise ValueError("multiple_creation_stages")
    nested = r"\bworktree[\s\x27\x22]+add\b"
    if any(embedded_git_operation(token, nested) if local else re.search(nested, token)
           for token in suffix_tokens):
        raise ValueError("multiple_creation_stages")
    checkout = path_parser(checkout)

    # 原生 Git 的两行回显必须在批次输出开头相邻。失败诊断或后续命令的回显
    # 不能代替创建回执。调用方仍须核对 SSH 身份、阶段终态及时间窗。
    receipt = output.splitlines()
    if len(receipt) < 2 or receipt[0] != f"Preparing worktree (new branch '{branch}')":
        raise ValueError("creation_receipt_missing")
    index = 1
    if local:
        while index < len(receipt) and re.fullmatch(
                r"Updating files: *[0-9]{1,3}% \([0-9]+/[0-9]+\)(?:, done\.)?", receipt[index]):
            index += 1
    head = (re.fullmatch(r"HEAD is now at ([0-9a-f]{7,64})(?: .*)?", receipt[index])
            if index < len(receipt) else None)
    if head is None:
        raise ValueError("creation_receipt_missing")
    return dict(repo=folder, worktree=checkout, branch=branch, initial_tip=head[1])


def embedded_git_operation(text, operation):
    """只扫描一次 Git 字界和其后的操作，避免长诊断触发反复回溯。"""
    command = re.search(r"\bgit(?:\.exe)?\b", text)
    return command is not None and re.compile(operation).search(text, command.end()) is not None


def reject_local_lifecycle(tokens):
    """明确的二次创建或登记、分支变更不能使用首段创建证据。"""
    for index, (command, option) in enumerate(zip(tokens, tokens[1:])):
        if command == "worktree" and (option.startswith("$") or option in {"remove", "move", "repair", "prune"}):
            raise ValueError("ambiguous_creation_lifecycle")
        if command == "branch":
            # 允许常用的只读查询；其它选项可能在后续参数中修改分支。
            end = index + 1
            while end < len(tokens) and tokens[end] not in {";", "&&", "||", "|", ")"}:
                end += 1
            options = tokens[index + 1:end]
            if not options or options[0] not in {"--list", "-l", "--show-current"} or any(
                    value.startswith(("-", "$")) for value in options[1:]):
                raise ValueError("ambiguous_creation_lifecycle")
        if command == "update-ref":
            raise ValueError("ambiguous_creation_lifecycle")
        if command in {"git", "git.exe"}:
            subcommand = tokens[index + 3:index + 4] if option == "-C" else [option]
            if subcommand and subcommand[0].startswith("$"):
                raise ValueError("ambiguous_creation_lifecycle")


def powershell_suffix(lines):
    """PowerShell here-string 可能承载后续脚本，其引号不是外层语法。"""
    commands = []
    delimiter = ""
    for line in lines:
        if delimiter:
            if line.startswith(delimiter):
                delimiter = ""
            elif embedded_git_operation(line, r"\b(?:worktree|branch|update-ref)\b"):
                # here-string 可交给任意解释器，只拒绝可见的 Git 生命周期操作；
                # 调用方还需保留无法核对副作用的批次。
                raise ValueError("ambiguous_creation_lifecycle")
        elif line.endswith(("@'", '@"')):
            delimiter = line[-1] + "@"
            commands.append(line[:-2])
        else:
            commands.append(line)
    if delimiter:
        raise ValueError("unterminated_powershell_here_string")
    text = "\n".join(commands).replace(chr(96) + "\n", "")
    if chr(96) in text:
        raise ValueError("ambiguous_creation_lifecycle")
    return text


def windows_path(value):
    """只接收盘符绝对路径。清理助手仍需按实际文件系统复核。"""
    path = PureWindowsPath(value)
    if (not re.match(r"^[A-Za-z]:[/\\]", value) or len(path.parts) < 2
            or path.as_posix() != value.replace(chr(92), "/") or ".." in path.parts
            or any(re.search(r"[$;|&<>*?\x60\x22\x27:]|[\x00-\x1f]", part) for part in path.parts[1:])):
        raise ValueError("nonliteral_local_path")
    return path.as_posix()


def _statements(line):
    """只分隔引号外的分号。复杂转义、动态命令由调用方拒绝。"""
    start = 0
    quote = ""
    for i, char in enumerate(line):
        if char in "'\"":
            if not quote:
                quote = char
            elif quote == char:
                quote = ""
        elif char == ";" and not quote:
            if not line[start:i].strip():
                raise ValueError("ambiguous_creation_stage")
            yield line[start:i].strip()
            start = i + 1
    if quote:
        raise ValueError("ambiguous_creation_stage")
    if line[start:].strip():
        yield line[start:].strip()


def _local_path(token, paths):
    if token.startswith("$"):
        return windows_path(paths.get(token[1:].lower(), ""))
    if token[:1] in ("'", '"'):
        if token[-1] != token[0]:
            raise ValueError("nonliteral_local_path")
        token = token[1:-1]
    elif any(char in token for char in "(){},"):
        raise ValueError("nonliteral_local_path")
    return windows_path(token)


def _local_receipt(output):
    """仅在本机原始回执开头消费一次完整宿主截断头。"""
    receipt = output.splitlines()
    if (len(receipt) >= 3
            and re.fullmatch(r"Warning: truncated output \(original token count: [0-9]+\)", receipt[0])
            and re.fullmatch(r"Total output lines: [0-9]+", receipt[1]) and receipt[2] == ""):
        # 宿主截断说明不属于 Git 输出，只接受已完整保留的创建回执前缀。
        receipt = receipt[3:]
    return "\n".join(receipt)


def _consume_status(output):
    """同仓 status -sb 必须从第一行开始，不能在任意输出中搜索成功串。"""
    lines = output.splitlines()
    if not lines or not re.fullmatch(r"## [^\x00-\x1f]+", lines[0]):
        raise ValueError("missing_status_receipt")
    i = 1
    while i < len(lines) and re.fullmatch(r"(?:[ MADRCUT]{2}|\?\?) [^\x00-\x1f]+", lines[i]):
        i += 1
    if i == len(lines) or not lines[i].startswith("Preparing worktree "):
        raise ValueError("unexpected_status_output")
    return "\n".join(lines[i:])


def _read_only_tail(lines):
    """扩展批次只接受可界定的检查命令，拒绝非字面量、管道执行与额外 Git 操作。"""
    for line in lines:
        for part in _statements(line):
            if not re.fullmatch(
                    r"Get-FileHash +[\w./\\-]+|git config --get [\w.-]+|"
                    r"git remote -v(?: *\| *ForEach-Object *\{ *\$_ +-replace +"
                    r"'[^']*', *'[^']*' *\})?|"
                    r"rg -n '[^']+' [\w./\\-]+(?: *\| *Select-Object -(?:Last|First) \d+)?|"
                    r"git(?: -C (?:\$[A-Za-z_]\w*|'[^']+'|[\w:/\\.-]+))? "
                    r"(?:status(?: -sb| --short)?|worktree list(?: --porcelain)?|"
                    r"rev-parse (?:HEAD|--show-toplevel)|branch --show-current)",
                    part):
                raise ValueError("ambiguous_creation_lifecycle")


def creation_from_powershell(script, output):
    """识别唯一创建阶段，支持同一行的固定赋值、同仓状态及两种 -b 顺序。"""
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    # PowerShell 也把智能引号当定界符，不能按普通字符吞掉后续语句。
    if re.search(r"[\u2018-\u201b\u201c-\u201f]", script):
        raise ValueError("ambiguous_powershell_quote")
    output = _local_receipt(output)
    paths = {}
    status_repo = None
    extended = False
    for i, line in enumerate(lines):
        if chr(96) in line:
            raise ValueError("ambiguous_creation_stage")
        statements = list(_statements(line))
        extended = len(statements) > 1
        for j, statement in enumerate(statements):
            if statement.startswith("$"):
                assignment = re.fullmatch(r"\$([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([\x27\x22])([^\x27\x22]+)\2",
                                          statement)
                if not assignment:
                    raise ValueError("nonliteral_powershell_assignment")
                name, value = assignment[1].lower(), assignment[3]
                if name in paths or name in {"home", "host", "pid", "pshome", "pwd", "args", "input",
                                              "null", "true", "false", "error", "executioncontext"}:
                    raise ValueError("ambiguous_powershell_assignment")
                paths[name] = value if name == "erroractionpreference" and value == "Stop" else windows_path(value)
                continue
            tokens = shlex.split(statement, posix=False)
            if tokens[:2] != ["git", "-C"] or len(tokens) < 5:
                raise ValueError("creation_stage_missing")
            repo = _local_path(tokens[2], paths)
            if tokens[3:] == ["status", "-sb"] and status_repo is None:
                status_repo = repo
                continue
            if tokens[3:5] != ["worktree", "add"] or len(tokens) not in (8, 9):
                raise ValueError("creation_stage_missing")
            args = tokens[5:]
            if args[0] == "-b":
                branch, target = args[1:3]
            elif args[1] == "-b":
                target, branch = args[0], args[2]
                extended = True
            else:
                raise ValueError("creation_stage_missing")
            target = _local_path(target, paths)
            if status_repo is not None:
                if status_repo != repo:
                    raise ValueError("status_repository_mismatch")
                output = _consume_status(output)
            suffix = statements[j + 1:] + lines[i + 1:]
            if extended or status_repo is not None:
                _read_only_tail(suffix)
                # 生命周期复核也要看见每条命令的边界。
                suffix = ["; ".join(suffix)]
            return creation_result(repo, [branch, target, *args[3:]], suffix, output, windows_path, local=True)
    raise ValueError("creation_stage_missing")


def read_excerpt(path, *, receipt_only=False, receipt_lines=2):
    with Path(path).open(encoding="utf-8") as stream:
        limit = 64 * 1024
        if receipt_only:
            # 只读有界前缀。Windows 签出可能在 Git HEAD 回执前打印进度。
            excerpt = ""
            for _ in range(receipt_lines):
                line = stream.readline(limit + 1 - len(excerpt))
                if not line:
                    break
                excerpt += line
                if line.startswith("HEAD is now at ") or len(excerpt) > limit:
                    break
        else:
            excerpt = stream.read(limit + 1)
    if len(excerpt) > 64 * 1024 or "\0" in excerpt:
        raise ValueError("invalid_evidence_excerpt")
    return excerpt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script-file", required=True, help="从已核验工具调用提取的脚本文本")
    parser.add_argument("--output-file", required=True, help="同一工具调用的原始合并输出")
    parser.add_argument("--local-powershell", action="store_true", help="验证本机 PowerShell 批次")
    args = parser.parse_args()
    try:
        extract = creation_from_powershell if args.local_powershell else creation_from_batch
        output = read_excerpt(args.output_file, receipt_only=True,
                              receipt_lines=256 if args.local_powershell else 2)
        result = extract(read_excerpt(args.script_file), output)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "kept", "reason": str(exc)}))
        return 1
    print(json.dumps({"status": "candidate", **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    from _exe_search import harden_exe_search

    harden_exe_search()
    raise SystemExit(main())
