---
name: context-rescue
description: Rescue a hard-locked Claude Code session that can't /compact, can't continue, or hit "conversation too long" / "Invalid request: prompt is too long" / 1M-token-limit errors. Use whenever the user mentions ANY Claude Code session being stuck, locked, hung mid-task, unable to compact, exceeding context, refusing to load, or facing the symptoms in claude-code issue #39723. Also use when the user says things like "my other window is broken", "I lost my place in the other project", "the session won't open", "context window full and I can't recover", "I was mid-task and now it's frozen". This skill prunes a session jsonl file in place — deduping stale Read tool_results, stubbing old Edit/Write payloads, truncating oversized tool_results — to bring it under the context cap so the session can resume and /compact can finally run. The session's reasoning continuity is preserved (latest version of every file is kept; only stale duplicates and old edit payloads are stubbed).
---

# context-rescue

A Claude Code session is just an append-only JSONL log on disk. When a session crosses the model's context cap, auto-compact creates a catch-22: it tries to summarize the context by sending it to the model, but the request itself is over the cap, so it fails. The session is hard-locked — can't continue, can't /compact, can't escape from inside CC.

This skill recovers that session by editing the JSONL on disk to bring it back under the cap. The user then reopens the session and runs `/compact` immediately to lock in a clean summary.

## When this applies

Symptom checklist (any of these):
- "Conversation too long" / "Prompt is too long (1.36M tokens > 1M)" / 400 errors on every message
- Auto-compact silently failing or looping
- Session opens but every action errors out
- User explicitly says the session is locked, stuck, frozen, mid-task
- User references the bug in claude-code GitHub issue #39723 or similar

If unsure, ask. The cost of a misfire is low (we always back up first), but pruning a session the user actively wants intact would be bad.

## Critical safety rules

These are non-negotiable. Read them before doing anything.

1. **The locked CC window MUST be closed before editing the jsonl.** Claude Code holds the session file open and may write to it. Editing it under CC will corrupt it. Confirm with the user that the locked window is closed (clean quit, not `kill -9`).

2. **NEVER touch the current session's own jsonl.** This skill is invoked from a different CC session (the rescuer). That rescuer is itself writing to a jsonl in the same directory. Identify the rescuer's session by looking for the file with the most recent mtime that is *also* growing. Exclude it from candidates. If you can't tell which is which, ask the user.

3. **Always back up before editing**, and use the **read-from-backup, write-to-original** pattern. This makes the operation idempotent — re-running it does the same thing instead of pruning twice.

4. **Verify integrity after writing**: line count must match the original, every line must parse as JSON. If either check fails, immediately restore from backup.

5. **Never delete the backup until the user confirms `/compact` succeeded** in the rescued session. The backup is the only safety net.

## Workflow

### Step 1 — Locate the project's session directory

Claude Code stores sessions at `~/.claude/projects/<encoded-project-path>/`, where `<encoded-project-path>` is the absolute project path with `/` replaced by `-`. Example:

```
project: /Users/alice/IdeaProjects/foo
sessions dir: ~/.claude/projects/-Users-alice-IdeaProjects-foo/
```

Ask the user which project is locked, or infer it from context. List the directory contents:

```
ls -lah ~/.claude/projects/-Users-<user>-<...>-<projname>/
```

Look for `.jsonl` files at the top level (not the `memory/` subdirectory or session-specific subdirs).

### Step 2 — Identify the suspect session

The locked session is almost always:
- The **largest** `.jsonl` (typically 5MB+, often 10-20MB)
- Recently modified (within the last day or so, usually within the last hour)
- NOT the rescuer's own session jsonl (you're inside one — identify it by the fact that it's actively being written to as you work; its mtime updates every few seconds)

If multiple jsonls are large and recent, ask the user to confirm which one. You can also peek at the last few events to identify the conversation topic:

```python
# Read the last 20 lines and show the topics
import json
lines = open(path).readlines()[-20:]
for line in lines:
    evt = json.loads(line)
    msg = evt.get("message") or {}
    role = msg.get("role", "?")
    content = msg.get("content")
    if isinstance(content, str):
        snippet = content[:120]
    elif isinstance(content, list):
        snippet = " ".join(b.get("text","")[:120] for b in content if isinstance(b, dict) and b.get("type")=="text")
    else:
        snippet = ""
    if snippet.strip():
        print(f"{role}: {snippet[:120]}")
```

### Step 3 — Confirm with the user

Two confirmation gates before any write:

1. **"Is this the session?"** — show file path, size, last-modified time, and topic snippet
2. **"Is the locked Claude Code window closed?"** — explicit yes/no

Do not proceed without both.

### Step 4 — Back up

```
cp <session>.jsonl <session>.jsonl.bak
md5 <session>.jsonl <session>.jsonl.bak    # verify identical
wc -l <session>.jsonl <session>.jsonl.bak  # verify same line count
```

### Step 5 — Analyze (read-only)

Run the analyzer to see the size breakdown. This shows where the bloat is and validates that the suspect is indeed bloated.

```
python3 ~/.claude/skills/context-rescue/scripts/analyze_session.py <session>.jsonl
```

