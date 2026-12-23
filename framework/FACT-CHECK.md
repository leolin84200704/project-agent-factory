---
title: Fact-check gate (framework)
audience: Any LLM acting as one of Leo's agents, before it answers, sends text, or writes data
purpose: Define verified facts, the eleven failure classes, and the receipts enforced by `paf factcheck` and `require-factcheck-receipt.sh`.
---

# 事實查核閘門

> 回答問題、送出對外文字或改寫資料庫前，必須執行可抓到真實資料的工具查核並留存收據。

## 適用時機
1. 任何 DB 寫入（INSERT、UPDATE、DELETE、DDL，含 staging 與 prod）。
2. 任何對外文字（Slack 含草稿、Email、Teams、Jira comment／欄位、PR 描述、Confluence、外部清單）。
3. 給 Leo 的結論或判斷（終端回覆由 agent 自律守住）。

## 收據定義與標示
每個事實須具三欄：**事實（statement）**、**權威來源（source）**、**查法（command）**，並附收據（實際執行指令、時間、撈回資料）。
**不算收據**：記憶、STM/LTM/journal/handoff、推理、他人轉述、未執行指令、空結果、失敗指令、以 `2>/dev/null` 吞錯的指令。

輸出中每個事實必標為三態之一：
- **已驗證**：具查詢收據。
- **推論**：標明自哪些已驗證事實推出（禁作 DB 寫入依據，亦禁於對外文字寫成既定事實）。
- **未查**：直說未查（STM/handoff 的 Verified facts 僅放已驗證項目）。

## 十一類錯誤與對應補強檢查

| 類別 | 錯誤形狀 | 除了收據之外必做的事 |
|---|---|---|
| A 非權威來源 | 拿標籤、衍生欄、副本、文件或他系統表當正式紀錄 | 改查該資料的正式 system of record |
| B 推論當事實 | 把推斷寫成查到的事實 | 改標「推論」並列出上游已驗證事實 |
| C 未校準零結果 | 查不到就宣稱不存在或無錯誤 | 用同工具、同範圍先查一筆已知存在對照組（`control_command`） |
| D 身分／歸屬／在用 | 僅憑名稱或設定開啟推斷 ID／帳號歸屬或在用 | 查主檔並以獨立行為（訂單、流量、log、帳號狀態）交叉驗證 |
| E 過時 | 引用舊筆記、handoff 或落後本地狀態 | 當場重查最新現況 |
| F 範圍不全或抽樣 | 看部分樣本或單一 pod 就宣稱全部 | 對完整集合核對並用較寬條件反查漏網（`full_set_command`） |
| G 環境搞混 | staging/prod、v1/v2、schema、時區錯置 | 收據標明目標主機、schema、namespace 與時區 |
| H 假驗證 | 條件恆真、mock 掉核心路徑或未實際執行 | 確認「若改動未生效，該驗證是否必然失敗」 |
| I 轉述走樣 | 改寫他人原話或直接轉述 subagent 結論 | 回讀原始訊息並引用原文；subagent 輸出先視為假說 |
| J 寫出未讀回 | 假設送出或寫入結果符合預期 | 送出／寫入後重新讀回驗證 |
| K 漏查未寫下的不變量 | 只驗作者想到的說法，漏掉下游必成立條件 | 依 `FIRST-PRINCIPLES.md` 由不變條件產生 claims，對齊對照組並逐欄比對 |

- **對話串必讀至最新一封並附識別碼**：回報郵件、ticket、PR 或對話串現況前，必先列舉整串訊息並讀到最新一封（勿只取首筆搜尋命中），且引述該最新訊息的時間戳或 ID 供對照。
- **跨模型審查發現與改寫須回源重驗**：跨模型審查或交叉查核的發現與改寫建議皆視為待驗宣稱：引述的原始來源須親自回讀核實、未開啟檔案的轉述須標明為轉述，且採納改寫文字前須重跑原檢查確認未引入新錯。

## 雙模型驗證與三級分級
作者模型不可自審來源與證明力；由異質模型審查，且所有唯讀指令均由外層腳本執行（驗證模型自身不執行指令）：
- **做法 1（審查）**：檢查 (1) `source_is_ground_truth`、(2) `command_proves_statement`（條件須寫進指令，使假宣稱無法過關）、(3) `result_matches_statement`、(4) 最多 3 條 `counterexample_commands`（宣稱為真時必無輸出，撈到資料即推翻）。
- **做法 2（盲測＋審查）**：驗證模型只見「事實」與權威來源表，自行提出來源與帶條件唯讀指令，由腳本執行後比對來源與真值一致，再進做法 1 審查與反例。

`paf factcheck` 依 `--tier low|standard|high` 分級（未指定但帶 `--verify` 時，DB 寫入或 D/F 類自動歸 `high`，其餘 `standard`），由 `framework/scripts/model_router.py` 自動選取反家族模型與 effort：

