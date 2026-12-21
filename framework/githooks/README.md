# Shared Git Hooks

Version-controlled `pre-commit` / `pre-push` wired globally via `core.hooksPath` so hooks survive clones.

```bash
bash framework/githooks/install.sh            # global (recommended)
bash framework/githooks/install.sh <repo-dir> # single repo
bash framework/githooks/tests/githooks.test.sh
```

Local `core.hooksPath` beats global (`git -C <repo> config --local core.hooksPath`). Hooks chain `.git/hooks/<hook>` via `--git-dir` (keeping git-lfs) and self-scope per repo.

| Guard | Hook | Scope |
|---|---|---|
| `guard-paths` hooks | `pre-commit` | Opt-in dirs in `guard-paths` |
| No CJK in code | `pre-commit` | Staged `.ts`/`.js`/`.sql` |
| LTM entry/link guard | `pre-commit` | `long-term-memory/` + `storage/short_term_memory/` |
| `human_only_files` | `pre-commit` | Agent sessions touching `human_only_files` |
| `.agent-verify.json` | `pre-push` | Repos with contract (`PAF_PRE_PUSH_VERIFIED` skips) |
| Build + Prisma | `pre-push` | `BUILD_GATE_REPOS` (`prisma:generate`/`generate:prisma`) |
| Nest DI smoke | `pre-push` | `BUILD_GATE_REPOS` + `@nestjs/core` |
| Related Jest tests | `pre-push` | `TEST_GATE_REPOS` + Jest (`pretest`, `--findRelatedTests`) |

## Nest DI Boot Smoke (`lib/nest-di-smoke.sh`)
Boots `dist/main.js` under `env -i` with `node -r lib/nest-di-smoke-preload.js`:
- **PASS (0)**: no DI error + injector finished (`NestFactory.create` resolved, module init log, listen port, or startup log).
- **FAIL (1)**: `UnknownDependenciesException`, circular/undefined module, or swallowed bootstrap rejection.
- **INCONCLUSIVE (3)**: no injector signal (fails unless `DI_SMOKE_ALLOW_SILENT=1`).

`DI_SMOKE_CONTAIN=1` (default) blocks checkout `.env*` reads. Provision dummy-shaped keys once per machine (`~/.config/nest-di-smoke/<origin>.env`):
```bash
node $FACTORY/framework/githooks/lib/nest-di-smoke-init.js <repo-root> [--force] [--print]
bash $FACTORY/framework/githooks/lib/nest-di-smoke.sh
```
Env: `DI_SMOKE_ENTRY`, `DI_SMOKE_TIMEOUT`, `DI_SMOKE_ENV_FILES`, `DI_SMOKE_LOG`, `DI_SMOKE_ALLOW_SILENT`, `DI_SMOKE_CONTAIN=0`.

## Escape Hatch
Human terminal only: `git commit/push --no-verify` (blocked for agents by `validate-git-push.sh`).
