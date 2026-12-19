---
name: hit
description: Use the hit command-line tool to read an Instagram account through the official API, check Reel requirements, prepare video, and queue or publish only what the owner approved. Use when the user asks about Instagram analytics, Reel preparation, or social publishing with hit.
---

# hit

hit is a command-line tool. Every command prints one JSON object. Add `--human` for a readable view.

## Setup

```sh
git clone https://github.com/viftode4/hit
cd hit
uv tool install .
hit doctor --human     # local tools and the exact setup commands still missing
```

## Use

- `hit schema` lists every command, its options and its output fields. Read it before guessing a command.
- `hit sync --account ACCOUNT --check` reads the account and records nothing.
- `hit sync --account ACCOUNT` reads and records the account and its posts through Instagram's official API. This needs the owner's token.

Success is `{"protocol_version": 1, "ok": true, "command": ..., "data": ...}`. Failure has `"ok": false` and an `error` with `code` and `message`.

## Publishing

Nothing is published without the owner's approval. `hit queue add` stages an item. `hit queue approve --id ID --said "..."` records the owner's own words for that exact file and caption; the owner must supply them. `hit publish --account ACCOUNT --id ID --dry-run` shows what would be sent, and `hit publish` without `--dry-run` sends it. Never write the `--said` words yourself.
