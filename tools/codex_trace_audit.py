#!/usr/bin/env python3
"""Audit a codex exec --json trace without printing prompts or command output."""
import argparse
import json
import re
from collections import Counter
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("stderr", type=Path)
    args = parser.parse_args()
    events = 0
    started = set()
    completed = set()
    tokens = Counter()
    failures = []
    with args.events.open() as lines:
        for index, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError as err:
                parser.exit(1, f"Invalid JSONL at line {index}: {err}\n")
            events += 1
            item = event.get("item", {})
            if item.get("type") == "command_execution":
                ident = item.get("id", index)
                if event.get("type") == "item.started":
                    started.add(ident)
                if event.get("type") != "item.completed":
                    continue
                completed.add(ident)
                code = item.get("exit_code")
                if code not in (None, 0) or item.get("status") == "failed":
                    failures.append((code, item.get("command", "")))
            if event.get("type") == "turn.completed":
                tokens.update({k: v for k, v in (event.get("usage") or {}).items() if isinstance(v, int)})
    steps = len(started | completed)
    print(f"JSONL 事件 {events} | Shell 命令 {steps} | 未结束 {len(started - completed)} | 失败 {len(failures)}")
    for code, cmd in failures:
        print(f"  exit={code} {cmd}")
    for label, key in [("Input", "input_tokens"), ("Cached", "cached_input_tokens"),
                       ("Output", "output_tokens"), ("Reasoning", "reasoning_output_tokens")]:
        print(f"{label} Tokens: {tokens.get(key, 'N/A')}", end=" | ")
    average = f"{tokens['input_tokens'] / steps:.1f}" if steps and "input_tokens" in tokens else "N/A"
    print(f"每步 Input Tokens: {average}")
    lines = args.stderr.read_text(errors="replace").splitlines()
    timeout = sum(bool(re.search(r"timed?\s*out|timeout|deadline exceeded", s, re.I)) for s in lines)
    websocket = sum(bool(re.search(r"websocket", s, re.I) and re.search(
        r"error|fail|disconnect|closed|timeout|timed out|reset|retry|fallback|falling back", s, re.I)) for s in lines)
    print(f"stderr 异常行 | 超时 {timeout} | WebSocket {websocket}")


if __name__ == "__main__":
    main()
