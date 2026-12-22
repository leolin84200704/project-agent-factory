---
instance: humphreys-agent
kind: runtime-rule
source: journal/2026-12-15-dso-answers-hr-followup.md
target: new
cases: 2
untrusted_input: no
---

# Read the newest message in a thread before reporting what is unanswered

**Broken invariant.** "I read the reply" was treated as equivalent to "I read the reply that matters." A school official answered a numbered 8-question request twice: a partial reply covering Q1–Q3, then the complete 8-answer version **eight minutes later**. The agent read only the first, reported five questions as unanswered, and nearly sent a follow-up asking for answers that were already sitting in the mailbox.

**Why existing checks missed it.** Receipt-attaching rules are satisfied by a single message ID — the citation was real, timestamped, and from the right sender. Nothing in the check compares that message against the rest of the thread, so a superseded message passes every verification the agent runs. Recency heuristics also fail here: both messages were from the same sender on the same day, so "latest mail from X" and "the mail I opened" looked identical at the granularity the agent was checking.

**Mechanism that catches it.** Before reporting the completeness of any threaded exchange (email, ticket, PR review, chat), enumerate **all** messages in the thread from that sender since the request was sent, and read the newest one — not the first hit a search returns. When reporting coverage, cite the specific message ID or timestamp the coverage claim is based on, so a stale read is visible rather than invisible. Treat "N of M answered" as a claim that requires the full thread, not a single message, as its receipt.

**Generality.** Applies anywhere an agent summarizes an external correspondent's response: support tickets, code review threads, vendor email, issue comments. The failure is cheap to prevent and expensive to miss — it produces a confidently wrong status report plus an avoidable outbound message that makes the user look like they did not read the reply.
