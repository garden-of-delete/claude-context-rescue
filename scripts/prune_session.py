#!/usr/bin/env python3
"""Prune a Claude Code session jsonl in place to recover a context-locked session.

Rules applied:
  1. Dedupe Read tool_results — keep only the most recent read per file path,
     replacing older ones with a stub. (The latest version of every file is
     preserved, so reasoning continuity is maintained.)
  2. Stub Edit tool_use inputs older than the last KEEP_EDITS — old edits are
     already reflected in the latest file state on disk, so the input fields
     can be safely replaced with a stub.
  3. Stub Write tool_use inputs older than the last KEEP_WRITES — same logic.
  4. Truncate any tool_result content longer than TRUNC_THRESHOLD chars to
     head + tail snippets — large Bash logs / outputs that aren't usually
     needed in full.

Tunables (override via env vars):
  KEEP_EDITS       (default 5)     — keep this many most recent Edit inputs
  KEEP_WRITES      (default 2)     — keep this many most recent Write inputs
  TRUNC_THRESHOLD  (default 8000)  — chars; tool_results bigger than this are truncated
  TRUNC_HEAD       (default 2000)  — chars kept at start of truncated result
  TRUNC_TAIL       (default 2000)  — chars kept at end of truncated result

Usage:
  prune_session.py <input.jsonl>                 # dry run: report only
  prune_session.py <input.jsonl> <output.jsonl>  # write pruned file

Recommended pattern (idempotent and safe):
  cp session.jsonl session.jsonl.bak
  prune_session.py session.jsonl.bak session.jsonl   # read from .bak, write to original
"""
from __future__ import annotations
import json, os, sys
from collections import defaultdict

KEEP_EDITS = int(os.environ.get("KEEP_EDITS", 5))
KEEP_WRITES = int(os.environ.get("KEEP_WRITES", 2))
TRUNC_THRESHOLD = int(os.environ.get("TRUNC_THRESHOLD", 8000))
TRUNC_HEAD = int(os.environ.get("TRUNC_HEAD", 2000))
TRUNC_TAIL = int(os.environ.get("TRUNC_TAIL", 2000))


def toks(s) -> int:
    if not isinstance(s, str):
        s = json.dumps(s)
    return len(s) // 4


