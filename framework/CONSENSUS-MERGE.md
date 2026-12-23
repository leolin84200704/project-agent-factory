# Consensus Merge & Model Selection Rules

> `profiles/engineering.md` holds the short form. Read before `paf ship --consensus`, `paf drive-consensus`, or any merge.

## Five-Step Pipeline (`paf ship --consensus` / `paf drive-consensus`)
1. **Open PR** after `paf verify --mode pre-push` passes (never push directly to `main`/`master`).
2. **Heterogeneous peer review** (`claude` <-> `gemini`): each side keeps one persistent session (`claude --session-id/--resume`, `agy --conversation`). Every review/fix turn auto-selects `--model` and `--effort` via `model_router.select_pr_models()` (`framework/MODEL-BENCHMARK.md`).
3. **Atomic SHA-pinned merge**: on active-SHA `approve` + green CI, run `gh pr merge --squash --match-head-commit <SHA>` and delete the remote branch.
4. **Teardown**: close both model sessions and remove temporary PR worktrees immediately after merge.
5. **Post-merge & deploy**: run `commands.post_merge_check`; if `commands.deploy` is configured on matching `deploy_host`, deploy then run `commands.post_deploy_check` (auto-revert on failure).

## Trust Zones & Four Safety Boundaries
- **Anti-spoofing & markers**: never forge another `model_family`; authoring session never posts `role: "reviewer"` on its own PR; GitHub's native "Approve" button does not satisfy `<!-- paf-consensus: ... -->`. Any active-SHA `request_changes` or `needs_human_decision: true` blocks regardless of family.
- **Boundary 1 — Governance & `human_only_files`**: PRs touching rules, hooks, workflows, `bin/paf`, or skills auto-merge on dual-model `approve` + green CI (state changes in PR body). Pause at `PAUSED_FOR_GOVERNANCE_APPROVAL` (`--approved-governance`) ONLY when: (a) touching or stripping `.agent-verify.json` `human_only_files` (e.g. `CORE.md`); (b) lacking dual-model consensus; or (c) base branch sets `"governance_requires_human": true`.
- **Boundary 2 — Conflict rebuild**: if base conflict fails `gh pr merge`, rebuild onto `origin/main`, re-verify CI, and get a fresh peer `approve` on the new `headRefOid`.
- **Boundary 3 — Guarded repos (`zone: "guarded"`)**: auto-merge ONLY into `staging_branches` (`staging`, `stage_test`). All other targets (`main`, `master`, `release/*`) pause at `PAUSED_FOR_MAIN_APPROVAL` (`--approved-main`). Consensus never replaces required human colleague review (`reviewDecision` `REVIEW_REQUIRED`/`CHANGES_REQUESTED` blocks `paf`; stricter workspace `CLAUDE.md` rules win).
- **Boundary 4 — Portable checks vs `deploy_host`**: keep `post_merge_check` cross-host portable; bind daemon reloads and VPN deploys to `commands.deploy` / `commands.post_deploy_check` + `deploy_host`.

## Escalation & Model Selection
- Escalate to Leo ONLY on `> max_rounds` deadlock (`PAUSED_FOR_CONSENSUS_TIEBREAK`), `needs_human_decision: true`, Boundary 1 exceptions, or Boundary 3 non-staging targets.
- Start every task with `paf select-model` (`trivial`/`standard`/`complex`/`critical`) to assign `planner`, `executor`, and `reviewer` with explicit `--model` and `--effort`.
- Keep PR diffs under ~1,200 lines to prevent executor context exhaustion; if an executor exits unchanged, apply review fixes directly.
