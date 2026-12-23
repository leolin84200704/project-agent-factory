# 模型選模與自動路由規範（Gemini & Claude Code）

> 單一真相來源：`framework/scripts/model_router.py`、`bin/paf`（`paf select-model`）、`framework/scripts/paf_watcher.py`。

所有任務分派與審查皆須先自評並顯式傳 `--model` 與 `--effort`，避免繼承高延遲預設模型或對高風險變更誤用輕量模型。

## 一、現役 CLI 模型速查

### Google Gemini（`agy --model`，內建思考深度且支援 `--effort`）

| CLI `--model` | 定位 | 自動路由 |
| :--- | :--- | :--- |
| `gemini-4-neon-xhigh` | 深層除錯與重構 | 顯式覆寫 |
| `gemini-4-neon-high` | 高階工程、跨模組與安全 | `critical` 主力 |
| `gemini-4-neon-medium` | 治理審查、第 2 輪爭議、DB 事實查核 | `complex` 主力 |
| `gemini-4-neon-low` / `hydrogen-high` | 均衡高速覆寫 | 顯式覆寫 |
| `gemini-4-hydrogen-medium` | 標準開發、第 1 輪審查、非 DB `high` 查核 | `standard` 主力 |
| `gemini-4-hydrogen-low` | 極速分派、純文件、`standard` 查核 | `trivial` 與 `router` |
| `gemini-4-carbon-{medium,high}` | 超長鏈深層推理（高延遲） | 停用自動路由 |

### Anthropic Claude Code（`claude --model <m> --effort <e>`）

- **本機實測（已驗證，`Claude Code 2.1.224`）**：CLI 接受 `claude-opus-5-6`（1M ctx / 64K output）、`claude-sonnet-5-6`（1M ctx / 64K output）、`claude-haiku-5-5`（200K ctx / 32K output）；裸 `--model opus` 會落回舊版 `claude-opus-5`，故路由一律傳顯式版號。
- **Anthropic 2026-12-21 公開資料（未於本機重測）**：定價 per 1M 為 Opus 5.6 `$4/$20`、Sonnet 5.6 `$2/$10`、Haiku 5.5 `$0.10/$0.50`（`<=100k` prompt）、Fable 5.2 `$8/$40`；TB 4.1 為 Opus 5.6 `70.3%` / Sonnet 5.6 `69.4%` / Opus 5.5 `65.8%` / Sonnet 5.5 `63.9%`；SWE-bench Verified 為 Fable 5.2 `80.8%` / Opus 5.6 `79.9%` / Sonnet 5.6 `78.8%`。
- **路由推論（依公開資料與 adaptive thinking 特性，非本機 SWE-bench 實測）**：高 effort 會倍增內部 thinking token，故 `complex` 預設採 Opus 5.6 `medium` 取代 Sonnet 5.6 `high`，`standard` 以 Opus 5.6 `low` 規劃與審查搭配 Sonnet 5.6 `medium` 實作。

| CLI 參數 | 定位 | 自動路由 |
| :--- | :--- | :--- |
| `--model fable --effort high` | Fable 5.2 最高階架構（需 CLI `>= 2.1.290`） | `allow_apex_reviewer` |
| `--model claude-opus-5-6 --effort xhigh` | 高風險核心實作與把關 | 顯式覆寫 |
| `--model claude-opus-5-6 --effort high` | DB／安全／跨模組／第 3 輪共識 | `critical` 主力 |
| `--model claude-opus-5-6 --effort medium` | 治理規則、第 2 輪爭議、DB 查核 | `complex` 主力 |
| `--model claude-opus-5-6 --effort low` | 標準規劃、第 1 輪審查、非 DB `high` 查核 | `standard` Planner/Reviewer |
| `--model claude-sonnet-5-6 --effort high` | 選用高速深思 | 顯式覆寫 |
| `--model claude-sonnet-5-6 --effort medium` | 標準實作（半價於 Opus） | `standard` Executor |
| `--model claude-sonnet-5-6 --effort low` | 純文件與微調、`standard` 查核 | `trivial` Executor/Reviewer |
| `--model claude-haiku-5-5 --effort low` | 秒級分派與純文字分類 | `router` 主力 |

