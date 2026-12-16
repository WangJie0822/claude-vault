"""在 POSIX 临时仓用真实 Git 串联输出验证提取、预览与确认。"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@unittest.skipUnless(os.name == "posix", "远端 Bash 语法使用 POSIX 绝对路径")
class TestRemoteBatch(unittest.TestCase):
    def test_git_chain_to_confirmed_cleanup(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory).resolve()
            repo, tree = root / "repo", root / "work"
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(HOME=str(root), XDG_CONFIG_HOME=str(root), LC_ALL="C", GIT_CONFIG_NOSYSTEM="1")

            def run(*argv):
                return subprocess.run(argv, cwd=root, env=env, timeout=30, check=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout

            run("git", "init", "-b", "main", repo)
            run("git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-m", "initial")
            tip = run("git", "-C", repo, "rev-parse", "HEAD").decode().strip()
            # 只执行本测试新建的临时路径及本仓 Git 产生的对象 ID。
            script = (f"ls {repo}; git -C {repo} worktree add -b topic {tree} {tip} "
                      f"&& git -C {tree} status -sb")
            start = time.time_ns()
            output = run("sh", "-c", script)
            end = time.time_ns()
            (root / "script").write_text(script, encoding="utf-8")
            (root / "output").write_bytes(output)
            item = json.loads(run(sys.executable, SCRIPTS / "ssh_worktree_evidence.py",
                                  "--script-file", "script", "--output-file", "output"))
            self.assertEqual(item, dict(status="candidate", repo=str(repo), worktree=str(tree),
                                        branch="topic", initial_tip=tip))

            def cleanup(initial, *args):
                return json.loads(run(sys.executable, SCRIPTS / "cleanup_session_worktree.py",
                                      "--repo", item["repo"], "--worktree", item["worktree"],
                                      "--branch", item["branch"], "--initial-tip", initial,
                                      "--created-after", str(start), "--created-before", str(end),
                                      "--expected-base", "main", "--include-ignored", *args))

            wrong = tip[:-1] + ("0" if tip[-1] != "0" else "1")
            self.assertEqual(cleanup(wrong)["reason"], "creation_evidence_mismatch")
            preview = cleanup(item["initial_tip"])
            self.assertEqual(preview["status"], "eligible", preview)
            self.assertEqual(cleanup(tip, "--apply", "0" * 64)["reason"], "preview_changed")
            self.assertTrue(tree.is_dir())
            result = cleanup(tip, "--apply", preview["fingerprint"])
            self.assertEqual(result["status"], "removed", result)
            self.assertFalse(tree.exists())
            self.assertEqual(run("git", "-C", repo, "branch", "--list", "topic"), b"")


if __name__ == "__main__":
    unittest.main()
