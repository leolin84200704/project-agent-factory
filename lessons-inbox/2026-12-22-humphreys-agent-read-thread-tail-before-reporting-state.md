---
instance: humphreys-agent
kind: runtime-rule
source: journal/2026-12-15-dso-answers-hr-followup.md (2026-12-15)
target: new
cases: 2
untrusted_input: no
---

# Read the thread tail before reporting correspondence state

**Broken invariant.** "I searched the mailbox/ticket and found the reply" was treated as
equivalent to "I know the current state of the thread". It is not. A correspondent can post
a partial answer and then supersede it minutes later with a complete one.

**Observed failure.** A counterparty answered a numbered list of eight questions in two
messages eight minutes apart: a partial reply covering Q1–Q3, then the full Q1–Q8 reply.
The agent read the first message only and reported that five questions were still
unanswered. The user, reading the earlier message himself, then asked why the agent had
claimed all eight were answered — the two of them were quoting different messages without
either realising it. An independent cross-check, not the mailbox search, is what surfaced
the second message.

**Why existing checks missed it.** Search-based retrieval returns *a* match ranked by
relevance, not the *latest* message in a conversation, and a partial reply matches the
query terms just as strongly as the complete one. Nothing in the retrieval step modelled
"thread" as an ordered object, so recency was never consulted. The standing
"verify against ground truth" rule was satisfied in the letter — a real message was read —
which is exactly why it gave false confidence.

**Mechanism that catches it.** Before reporting the state of any thread (email, ticket,
PR review, chat), enumerate *every* message in that thread and read the newest one, rather
than acting on the first search hit. Then quote the timestamp or message id of the message
being described, so a human comparing against their own view can immediately see whether
they are looking at the same message. The timestamp is the cheap part and it is what makes
the disagreement detectable in one line instead of a round trip.

**Generalises to.** Any multi-message source where a later message can supersede an earlier
one: ticket comment threads, PR review rounds, chat channels, changelog entries, status
pages. Cost is one extra list call; the failure it prevents is confidently reporting a
stale state as current.
