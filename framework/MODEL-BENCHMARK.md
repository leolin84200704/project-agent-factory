# 模型選模與自動路由規範（Gemini & Claude Code）

> 單一真相來源與執行引擎：`framework/scripts/model_router.py`、`bin/paf`（`paf select-model`）、`framework/scripts/paf_watcher.py`。

所有任務分派與檢測審查都必須先經過自評並顯式傳入 `--model` 與 `--effort`，避免子程序繼承高延遲預設模型或對高風險變更誤用輕量模型。

## 一、現役 CLI 模型速查

### Google Gemini（`agy --model`，內建思考深度且接受 `--effort`）

| CLI `--model` | 角色定位 | 自動路由使用 |
| :--- | :--- | :--- |
| `gemini-4-neon-xhigh` | 最高檔位深層除錯與重構 | 僅顯式覆寫 |
| `gemini-4-neon-high` | 高階工程、跨模組與安全把關 | `critical` 主力 |
| `gemini-4-neon-medium` | 中大型功能、治理審查、DB 寫入事實查核 | `complex` 與第 2 輪爭議主力 |
| `gemini-4-neon-low` | 比 Hydrogen 強且維持秒級回應 | 選用覆寫 |
| `gemini-4-hydrogen-high` | 均衡高速執行與審查 | 選用覆寫 |
| `gemini-4-hydrogen-medium` | 日常標準開發、第 1 輪 PR 審查、非 DB `high` 事實查核 | `standard` 主力 |
| `gemini-4-hydrogen-low` | 極速低成本前置分派、純文件、一般 `standard` 事實查核 | `trivial` 與 `router` 主力 |
| `gemini-4-carbon-{medium,high}` | 超長鏈深層推理（高延遲） | 停用自動路由，僅顯式覆寫 |

### Anthropic Claude Code（`claude --model <m> --effort <e>`）

| CLI 參數 | 角色定位 | 自動路由使用 |
| :--- | :--- | :--- |
| `--model fable --effort high` | 最高階跨倉架構與死鎖排解 | 僅 `allow_apex_reviewer: true` 或覆寫 |
| `--model opus --effort xhigh` | 高風險核心實作與把關 | 僅顯式覆寫 |
| `--model opus --effort high` | 跨模組重構、DB／安全／第 3 輪共識收斂 | `critical` 主力 |
| `--model sonnet --effort high` | 治理規則、第 2 輪爭議、DB 寫入事實查核 | `complex` 主力 |
| `--model sonnet --effort medium` | 日常標準開發、第 1 輪 PR 審查、非 DB `high` 事實查核 | `standard` 主力 |
| `--model sonnet --effort low` | 純文件與低風險微調、`standard` 事實查核（JSON schema 穩定） | `trivial` 主力 |
| `--model haiku --effort low` | 秒級 ticket 分派與純文字分類 | `router` 主力 |

## 二、兩條硬性規則

1. **任務進件先選模**：收到新任務或進 Work Loop Step 1 時先執行 `paf select-model`，決定 `planner`、`executor`、`reviewer` 模型與 effort，寫進 STM `### Model Plan`。
2. **每次審查必鎖定參數**：盲審 subagent、`paf ship --consensus`、`paf drive-consensus` 與 `paf watch-prs` 在呼叫模型前皆依實際 diff、變更路徑與輪次評斷風險並顯式傳 `--model` 與 `--effort`。

## 三、四級風險判準與四角色路由表（`model_router.py`）

| 等級 (`tier`) | 觸發條件（由高往低匹配，任一成立即歸入） | Router | Planner | Executor | Reviewer（反家族） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`critical`** | DB migration/`ALTER`/`DROP`、`auth`/`security`/`crypto`/`billing`/`HMAC`、`PERMISSIONS.md`、`--incident`、檔案 `> 20`、行數 `> 1200`、點數 `>= 8`、或共識第 3+ 輪 | `haiku (low)` / `hydrogen-low` | `opus (high)` / `neon-high` | `opus (high)` / `neon-high` | `opus (high)`（開 `allow_apex_reviewer` 為 `fable`） / `neon-high` |
| **`complex`** | 治理與引擎檔（`CORE.md`、`AGENTS.md`、`.agent-verify.json`、`bin/paf`、`paf_watcher.py`、hooks、workflows、skills）、跨倉／並發狀態機、檔案 `9–20`、行數 `401–1200`、點數 `5–7`、或共識第 2 輪 | `haiku (low)` / `hydrogen-low` | `sonnet (high)` / `neon-medium` | `sonnet (high)` / `neon-medium` | `sonnet (high)` / `neon-medium` |
| **`standard`** | 一般業務邏輯、單服務 bug 修復、測試與腳本（未命中高風險路徑，檔案 `<= 8` 且行數 `<= 400`） | `haiku (low)` / `hydrogen-low` | `sonnet (medium)` / `hydrogen-medium` | `sonnet (medium)` / `hydrogen-medium` | `sonnet (medium)` / `hydrogen-medium` |
| **`trivial`** | 純文件（`.md`/`.txt`/`.rst`/`.adoc`）且檔案 `<= 3`、行數 `<= 120`；或點數 `<= 1` 純文案微調 | `haiku (low)` / `hydrogen-low` | 同 Executor | `sonnet (low)` / `hydrogen-low` | `sonnet (low)` / `hydrogen-low` |

- **反家族配對**：`claude` 作者配 `gemini` 審查；`gemini` 作者配 `claude` 審查（配額耗盡啟用空白 session 同家族備援時沿用同級模型）。
- **事實查核（`paf factcheck`）降一階**：`standard` 走 `trivial`（`sonnet low` / `hydrogen-low`）；非 DB `high` 走 `standard`（`sonnet medium` / `hydrogen-medium`）；DB 寫入 `high` 走 `complex`（`sonnet high` / `neon-medium`）。

## 四、CLI 與 `.agent-verify.json` 設定

```bash
# 新任務進件分派
paf select-model --title "[PROJ-101] Fix empty middle name in mapper" --story-points 2 --author-family claude

# 依實際 Git diff 自評
paf select-model --repo . --diff-base main --author-family gemini --role reviewer --json
```

`paf ship --consensus`、`paf drive-consensus` 與 `paf watch-prs` 每輪自動呼叫 `select_pr_models()` 並在 stderr 記 `[paf model-router]`；第 1 輪 `request_changes` 後第 2 輪自動升 `complex`、第 3 輪升 `critical`。顯式傳 `--claude-model` 未傳 `--claude-effort` 時，`haiku` 預設 `low`、其餘預設 `high`。

選填倉庫設定（放 `.agent-verify.json` 或 `consensus.model_routing`）：
```json
"model_routing": {
  "min_tier": "standard",
  "max_tier": "critical",
  "allow_apex_reviewer": false,
  "overrides": {
    "planner_claude": "claude_opus_high",
    "reviewer_claude": "claude_opus_xhigh"
  }
}
```

**雙重防降級保護**：
1. PR 審查與 `--diff-base` 一律從基底分支（`origin/<base>:.agent-verify.json`）讀取設定，不信任待審分支。
2. `max_tier` 絕不調降 `reviewer_tier`；`reviewer_*` 覆寫僅接受同家族且 `scores.review` 不低於該級預設的模型。
