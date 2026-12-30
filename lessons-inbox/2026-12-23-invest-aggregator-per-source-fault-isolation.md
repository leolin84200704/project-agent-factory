---
instance: invest
kind: runtime-rule
source: journal/2026-12-22-midday-export-bill-amd-exit-and-net-pullback.md
target: new
cases: 2
untrusted_input: no
---

# Multi-source aggregators must isolate per-source faults and fail loudly

## Broken invariant

A consolidated total must never silently omit a healthy source because a sibling
source failed authentication. "Partial data" and "complete data" must not be
representable by the same output.

## Why existing checks missed it

A portfolio sync iterated over several per-account credential files inside one
provider branch, with no per-source `try/except`. A single expired token
(`Error 1012: Token has expired`) on one sub-account aborted the entire provider
block, discarding the *other* account's perfectly good response.

The failure was invisible for three compounding reasons:

1. The `report` path fell back to the previous on-disk snapshot, so the CLI
   still printed a plausible total.
2. `synced_at` was refreshed even when every source had failed, so the output
   advertised fresh data.
3. `synced_at` values were compared as strings rather than dates, so staleness
   checks silently did the wrong thing.

Presented to the user, this reads as "sync works, the numbers are just a little
stale" — the single most expensive way for a data bug to fail.

A second defect lived in the same loop: it mutated process-global `os.environ`
per iteration, so a multi-file loop could re-fetch the *same* account twice and
double-count its holdings into the consolidated total.

## Mechanism that catches it

1. **Per-source `try/except`, keyed by source label.** One source's failure
   never aborts its siblings.
2. **Failed sources must be named in the output** as an explicit warning block,
   annotated "holdings excluded from consolidated totals". A degraded total is
   labelled as degraded at the point the number is printed, not in a log file.
3. **Track `synced_at` per source**, compare as dates, and never refresh it when
   all sources failed. Carry per-source timestamps through any combine step
   instead of collapsing them, and cross-check them for staleness.
4. **Never mutate process-global state inside a per-source loop.** Pass config
   explicitly; global mutation turns a loop into a source of aliasing bugs.
5. **A structurally valid but empty response (zero records) must warn**, not
   count as a successful parse.
6. **Parsing exception handlers must cover the type and index errors** the
   parser can actually raise, not just the transport errors; mask credentials
   and account identifiers before printing any of them.

## Receipts

Fixed under three rounds of heterogeneous adversarial review (author
`Gemini 4 Neon XHigh` x independent `Claude Opus` blind review) to
`VERDICT: APPROVE` with 0 blocker / 0 high; 22/22 unit tests for the affected
module, lint clean. Round 1 and Round 2 each caught defects that the single
authoring model had missed, including the double-count and the false-fresh
`synced_at`.
