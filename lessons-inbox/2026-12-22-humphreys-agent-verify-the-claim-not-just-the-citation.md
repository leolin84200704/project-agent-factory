---
instance: humphreys-agent
kind: runtime-rule
source: journal/2026-12-15-mba306-final-exam.md
target: new
cases: 2
untrusted_input: no
---

# Verify the claim, not just the citation

**Broken invariant.** "Every assertion carries a receipt" was being satisfied by a citation that pointed at a real page which did not support — and sometimes contradicted — the assertion attached to it. An adversarial substance pass over reused source material found six such defects, all confirmed afterward against the primary PDF:

- A page cite off by two, where the correct page stated the *opposite* conclusion, flipping a caution into support.
- A cite naming the wrong subject entirely (one asset bubble cited for a different decade's bubble).
- A source that called a comparison "likely to remain a contentious discussion" cited as if it had settled the comparison.
- A conditional claim quoted without its condition, making it true only in a case the argument had excluded.
- A table misread directionally: the series ran 17.8 / 13.5 / 9.0 / 3.5 across four years, which refutes rather than supports "the decline was over in year two."
- An index range attributed to the wrong start and end years, which silently destroyed the timing argument built on it.

**Why existing checks missed it.** Verification was structural, not semantic: the check asked "is there a citation, and does the page exist?" Both answers were yes in all six cases. Worse, the material had already been through a tone/style review pass, which polished the prose around the wrong claims and so *increased* confidence in them. The errors then propagated, because the work reused earlier drafts verbatim — a defect written once was about to be submitted a second time.

**Mechanism that catches it.** Three separable habits:

1. **Open the cited page and read it against the sentence it supports.** Specifically check direction (does the source agree, disagree, or hedge?), scope conditions ("only when X"), and the subject of the claim — not just that the number exists.
2. **Run the substance cross-check as a distinct pass from the style cross-check**, with a reviewer whose only job is to refute. They find different defect classes; a style pass will happily make a false claim read better. Reject reviewer rewrites that reintroduce the fault they flagged.
3. **Re-verify before reuse.** Inherited drafts, prior answers, and copied boilerplate carry their defects forward and compound them. Treat "this was already reviewed" as unverified when the content crosses into a new deliverable.

**Generality.** Applies to any grounded output: documentation referencing a spec section, a changelog citing a commit, a design doc citing a benchmark, a legal/compliance answer citing a regulation, an incident report citing a log line. A receipt that does not match the goods is worse than no receipt, because it defeats the reader's own spot-check.
