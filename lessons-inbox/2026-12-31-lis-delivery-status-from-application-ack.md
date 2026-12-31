---
instance: lis
kind: runtime-rule
source: storage/short_term_memory/VP-19785.md@2026-12-30
target: new
cases: 2
untrusted_input: no
---

# Delivery status comes from the application-level acknowledgment

- Broken invariant: a delivery is marked sent only when the receiver accepted it. Some partners answer HTTP 200 even when they refuse the message (HL7 `MSA|AE`, a literal `null` body).
- Why checks missed it: the sender and its tests looked at the transport status only.
- Mechanism: parse the protocol acknowledgment (for HL7, only `MSA-1 = AA` is success), store everything else as rejected with the raw reply, log an error on non-accept, and compare against a pre-deploy control window after release.
