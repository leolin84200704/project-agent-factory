---
instance: humphreys-agent
kind: runtime-rule
source: journal/2026-12-15-mba306-final-exam.md (2026-12-15)
target: new
cases: 2
untrusted_input: no
---

# A cross-check's output is a claim, not a verdict — verify it in the source

**Broken invariant.** Once a second model was consulted, its findings were treated as
settled. A reviewer's output is evidence to be checked, with the same standing as the draft
it reviewed — not an authority that terminates verification.

**Observed failure, in both directions.** On one task a cross-checking model found six
substantive errors in existing work; every one survived independent verification against
the primary source, and five of them were already sitting in submitted artifacts. So the
cross-check was highly valuable. On the *same* task, two of that model's proposed rewrites
had to be rejected: one reintroduced the exact stylistic fault it had just flagged, and
another was factually backwards in the domain (it proposed a dependency analogy running the
wrong way, where a downstream consumer cannot break its upstream producer). A third
suggestion collapsed a multi-step argument into a single unsupported line. Separately, the
cross-check relayed figures from several files it never opened.

**Why existing checks missed it.** The rule said "cross-check before recommending", and it
was followed. But the rule's implied stopping point was *agreement*, so a confident reply
ended verification instead of starting it. Reviewer output also arrives pre-formatted as
conclusions, which reads as authority; and a reviewer good at *detecting* a fault class is
not thereby good at *repairing* it, because detection and generation are different
capabilities.

**Mechanism that catches it.** Treat each cross-check finding as a claim with its own
provenance, and split them: findings the reviewer verified against a primary source get
checked in that source before being accepted; findings it merely asserted or relayed from
files it did not open get labelled as relayed, not endorsed. For any *rewrite* it proposes,
re-run the original fault check against the replacement text before accepting it — the
replacement is new output and has not been reviewed by anyone. Report the reviewer's
accepted and rejected items separately, with the model named, so the human can see that the
cross-check ran and that it was not deferred to blindly.

**Generalises to.** Any LLM-as-reviewer or LLM-as-judge arrangement: code review bots, dual
model consensus gates, automated fact-checkers, self-critique loops. The cost is one
verification pass over N findings; the failure it prevents is importing a reviewer's error
with more confidence than the original draft ever had.
