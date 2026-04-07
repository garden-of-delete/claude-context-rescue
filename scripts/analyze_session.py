#!/usr/bin/env python3
"""Read-only analyzer for a Claude Code session jsonl. Reports size breakdown
by content kind, role, tool, and shows duplicate-Read paths.

Usage: analyze_session.py <session.jsonl>
"""
from __future__ import annotations
import json, sys
from collections import defaultdict


def toks(s: str) -> int:
    """Rough char->token estimate. Real tokenization for code/JSON is denser
    (closer to chars/2), so multiply this by ~2 to estimate real API tokens."""
    return len(s) // 4


def walk_content(content):
    """Yield (kind, text, meta) for each content block."""
    if isinstance(content, str):
        yield ("text", content, {})
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        t = block.get("type", "unknown")
        if t == "text":
            yield ("text", block.get("text", ""), {})
        elif t == "thinking":
            yield ("thinking", block.get("thinking", ""), {})
        elif t == "tool_use":
            name = block.get("name", "?")
            inp = json.dumps(block.get("input", {}))
            path = block.get("input", {}).get("file_path") or block.get("input", {}).get("path")
            yield (f"tool_use:{name}", inp, {"path": path})
        elif t == "tool_result":
            c = block.get("content", "")
            if isinstance(c, list):
                c = json.dumps(c)
            yield ("tool_result", str(c), {})
        else:
            yield (f"other:{t}", json.dumps(block), {})


def main(path: str):
    total_bytes = 0
    total_tokens = 0
    by_kind_tok = defaultdict(int)
    by_kind_count = defaultdict(int)
    by_tool_tok = defaultdict(int)
    read_paths = defaultdict(lambda: {"count": 0, "tokens": 0})
    line_count = 0
    role_tok = defaultdict(int)

    with open(path) as f:
        for line in f:
            line_count += 1
            total_bytes += len(line)
            try:
                evt = json.loads(line)
            except Exception:
                continue
            msg = evt.get("message") or {}
            role = msg.get("role") or evt.get("type", "unknown")
            content = msg.get("content", evt.get("content"))
            line_tok = 0
            for kind, text, meta in walk_content(content):
                tk = toks(text)
                line_tok += tk
                by_kind_tok[kind] += tk
                by_kind_count[kind] += 1
                if kind.startswith("tool_use:"):
                    name = kind.split(":", 1)[1]
                    by_tool_tok[name] += tk
                    if name == "Read" and meta.get("path"):
                        read_paths[meta["path"]]["count"] += 1
                if kind == "tool_result":
                    by_tool_tok["_results"] += tk
            total_tokens += line_tok
            role_tok[role] += line_tok

    print(f"file: {path}")
    print(f"lines: {line_count}   bytes: {total_bytes/1e6:.2f} MB   est tokens: {total_tokens:,}")
    print(f"  (real API tokens likely ~{total_tokens*2:,} — code/JSON tokenizes denser)")
    print()
    print("== by content kind ==")
    for k, v in sorted(by_kind_tok.items(), key=lambda x: -x[1]):
        print(f"  {k:30s} {v:>10,} tok   ({by_kind_count[k]} blocks)")
    print()
    print("== by role ==")
    for k, v in sorted(role_tok.items(), key=lambda x: -x[1]):
        print(f"  {k:20s} {v:>10,} tok")
    print()
    print("== tool_use input tokens by tool ==")
    for k, v in sorted(by_tool_tok.items(), key=lambda x: -x[1]):
        print(f"  {k:20s} {v:>10,} tok")
    print()
    print(f"== top duplicate Read paths (by count, {len(read_paths)} unique) ==")
    top = sorted(read_paths.items(), key=lambda x: -x[1]["count"])[:15]
    for p, info in top:
        print(f"  {info['count']:3d}x  {p}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