def iter_blocks(evt):
    """Yield (block_dict, parent_list, index) for each content block in an event."""
    msg = evt.get("message") or {}
    content = msg.get("content")
    if not isinstance(content, list):
        return
    for i, block in enumerate(content):
        if isinstance(block, dict):
            yield block, content, i


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    in_path = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else None
    dry = out_path is None

    with open(in_path) as f:
        events = [json.loads(line) for line in f if line.strip()]

    # Pass 1: index tool_use blocks by id, locate Read/Edit/Write occurrences in order.
    tool_use_meta = {}              # id -> {"name", "path", "ei", "bi"}
    read_by_path = defaultdict(list)  # path -> list of (evt_idx, tool_use_id)
    edit_order = []                 # list of (evt_idx, block_ref)
    write_order = []                # list of (evt_idx, block_ref)

    for ei, evt in enumerate(events):
        for block, parent, bi in iter_blocks(evt):
            if block.get("type") == "tool_use":
                name = block.get("name")
                inp = block.get("input") or {}
                tid = block.get("id")
                path = inp.get("file_path") or inp.get("path")
                tool_use_meta[tid] = {"name": name, "path": path, "ei": ei, "bi": bi}
                if name == "Read" and path:
                    read_by_path[path].append((ei, tid))
                elif name == "Edit":
                    edit_order.append((ei, block))
                elif name == "Write":
                    write_order.append((ei, block))

    # Rule 1: for each path with >1 Reads, all but the LAST become stubbed results.
    stale_read_ids = set()
    for path, reads in read_by_path.items():
        if len(reads) > 1:
            for ei, tid in reads[:-1]:
                stale_read_ids.add(tid)

    # Rules 2/3: edits/writes older than the last N get their input stubbed.
    edits_to_stub = edit_order[:-KEEP_EDITS] if len(edit_order) > KEEP_EDITS else []
    writes_to_stub = write_order[:-KEEP_WRITES] if len(write_order) > KEEP_WRITES else []

    saved = defaultdict(int)
    counts = defaultdict(int)

    # Pass 2: rewrite events
    for ei, evt in enumerate(events):
        for block, parent, bi in iter_blocks(evt):
            t = block.get("type")
            if t == "tool_result":
                tid = block.get("tool_use_id")
                if tid in stale_read_ids:
                    meta = tool_use_meta.get(tid, {})
                    path = meta.get("path", "?")
                    old = block.get("content")
                    old_tok = toks(old)
                    stub = f"[stale read of {path} — pruned, see most recent read]"
                    block["content"] = stub
                    saved["rule1_read_dedup"] += old_tok - toks(stub)
                    counts["rule1_read_dedup"] += 1
                else:
                    # Rule 4: truncate any oversized tool_result.
                    # Note: tool_result content can be a string OR a list of blocks.
                    c = block.get("content")
                    if isinstance(c, str):
                        if len(c) > TRUNC_THRESHOLD:
                            old_tok = toks(c)
                            new = (
                                c[:TRUNC_HEAD]
                                + f"\n\n[... pruned {len(c) - TRUNC_HEAD - TRUNC_TAIL} chars ...]\n\n"
                                + c[-TRUNC_TAIL:]
                            )
                            block["content"] = new
                            saved["rule4_truncate_result"] += old_tok - toks(new)
                            counts["rule4_truncate_result"] += 1
                    elif isinstance(c, list):
                        for sub in c:
                            if isinstance(sub, dict) and sub.get("type") == "text":
                                txt = sub.get("text", "")
                                if isinstance(txt, str) and len(txt) > TRUNC_THRESHOLD:
                                    old_tok = toks(txt)
                                    new = (
                                        txt[:TRUNC_HEAD]
                                        + f"\n\n[... pruned {len(txt) - TRUNC_HEAD - TRUNC_TAIL} chars ...]\n\n"
                                        + txt[-TRUNC_TAIL:]
                                    )
                                    sub["text"] = new
                                    saved["rule4_truncate_result"] += old_tok - toks(new)
                                    counts["rule4_truncate_result"] += 1
            elif t == "tool_use":
                name = block.get("name")
                if name == "Edit" and any(b is block for _, b in edits_to_stub):
                    inp = block.get("input") or {}
                    old_tok = toks(inp)
                    fp = inp.get("file_path", "?")
                    block["input"] = {"file_path": fp, "_pruned": f"old edit, {old_tok} tok"}
                    saved["rule2_edit_stub"] += old_tok - toks(block["input"])
                    counts["rule2_edit_stub"] += 1
                elif name == "Write" and any(b is block for _, b in writes_to_stub):
                    inp = block.get("input") or {}
                    old_tok = toks(inp)
                    fp = inp.get("file_path", "?")
                    block["input"] = {"file_path": fp, "_pruned": f"old write, {old_tok} tok"}
                    saved["rule3_write_stub"] += old_tok - toks(block["input"])
                    counts["rule3_write_stub"] += 1

    out_lines = [json.dumps(e, ensure_ascii=False) for e in events]
    out_bytes = sum(len(l) + 1 for l in out_lines)
    in_bytes = sum(len(l) for l in open(in_path, "rb").readlines())

    print(f"input:  {in_bytes/1e6:.2f} MB")
    print(f"output: {out_bytes/1e6:.2f} MB  ({(1-out_bytes/in_bytes)*100:.1f}% smaller)")
    print()
    print(f"settings: KEEP_EDITS={KEEP_EDITS} KEEP_WRITES={KEEP_WRITES} TRUNC_THRESHOLD={TRUNC_THRESHOLD}")
    print()
    print("savings (estimated tokens, chars/4 — real API tokens ~2x):")
    for k in sorted(saved):
        print(f"  {k:24s} {saved[k]:>9,} tok   ({counts[k]} blocks)")
    print(f"  {'TOTAL':24s} {sum(saved.values()):>9,} tok")
    print()
    print(f"Read paths deduped: {sum(1 for r in read_by_path.values() if len(r)>1)} of {len(read_by_path)}")
    print(f"Edits stubbed: {len(edits_to_stub)} of {len(edit_order)} (kept last {KEEP_EDITS})")
    print(f"Writes stubbed: {len(writes_to_stub)} of {len(write_order)} (kept last {KEEP_WRITES})")

    if dry:
        print("\n(dry run — no file written. Pass an output path to write.)")
        return
    with open(out_path, "w") as f:
        for l in out_lines:
            f.write(l + "\n")
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
