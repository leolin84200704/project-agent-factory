---
instance: invest
kind: runtime-rule
source: investment-playbook logs/dream-2026-12-23.md peer verdict, 2026-12-23
target: new
cases: 2
untrusted_input: no
---

## Invariant broken

An adversarial reviewer can only approve what it can see. When the review payload is built with a bare `git diff` over the whole working tree, **unrelated uncommitted work silently consumes the reviewer's fixed context window**, and the reviewer correctly rejects for "truncated / unverifiable" instead of ever reaching the merits of the change.

## Why existing checks missed it

The producer-side checks all passed: the compression gate verified byte ratio, 100% hard-entity recall, and bi-temporal integrity against before/after *snapshots* — a scoped, correct input. Only the peer-review payload used an unscoped `git diff`, truncated at a fixed char budget, and nothing asserted that the change under review actually fit inside that budget. A reviewer rejection therefore carried no signal about the change itself; it was a measurement artifact, and the retry loop would reproduce it verbatim.

## Mechanism

1. **Scope the payload to the change set under review**, not the working tree: diff only the paths the process itself wrote (the snapshot delta already names them), excluding pre-existing dirty files.
2. **Assert the payload fits the window before sending.** If it does not, split by file into several review calls or rank by human-judgment value (hand-written prose first; deterministic generator output and mechanical frontmatter flips last) — and state in the prompt which paths were excluded and why, so the reviewer can demand them.
3. **Treat "reviewer saw a truncated payload" as an infrastructure failure, not a content rejection** — it must not consume a content retry.
4. Artifacts the diff cannot show at all (new untracked files) must be named explicitly with the command that renders them, or the reviewer will score their contents as deleted/missing.

## Receipt

`investment-playbook` dream 2026-12-23: peer verdict `reject` with reason "diff is polluted by unrelated non-memory code/test changes ... and truncates before showing any consolidated memory files". The working tree held 176,679 chars of diff against a 40,000-char review window, of which ~75,000 was pre-dream work by the user and ~34,000 was deterministic sector-generator output. Scoping the payload to the four hand-written files brought it to 35,081 chars, untruncated.
