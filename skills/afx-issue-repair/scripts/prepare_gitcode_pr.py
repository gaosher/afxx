#!/usr/bin/env python3
"""Check GitCode credentials or interactively configure optional PR creation."""
import argparse
import getpass
import json
import os
import subprocess
import sys


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def prepare(repo, *, check=False, decision=None):
    if git(repo, "rev-parse", "--git-dir").returncode:
        return {"status": "error", "message": "目标路径不是可访问的 Git 仓库"}
    if decision == "skip":
        return {"status": "skipped", "reason": "user_declined"}
    if os.environ.get("GITCODE_API_TOKEN", "").strip():
        return {"status": "ready", "source": "environment"}
    configured = git(repo, "config", "--local", "--get", "gitcode.token")
    if configured.returncode not in (0, 1):
        return {"status": "error", "message": "无法读取仓库本地 Git 配置"}
    if configured.stdout.strip():
        return {"status": "ready", "source": "git_local"}
    if check or not sys.stdin.isatty():
        return {"status": "needs_input", "reason": "token_missing"}
    try:
        while decision is None:
            print("未配置 GitCode Token，是否自动创建 PR？[y/n]：", file=sys.stderr, end="", flush=True)
            answer = input().strip().lower()
            if answer in ("n", "no"):
                return {"status": "skipped", "reason": "user_declined"}
            if answer in ("y", "yes"):
                decision = "create"
        print("请在 GitCode 个人设置中准备可访问目标仓库并创建 PR 的 Token。\n"
              "Token 将明文保存到该仓库的本地 Git 配置，不随源码提交；输入不会回显。", file=sys.stderr)
        token = getpass.getpass("GitCode Token：").strip()
        if not token:
            return {"status": "needs_input", "reason": "empty_token"}
        result = git(repo, "config", "--local", "gitcode.token", token)
        if result.returncode:
            return {"status": "error", "message": "保存 Token 失败"}
        return {"status": "ready", "source": "git_local"}
    except (EOFError, KeyboardInterrupt):
        return {"status": "needs_input", "reason": "cancelled"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="目标源码仓库或 worktree 路径")
    parser.add_argument("--check", action="store_true", help="只检测，不询问或写入配置")
    parser.add_argument("--decision", choices=("create", "skip"), help="沿用用户已明确选择的操作")
    args = parser.parse_args()
    if args.check and args.decision:
        parser.error("--check 与 --decision 不能同时使用")
    result = prepare(args.repo, check=args.check, decision=args.decision)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] in ("ready", "skipped") else 2


if __name__ == "__main__":
    raise SystemExit(main())
