"""从已配对的单个 SSH 内层进程提取多仓创建线索。永不执行记录或连接设备。"""

import argparse
import json
import re

from ssh_worktree_evidence import creation_result, literal_path, read_excerpt


# 仅识别可逐字还原的 Bash 子集，保留引号语义。未知前后缀不能当作空操作。
_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_ROOT = r"(?:/[A-Za-z0-9_.-]+)+"
_BRANCH = r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,254}"
_LOOP = re.compile(
    rf"(?:cd (?P<cwd>{_ROOT}) \|\| exit 1; *)?"
    rf"set -e; *for n in (?P<names>{_NAME}(?: {_NAME}){{0,63}}); *do "
    rf"p=(?P<repos>{_ROOT})/\$n; *w=(?P<trees>{_ROOT}|\$PWD)/(?P<prefix>[\w.-]*)\$n; *"
    rf'(?:b=main; *if \[ "\$n" = (?P<master>{_NAME}) \]; *then b=master; *fi; *)?'
    rf'git -C "\$p" worktree add -b (?P<branch>{_BRANCH}) "\$w" (?P<base>main|master|"\$b"); *'
    r'git -C "\$w" rev-parse --show-toplevel; *'
    r'(?:cmp "\$p/AGENTS.md" "\$w/AGENTS.md"; *)?'
    r'git -C "\$w" status -sb; *'
    r'(?:(?P<author>git -C "\$w" var GIT_AUTHOR_IDENT \|\| true); *'
    rf'|(?P<merge>git -C "\$w" merge --no-ff {_BRANCH} -m "[^"$\\\x60;\r\n]+" \| *head -8; *'
    r'git -C "\$w" status -sb); *)?done;?', re.ASCII
)


def _parse(script):
    """先确定全部迭代，再读取任何回执。仅允许在分号后换行。"""
    match = _LOOP.fullmatch(re.sub(r";[ \t]*\n[ \t]*", "; ", script.strip(" \n")))
    if not match:
        raise ValueError("unsupported_loop")
    names = match["names"].split()
    if len(set(names)) != len(names):
        raise ValueError("duplicate_repository")
    if bool(match["master"]) != (match["base"] == '"$b"') or (
            match["master"] and match["master"] not in names):
        raise ValueError("ambiguous_base")
    root = match["trees"]
    if match["cwd"]:
        literal_path(match["cwd"])
    if root == "$PWD":
        root = match["cwd"]
        if not root:
            raise ValueError("unknown_remote_cwd")
    items = []
    for name in names:
        base = match["base"]
        if match["master"]:
            base = "master" if name == match["master"] else "main"
        repo = literal_path(match["repos"] + "/" + name)
        tree = literal_path(root + "/" + match["prefix"] + name)
        if max(len(repo), len(tree)) > 4096:
            raise ValueError("oversized_path")
        items.append((repo, tree, match["branch"], base))
    if set(row[0] for row in items) & set(row[1] for row in items):
        raise ValueError("overlapping_checkout")
    return items, match


def _check_tail(tail, grammar, branch, last):
    """创建后的输出也要有归属。未知诊断、额外分支状态与登记变动均不放行。"""
    if tail and not tail[-1]:
        tail = tail[:-1]
    # Windows OpenSSH 关闭连接时可附加这一行，终态仍由调用方核实。
    if last and tail and re.fullmatch(
            r"close - IO is still pending on closed socket\. read:\d+, write:\d+, io:[0-9A-Fa-f]+", tail[-1]):
        tail = tail[:-1]
    if grammar["merge"]:
        status = "## " + branch
        if tail.count(status) != 1:
            raise ValueError("missing_post_merge_status")
        split = tail.index(status)
        if not 1 <= split <= 8 or any(not re.fullmatch(
                r"Auto-merging .+|CONFLICT \(.+\): .+|Automatic merge failed; .+|"
                r"Merge made by the '[\w-]+' strategy\.|Already up to date\.|"
                r" .+ \| +\d+ [+-]+| \d+ files? changed(?:, \d+ (?:insertions?\(\+\)|deletions?\(-\)))+",
                line) for line in tail[:split]):
            raise ValueError("unexpected_merge_output")
        if any(not re.fullmatch(r"[ MADRCU?!]{2} .+", line) for line in tail[split + 1:]):
            raise ValueError("unexpected_status_output")
        return
    if grammar["author"] and tail:
        if re.fullmatch(r".+ <[^<>]+> [0-9]+ [+-][0-9]{4}", tail[0]):
            tail = tail[1:]
        elif (len(tail) >= 13 and tail[:6] == [
                "Author identity unknown", "", "*** Please tell me who you are.", "", "Run", ""]
              and tail[6].startswith("  git config --global user.email ")
              and tail[7].startswith("  git config --global user.name ")
              and tail[8:12] == ["", "to set your account's default identity.",
                                 "Omit --global to set the identity only in this repository.", ""]
              and tail[12].startswith("fatal: unable to auto-detect email address (got ")):
            tail = tail[13:]
        else:
            raise ValueError("unexpected_author_output")
        # 只接受最后一仓之后的挂载点、日志名和镜像标签列表。
        if last and tail and re.fullmatch(r"/[\w./-]+ +/dev/[\w./-]+", tail[0]) and all(
                re.fullmatch(r"[\w.-]+\.log|[\w./-]+:[\w.-]+", line) for line in tail[1:]):
            return
    elif grammar["author"]:
        raise ValueError("missing_author_output")
    if tail:
        raise ValueError("unexpected_checkout_output")


