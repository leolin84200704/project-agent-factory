---
name: high-trust-repo
description: Scaffold a new personal repo or audit/slim an existing repo to High-Trust standards using the 6 criteria, FEATURE_MAP.md parity, CI guardrails, and dual-model consensus.
version: 1.2.0
owner: project-agent-factory
trigger: creating a new product repository or slimming an existing repo to High-Trust standards
inputs:
  - target repository structure, runtime traffic, and .agent-verify.json
outputs:
  - High-Trust repo architecture, FEATURE_MAP.md, CI guardrails, and verified PR
used_by:
  - engineering agents
  - meta-agent onboarding
reversibility: semi-reversible
limitations: Guarded company repositories remain audit-only until Leo approves PRs.
---

# High-Trust Repository Router

Canonical spec lives in `$FACTORY/framework/HIGH-TRUST-REPO.md` (probe `~/src/project-agent-factory`, then `~/personal_project/project-agent-factory`). Read before making structural edits.

## Trust-Zone Gate
- **Personal (`zone: "autonomous"`)**: run Workflow A (greenfield) or Workflow B (brownfield slimdown) and ship via `paf ship --consensus`.
- **Company (`zone: "guarded"`)**: read-only audit against Criteria 1-6; log gaps in `long-term-memory/guardrail-gaps.md`; pause for Leo before opening PRs (`--approved-main` on `main`).

## 6 Criteria
1. Single-directory feature co-location, 1:1 naming, no cross-service imports.
2. Truthfully named thin primitives, bounded pools with `'error'` listeners, advisory-locked DDL.
3. Machine-validated `FEATURE_MAP.md` (`commands.lint`) + negative counterexample test.
4. `.agent-verify.json` + matching `.github/workflows/ci.yml` + `dune_lint`.
5. Unit tests (TTL/bounds/retries) + initialized boot smoke (`moduleRef.init()`).
6. Pre-push `paf verify`, `paf ship --consensus`, live round-trip, branch pruning.
