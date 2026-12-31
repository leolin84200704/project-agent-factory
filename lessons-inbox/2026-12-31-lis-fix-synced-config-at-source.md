---
instance: lis
kind: runtime-rule
source: logs/dream-2026-12-30.md
target: new
cases: 2
untrusted_input: no
---

# Fix a synced configuration at its source, then replay the sync

- Broken invariant: a configuration fix must survive the next deploy. When a pipeline copies configuration from a source object to the running one, a fix or key deletion made only on the running copy is reverted by the next build.
- Why checks missed it: verification read the running process right after the change, which was correct at that moment. The same setting was fixed three times and reverted each time.
- Mechanism: find which object the pipeline reads (field ownership metadata shows the last writer), change the source and the running copy together, then run the pipeline's own sync command as a server-side dry run and confirm it produces no difference.