## 二、兩條硬性規則

1. **任務進件先選模**：新任務或 Work Loop Step 1 先跑 `paf select-model`，將選模結果寫入 STM `### Model Plan`。
2. **審查必鎖定參數**：盲審、`paf ship --consensus`、`paf drive-consensus` 與 `paf watch-prs` 皆依 diff、路徑與輪次顯式傳 `--model` 與 `--effort`。

## 三、四級風險與路由表（`model_router.py`）

| 等級 | 觸發條件（由高往低匹配） | Router | Planner | Executor | Reviewer（反家族） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`critical`** | DB migration/`ALTER`/`DROP`、`auth`/`security`/`crypto`/`billing`/`HMAC`、`PERMISSIONS.md`、`--incident`、`>20` 檔、`>1200` 行、`>=8` 點、第 3+ 輪 | `haiku-5-5 (low)` / `hydrogen-low` | `opus-5-6 (high)` / `neon-high` | `opus-5-6 (high)` / `neon-high` | `opus-5-6 (high)`（apex `fable`） / `neon-high` |
| **`complex`** | 治理引擎檔（`CORE.md`、`AGENTS.md`、`.agent-verify.json`、`bin/paf`、`paf_watcher.py`、hooks/workflows/skills）、狀態機、9–20 檔、401–1200 行、5–7 點、第 2 輪 | `haiku-5-5 (low)` / `hydrogen-low` | `opus-5-6 (medium)` / `neon-medium` | `opus-5-6 (medium)` / `neon-medium` | `opus-5-6 (medium)` / `neon-medium` |
| **`standard`** | 一般業務邏輯、單服務修復、測試與腳本（`<=8` 檔且 `<=400` 行） | `haiku-5-5 (low)` / `hydrogen-low` | `opus-5-6 (low)` / `hydrogen-medium` | `sonnet-5-6 (medium)` / `hydrogen-medium` | `opus-5-6 (low)` / `hydrogen-medium` |
| **`trivial`** | 純文件（`.md`/`.txt`/`.rst`/`.adoc`）`<=3` 檔且 `<=120` 行；或 `<=1` 點純文案 | `haiku-5-5 (low)` / `hydrogen-low` | 同 Executor | `sonnet-5-6 (low)` / `hydrogen-low` | `sonnet-5-6 (low)` / `hydrogen-low` |

- **反家族配對**：`claude` 配 `gemini`、`gemini` 配 `claude`（配額耗盡啟用同家族備援沿用同級模型）。
- **事實查核（`paf factcheck`）降一階**：`standard` 走 `trivial`（`sonnet-5-6 low` / `hydrogen-low`）；非 DB `high` 走 `standard`（`opus-5-6 low` / `hydrogen-medium`）；DB 寫入 `high` 走 `complex`（`opus-5-6 medium` / `neon-medium`）。

## 四、CLI 與 `.agent-verify.json` 設定

```bash
paf select-model --title "[PROJ-101] Fix mapper" --story-points 2 --author-family claude
paf select-model --repo . --diff-base main --author-family gemini --role reviewer --json
```

共識工具每輪自動呼叫 `select_pr_models()`（stderr 記 `[paf model-router]`），第 2 輪升 `complex`、第 3 輪升 `critical`。顯式傳 `--claude-model` 未傳 `--claude-effort` 時，`haiku` 預設 `low`、其餘預設 `high`。

選填設定（`.agent-verify.json` 或 `consensus.model_routing`）：
```json
"model_routing": {
  "min_tier": "standard", "max_tier": "critical", "allow_apex_reviewer": false,
  "overrides": { "planner_claude": "claude_opus_high", "reviewer_claude": "claude_opus_xhigh" }
}
```

**雙重防降級保護**：(1) PR 審查與 `--diff-base` 一律從基底分支 `origin/<base>:.agent-verify.json` 讀設定；(2) `max_tier` 絕不調降 `reviewer_tier`，`reviewer_*` 覆寫僅接受同家族且 `scores.review` 不低於該級預設的模型。
