# Lessons Inbox (`project-agent-factory`)

Position-free staging directory for cross-instance runtime rule proposals submitted via `paf propose-lesson --kind runtime-rule`.

## Rules

1. Every proposal arrives on its own `lesson/{instance}/{slug}` pull request created in an ephemeral git worktree by `paf propose-lesson`.
2. Agents never push directly to `main` and never edit `CORE.md` (which is strictly Leo-only).
3. Each file carries required YAML frontmatter (`instance`, `kind`, `source` containing a `YYYY-MM-DD` dated artifact, `target`, `cases`, `untrusted_input`) so downstream consolidation and dual-model review can verify provenance.
4. On `main`, this directory normally contains only this `README.md`. Offline proposals wait in `~/.local/state/paf/outbox/` and are replayed with `paf propose-lesson --flush-outbox` rather than committed to `main`.