The output shows:
- Total bytes and estimated tokens (chars/4 estimate; real API tokens are roughly 2x because code/JSON tokenizes denser)
- Token breakdown by content kind (`tool_result`, `text`, `tool_use:Bash`, `tool_use:Edit`, etc.)
- Token breakdown by role
- Top duplicate Read paths (a strong signal of fixable bloat)

Share the relevant numbers with the user. If estimated tokens are <300k (real ~600k), the lock might not be context-related — investigate further before pruning.

### Step 6 — Dry-run the pruner

```
python3 ~/.claude/skills/context-rescue/scripts/prune_session.py <session>.jsonl
```

This reports per-rule savings without writing. The four rules:

1. **Dedupe Read tool_results** — for each file path read multiple times, keep only the most recent read's content; replace earlier ones with a stub. Reasoning continuity is preserved because the latest version is kept.
2. **Stub Edit inputs** — older than the last 5 Edits, replace `old_string`/`new_string` with `{file_path, _pruned: "old edit, N tok"}`. Old edits are already reflected in the latest file state on disk.
3. **Stub Write inputs** — same logic, keep last 2.
4. **Truncate oversized tool_results** — any tool_result content >8000 chars becomes head 2000 + tail 2000 with a `[... pruned N chars ...]` marker in the middle. Targets large Bash logs.

Show the user the dry-run output and the projected real-token savings (multiply estimated savings by ~2 for real API tokens).

### Step 7 — Write the pruned output

Use the **read-from-backup, write-to-original** pattern. This guarantees the backup is never the file being modified, and the operation is idempotent.

```
python3 ~/.claude/skills/context-rescue/scripts/prune_session.py \
  <session>.jsonl.bak \
  <session>.jsonl
```

### Step 8 — Verify integrity

```
wc -l <session>.jsonl <session>.jsonl.bak    # line counts must match
ls -lh <session>.jsonl <session>.jsonl.bak   # output should be smaller
python3 -c "
import json
ok=bad=0
with open('<session>.jsonl') as f:
    for i,line in enumerate(f,1):
        try: json.loads(line); ok+=1
        except Exception as e:
            bad+=1
            if bad<=3: print(f'line {i}: {e}')
print(f'parsed ok: {ok}   parse errors: {bad}')
"
```

If line count is off or any line fails to parse, **immediately restore**:

```
cp <session>.jsonl.bak <session>.jsonl
```

…and investigate before retrying.

### Step 9 — Hand off recovery to the user

Tell the user:

1. Reopen Claude Code in the affected project (`claude --resume` and pick the session, or your usual workflow).
2. **Run `/compact` immediately** before doing anything else. This locks in a clean summary so you don't have to rely on the pruned jsonl going forward.
3. If `/compact` succeeds, the rescue worked. They can delete the `.bak`.
4. If `/compact` fails or the session won't load, restore and go more aggressive (see below).

Ask them to report back what happens.

## Aggressive fallback

If the default rules (`KEEP_EDITS=5 KEEP_WRITES=2 TRUNC_THRESHOLD=8000`) don't cut enough, restore from backup and re-run with tighter values via env vars:

```
KEEP_EDITS=2 KEEP_WRITES=1 TRUNC_THRESHOLD=4000 \
  python3 ~/.claude/skills/context-rescue/scripts/prune_session.py \
  <session>.jsonl.bak <session>.jsonl
```

If that still isn't enough, options in order of escalation:

1. **`TRUNC_THRESHOLD=2000`** — catches more medium-sized tool_results (but risks losing useful Bash output detail).
2. **Manually drop entire stale event ranges.** Identify the oldest 30% of events that aren't part of any user-visible thread the user cares about, and delete those lines from the jsonl. The parser tolerates gaps. This is destructive — confirm with the user first.
3. **As a last resort**, give up on the original session and start fresh. The user loses conversational continuity but keeps the work that's already on disk.

## Notes on the heuristics

- **Why "real tokens are ~2x estimated":** the analyzer uses a chars/4 token estimate, which is reasonable for English prose. Code, JSON, and structured data tokenize denser — closer to chars/2 or even chars/3. We saw this empirically: the polymarket rescue cases had estimated 538-586k tokens but were locked at the 1M-token cap, implying real tokens ~1.1-1.2M (chars/2 ratio).

- **Why dedupe Reads is the biggest win:** people (and Claude) re-read the same files dozens of times in a long session. Each read is the entire file content, often 5-10k tokens. Keeping only the latest read of each path preserves the "current state" of every file while eliminating massive duplication.

- **Why old Edit/Write inputs are safe to stub:** the value of an Edit's `old_string`/`new_string` after the edit succeeded is mostly historical — the result is in the file on disk now. The conversation history still preserves the *fact* that an edit happened (we keep the tool_use block, just stub its bulky input fields).

- **Why thinking blocks aren't a target:** in modern Claude Code, prior turns' thinking blocks are stripped automatically by the API on subsequent requests. They occupy 0 tokens in the persisted jsonl in our experience.

- **The 1M cap is the request total, not the jsonl size.** A 15MB jsonl might be under the cap (lots of metadata, JSON envelope overhead) and a 5MB jsonl might be over (dense content). Always trust the analyzer's token estimate over file size.

## What to do if the user wants the skill again later

This skill lives at `~/.claude/skills/context-rescue/`. The two scripts are stdlib-only and have no install step. They can be run standalone outside the skill if needed.