def _receipts(output, items, grammar):
    """整块核对，禁止把前一项的 HEAD 配给后一项或从不同输出拼接。"""
    lines = output.replace("\r\n", "\n").split("\n")
    truncated = re.fullmatch(r"Warning: truncated output \(original token count: \d+\)", lines[0])
    if truncated:
        if len(lines) < 3 or not re.fullmatch(r"Total output lines: \d+", lines[1]) or lines[2]:
            raise ValueError("invalid_truncation_header")
        lines = lines[3:]
    # 截断只接受合并后状态列表中一行内部的宿主标记，仍由技能核实上下文。
    cuts = [line for line in lines if "tokens truncated" in line]
    if truncated and not cuts:
        raise ValueError("unlocated_truncation")
    if cuts and (not truncated or not grammar["merge"] or len(cuts) != 1
                 or not re.fullmatch(r"[ MADRCU?!]{2} .+…[0-9]+ tokens truncated….+", cuts[0])):
        raise ValueError("ambiguous_truncation")
    starts = [i for i, line in enumerate(lines) if line.startswith("Preparing worktree")]
    if len(starts) != len(items) or starts[0] != 0 or sum(
            line.startswith("HEAD is now at ") for line in lines) != len(items):
        raise ValueError("receipt_count_or_order")
    starts.append(len(lines))
    results = []
    for i, (repo, tree, branch, base) in enumerate(items):
        block = lines[starts[i]:starts[i + 1]]
        if len(block) < 4 or block[2:4] != [tree, "## " + branch] or "tokens truncated" in block[1]:
            raise ValueError("receipt_path_or_status_mismatch")
        item = creation_result(repo, [branch, tree, base], [], "\n".join(block[:2]), literal_path)
        _check_tail(block[4:], grammar, branch, i == len(items) - 1)
        results.append(dict(item, expected_base=base))
    return results


def extract(record):
    """输入由技能从同一主会话配对，只返回证据，不产生删除指令。"""
    call, result = record["call"], record["result"]
    if set(record) != {"call", "result"} or result["terminal"] is not True:
        raise ValueError("missing_terminal_receipt")
    keys = {"session", "call", "inner", "host", "port"}
    if set(call) != keys | {"start_ns", "script"} or set(result) != keys | {"end_ns", "output", "terminal"}:
        raise ValueError("invalid_record_fields")
    for key in keys:
        if type(call[key]) is not type(result[key]) or call[key] != result[key]:
            raise ValueError("unpaired_" + key)
    for key in ("session", "call", "inner"):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}", call[key]):
            raise ValueError("invalid_identity")
    if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*", call["host"])
            or type(call["port"]) is not int or not 1 <= call["port"] <= 65535):
        raise ValueError("invalid_endpoint")
    after, before = call["start_ns"], result["end_ns"]
    if any(type(t) is not int or t <= 0 or t % 10**9 == 0 for t in (after, before)) or after >= before:
        raise ValueError("invalid_time_window")
    for field in (call["script"], result["output"]):
        if not isinstance(field, str) or len(field) > 65536 or re.search(
                r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]", field.replace("\r\n", "\n")):
            raise ValueError("invalid_record_text")
    items, grammar = _parse(call["script"].replace("\r\n", "\n"))
    rows = _receipts(result["output"], items, grammar)
    return [dict(row, ssh_host=call["host"], ssh_port=call["port"],
                 created_after=after, created_before=before,
                 source=[call["session"], call["call"], call["inner"], i])
            for i, row in enumerate(rows)]


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate_field")
    return dict(pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", required=True, help="同一内层进程的配对 JSON 文件")
    args = parser.parse_args()
    try:
        record = json.loads(read_excerpt(args.record), object_pairs_hook=_unique)
        items = extract(record)
    except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
        # 不将脚本文本、异常上下文或原始回执带入诊断。
        reason = str(exc) if type(exc) is ValueError and re.fullmatch("[a-z_]+", str(exc)) else "invalid_record"
        print(json.dumps({"status": "kept", "reason": reason}))
        return 1
    print(json.dumps({"status": "candidates", "items": items}))
    return 0


if __name__ == "__main__":
    from _exe_search import harden_exe_search

    harden_exe_search()
    raise SystemExit(main())
