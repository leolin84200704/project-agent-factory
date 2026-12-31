---
instance: lis
kind: runtime-rule
source: logs/dream-2026-12-31.md
target: new
cases: 2
untrusted_input: no
---

# A guard must block when its own checker crashes

- Broken invariant: a protection hook allows an action only after its check ran and said the action is safe. `if python3 - <<PY ... exit 0 means protected` treats an interpreter crash (exit 1) the same as "not protected", so the action is allowed.
- Why checks missed it: the tests passed where `python3` is 3.10 or newer. Under a scheduler PATH that resolves to macOS system Python 3.9, `Path | None` in an annotation raises TypeError before any check runs. The pre-push test did fail there, and the failure was not traced to its cause for two nights.
- Mechanism: give the checker three distinct exit codes (protected, not protected, anything else) and block on anything else. Run the hook test under the oldest interpreter and the exact PATH the scheduler uses.
