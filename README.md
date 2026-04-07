# claude-context-rescue

A [Claude Code](https://docs.claude.com/en/docs/claude-code) skill that recovers a hard-locked session whose context window is too full to continue or `/compact`.

## The problem

If a Claude Code session exceeds the model's 1M-token context cap, you hit a catch-22 documented in [anthropics/claude-code#39723](https://github.com/anthropics/claude-code/issues/39723):

- The session can't continue — every request errors out (`prompt is too long: 1.36M tokens > 1M`).
- Auto-compact can't save you — it tries to summarize the context by sending it to the model, but the request itself is over the cap, so compaction also fails.
- You can't escape from inside Claude Code. The session is hard-locked, and you lose whatever you were mid-task on.

## What this does

A Claude Code session is just an append-only JSONL log on disk at `~/.claude/projects/<encoded-project-path>/<session-id>.jsonl`. This skill teaches Claude to edit that file in place to bring the session back under the cap so you can resume it and `/compact` for real.

It applies four pruning rules that preserve reasoning continuity:

1. **Dedupe stale `Read` results** — for each file path read multiple times, keep only the most recent read's content; replace earlier copies with a stub. The latest version of every file is preserved.
2. **Stub old `Edit` payloads** — for Edits older than the last 5, replace `old_string`/`new_string` with a small stub. The fact that the edit happened is preserved; the bulky string fields aren't.
3. **Stub old `Write` payloads** — same logic, keeps the last 2.
4. **Truncate oversized `tool_result` blocks** — anything over 8000 chars (typically large `Bash` logs) becomes head 2000 + tail 2000 with a marker in the middle.

In two real rescues, this cut **40-50% of estimated tokens** without losing any user-facing reasoning continuity. See `SKILL.md` for the full workflow including safety rules and an aggressive fallback for sessions that need more.

## Install

Clone directly into your Claude Code skills directory:

```bash
git clone https://github.com/garden-of-delete/claude-context-rescue.git ~/.claude/skills/context-rescue
```

That's it. The repo IS the skill folder. No build, no dependencies, no install script — the scripts use only the Python stdlib.

To uninstall: `rm -rf ~/.claude/skills/context-rescue`.

## Use

Open a **new** Claude Code window (in any project — the skill is user-level), and tell Claude what's happening:

> "I have another Claude Code session that's hard-locked — can't `/compact`, can't continue. It's the polymarket-analyzer project. Can you rescue it?"

Claude will trigger the skill, locate the locked session's JSONL, back it up, analyze the bloat, dry-run the pruner, ask you to confirm, then write the pruned version. After the rescue, you reopen the locked session and run `/compact` immediately to lock in a clean summary.

## Safety

This skill modifies files inside `~/.claude/projects/`. The skill enforces these rules:

- **The locked Claude Code window must be closed before editing** — CC holds the session file open and editing it under CC will corrupt the JSONL.
- **The rescuer's own session is excluded** from candidates — can't rescue yourself.
- **A timestamped backup is always made** before any write, and the pruner reads from the backup and writes to the original (idempotent — re-running does the same thing).
- **Integrity is verified after writing** — line count and JSON parse must both succeed; on failure, restore from backup immediately.
- **The backup is never deleted** until you confirm `/compact` succeeded in the rescued session.

## How it works (under the hood)

The two scripts in `scripts/` are stdlib-only Python and can be run standalone:

```bash
# Read-only analysis
python3 scripts/analyze_session.py path/to/session.jsonl

# Dry-run prune (no write)
python3 scripts/prune_session.py path/to/session.jsonl

# Real prune (read from backup, write to original — idempotent)
cp session.jsonl session.jsonl.bak
python3 scripts/prune_session.py session.jsonl.bak session.jsonl
```

Tunable via env vars: `KEEP_EDITS`, `KEEP_WRITES`, `TRUNC_THRESHOLD`, `TRUNC_HEAD`, `TRUNC_TAIL`. See `prune_session.py` docstring for defaults.

## Design notes

- **Reactive, not preventive** — built for the moment you're already locked, not for daily-driver context hygiene. No background daemon, no hooks, no changes to your Claude Code config.
- **Single-purpose and auditable** — ~300 lines of stdlib Python you can read in five minutes.
- **Guided by Claude** — the skill teaches Claude the workflow (including the safety rules), so each rescue is interactive: you confirm the suspect session and the prune scope before any write happens.

## License

MIT. See `LICENSE`.
