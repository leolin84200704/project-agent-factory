---
name: ship
description: Ship a verified branch through Cross-Model PR Consensus (`paf ship` / `paf drive-consensus` / `paf merge-consensus`) with SHA-pinned atomic merge, teardown, and post-merge checks.
version: 2.1.0
owner: project-agent-factory
trigger: shipping a verified feature branch via paf ship --consensus
inputs:
  - clean feature branch with green paf verify and .agent-verify.json
outputs:
  - GitHub PR, dual-model SHA-pinned consensus, atomic merge, and post-merge verification
used_by:
  - engineering agents
  - paf ship CLI
reversibility: semi-reversible
limitations: Guarded non-staging targets and human_only_files pause for Leo.
---

# High-Trust Ship & Consensus CLI (`paf`)

Canonical rules, trust-zone boundaries (`human_only_files`, `governance_requires_human`, `staging_branches`, `deploy_host`), and marker anti-spoofing live in `framework/CONSENSUS-MERGE.md`.

## Preconditions
- Clean feature branch (never `main`/`master`) with green `paf verify --mode pre-push`.
- Never forge another `model_family` or post `--role reviewer` from the authoring session.

## Commands
```bash
# 1. Full 5-step pipeline (verify -> PR -> persistent 2-session review -> merge -> teardown -> post-merge/deploy)
paf ship --repo . --consensus --author-family <claude|gemini> \
  --title "[scope] Concise English summary" --body-file /tmp/pr-body.md

# 2. Drive persistent-session consensus on an open PR
paf drive-consensus --repo . --pr <num> --author-family <claude|gemini>

# 3. Inspect or resume merge on an approved PR
paf check-consensus --repo . --pr <num>
paf merge-consensus --repo . --pr <num>                        # autonomous or guarded staging
paf merge-consensus --repo . --pr <num> --approved-governance  # governance_requires_human / human_only_files
paf merge-consensus --repo . --pr <num> --approved-main        # guarded non-staging after Leo's approve
```