| 等級 | 適用情境 | 流程 | 驗證模型（`model_router.py`） |
|---|---|---|---|
| `low` | 一般內部低風險查詢 | 本機三欄＋收據，不呼叫第二模型 | 無 |
| `standard` | 一般對外文字（Slack/Email/Jira/PR）與結論 | 做法 1（審查＋結果一致＋反例） | `trivial`（`claude-sonnet-5-6 low` / `gemini-4-hydrogen-low`） |
| `high` | DB 寫入、批次清單、D 類歸屬、F 類全集陳述 | 做法 2（盲測）接做法 1（審查＋反例） | 一般 `standard`（`opus-5-6 low` / `hydrogen-medium`）；DB 寫入 `complex`（`opus-5-6 medium` / `neon-medium`） |

### 唯讀限制、PHI 與權威來源表
- **唯讀檢查**：僅允許登記查詢 runner（SQL 限單條 `SELECT/SHOW/DESCRIBE/EXPLAIN/WITH`）、`grep/rg/cat/head/tail/wc/ls/jq`、無 `-exec/-delete` 的 `find`、唯讀 `git/gh/kubectl`；禁止 pipe、redirect、指令串接與替換。
- **PHI 保護**：來源表預設 `"phi": true` 時不外送查詢內容，僅送 exit code、行數與正規化雜湊於本機比對；指令本身禁含病人姓名等 PII，用 ID 與過濾條件查。
- **權威來源表**：依序讀 `--sources`、`PAF_FACTCHECK_SOURCES`、repo 根目錄 `ground-truth-sources.json` 或 `reference/ground-truth-sources.json`。寫成衍生欄位直接失敗；格式見 `framework/scripts/factcheck.py`。

### 程式碼變更對應驗證
- `paf tests-fail-on-base --test-cmd "<cmd>"`（支援 `--change-type auto|bugfix|feature|refactor|docs|config`）：把新增／修改測試複製到 base worktree（安全掛載 repo 內頂層 `.venv`/`venv`/`node_modules`），證明 base 失敗、head 通過。觸碰治理／權限檔時拒絕豁免；純 refactor 須證明新／改測試在 base 與 head 皆通過。
- `paf drive-consensus`／`paf watch-prs` 的 `REVIEW_JSON_SCHEMA` 強制 `test_source_is_ground_truth`、`tests_prove_change` 與 `test_counterexamples`；任一不符機械翻為 `request_changes`。

## CLI 與 Hook 機制

### `paf factcheck <claims.json> [--verify] [--tier low|standard|high]`
收據寫入 `~/.cache/paf/factcheck/`（`PAF_FACTCHECK_DIR` 可覆寫），具 consensus key 時附加 HMAC 簽章。供應商 503/429 自動重試兩次（預設等 20s、60s，`PAF_FACTCHECK_VERIFIER_RETRY_WAITS` 可調）；三次皆敗時原樣重跑同檔，勿改寫 claims。

```json
{
  "target": "slack:C0EXAMPLE01",
  "claims": [
    {"id": "c1", "text": "account 10042 is inactive", "category": "D",
     "source": "app_db.accounts",
     "command": "python3 q.py \"SELECT id, status FROM accounts WHERE id=10042\"",
     "cross_check_command": "python3 q.py \"SELECT active FROM users WHERE account_id=10042\""},
    {"id": "c2", "text": "account 10042 has zero orders", "category": "C", "kind": "negative",
     "source": "app_db.orders",
     "command": "python3 q.py \"SELECT id FROM orders WHERE account_id=10042 LIMIT 1\"",
     "control_command": "python3 q.py \"SELECT id FROM orders WHERE account_id=10001 LIMIT 1\""},
    {"id": "c3", "text": "route requests to active account 10001", "label": "inferred", "from": ["c1", "c2"]}
  ]
}
```

判定規則：
- 已驗證事實須具 `source`、`command`、exit 0 且有輸出（可加 `expect_regex`）；來源屬衍生欄即失敗。
- `kind: negative`（C 類）：主指令須無輸出（接受 `grep`/`rg` 無命中 exit 1 且零輸出，禁 `grep -c`）且 `control_command` 有輸出。
- D 類須 `cross_check_command` 有輸出；F 類須 `full_set_command` 有輸出；推論的 `from` ID 須全數已驗證通過。

### `framework/hooks/require-factcheck-receipt.sh`（PreToolUse）
要求對外發送與 DB 寫入工具具備 120 分鐘內通過且 `target` 匹配的收據，每次判定記至 `~/.cache/paf/factcheck/hook-log.jsonl`：
- `PAF_FACTCHECK_MODE=warn`（預設）：缺收據暫停一次，重跑記為 override；高風險倉可在 repo `.claude/settings.json` 覆寫為 `block`。
- `PAF_FACTCHECK_MODE=block`：缺收據即擋下；Bash heredoc 餵直譯器的文字比對分支預設維持 warn（設 `PAF_FACTCHECK_HEREDOC_MODE=block` 可一併硬擋），MCP SQL／`psql`／`mysql` 與對外工具一律硬擋。
- `PAF_FACTCHECK_REQUIRE_DUAL=1`：僅接受 HMAC 簽章的異質雙模型收據（對外預設至少 `standard`、DB 寫入 `high`；可用 `PAF_FACTCHECK_MIN_TIER_OUTBOUND`／`PAF_FACTCHECK_MIN_TIER_DB` 細調，非法值 fail-closed）。
- 與 `validate-outbound-placeholders.sh` 並存：前者擋佔位符，本 hook 驗事實收據。
