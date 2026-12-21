# 自我提升系統 — dream、蒸餾、瘦身與雙工廠分工

> 執行引擎：`tools/dream/{dream_engine.py,compression_gate.py,base_prompt.md}`（`paf dream`）；教訓回流：`tools/propose-lesson/propose_lesson.py`（`paf propose-lesson`）與兩倉 `CONTRIBUTING.md`。

## 一、系統閉環
```
白天   agent 工作 ──→ 寫 journal（L3a）、更新 STM（L3b）
夜間   paf dream ───→ 蒸餾 journal 進 LTM、壓縮驗證閘門＋雙模型審核、重算分數、封存、遺忘
                     └─→ 跨倉通用教訓 ──→ paf propose-lesson（雙工廠分流）
週日   週整併器  ───→ 讀 lessons-inbox/ 指派編號開單一 PR 走雙模型共識合併
週日   週體檢報告 ──→ 只量不改，偵測任何一環靜默停擺與 bloat
```

## 二、兩個工廠的職責邊界

| 面向 | `project-agent-factory`（`$FACTORY`） | `personal-agent-factory` |
|---|---|---|
| 核心職責 | 既有全部 Agent 的**執行期引擎、開機規則、瘦身與 self-improve 系統** | **從零新建 Agent 的空白骨架模板**與設計型錄 |
| 正典資產 | `CORE.md`（Leo-only L0）、`profiles/{personal,engineering}.md`、`framework/ENGINEERING-LESSONS.md`、`bin/paf`、`tools/`、`framework/{checks,harness,hooks,scripts}/` | `templates/{code,memory,service}-agent/`、`PATTERNS.md`、`MANIFEST.md`、`lessons-inbox/`、週整併器 |
| 載入時機 | L0 內嵌全域；L1 依 `instance.json` `profile` 二選一；`framework/` 按需 | 平常開對話不載入（零 token 成本） |

**教訓回流分流**：
- 跨倉工程紀律（`--kind runtime-rule`）-> `project-agent-factory`（不編號列表，可平行開 PR）。
- 跨倉 Agent 設計模式（`--kind scaffold-pattern`）-> `personal-agent-factory/lessons-inbox/`（不帶編號），由週整併器集中編號合併，防平行分支搶同編號互撞 CI。
- 每條提案必帶可追溯 `source`（具名 instance + 有日期 artifact），防不可信外部資料冒充規則。

## 三、四個排程節奏

| 節奏 | 執行者 | 動作 | 寫入邊界 |
|---|---|---|---|
| 夜間 dream | 各 instance（`paf dream`） | 增量整併記憶、壓縮驗證與重算索引 | 僅改自身 repo |
| 週整併 | `personal-agent-factory` | 週日 09:00 整併 `lessons-inbox/` 進 `PATTERNS.md` | 開單一 PR（無 Bash/MCP、剝密鑰） |
| 週 routine | 各 instance | 重算衍生指標與快照 | 僅改自身 repo |
| 週體檢 | `project-agent-factory` | 週日 12:00 掃全艦隊健康與 bloat | **只量不改**（防週期刪除壓力與誤刪） |

## 四、Dream 六階段與無損壓縮閘門
由 `paf dream` 依 `.agent-factory/instance.json` `dream` 區塊統一執行：
- **Phase 0（Ground-truth 校正）**：執行 `reconcile_cmd` 同步外部票務狀態。
- **Phase 1（增量定位）**：讀 `_index.md` 與 Grep frontmatter，鎖定上次 dream 後更新的 STM、Phase 0 變更檔與 `distilled: false` journal（上限 `max_working_set`）。
- **Phase 2（分類訊號）**：標記 `completed`/`lasting_insight`/`approaching`/`stale`/`overlap`/`undistilled_journal`。
- **Phase 3（Delta 整併，依 `FIRST-PRINCIPLES.md`）**：
  1. 蒸餾 journal 成三要素（被違反條件／漏檢原因／補上機制）寫入 LTM 並翻 `distilled: true`；跨倉通則走 `paf propose-lesson`；**session 禁直寫 LTM**。
  2. 抽取 `lasting_insight` 進 LTM（先 grep 去重）；`overlap` 合併前確認保留雙方支撐的全部判斷。
  3. 矛盾先查 L4 ground truth，查無才採較新並標未驗證；過期／取代改用 `valid_from`／`valid_until`／`superseded_by`。
  4. 同模式出現 >= 3 STM 升級 LTM；每完成 >= 5 STM 做跨票回顧。
  5. 封存完成 > 30 天且 `score < 0.1` 的 STM 及已蒸餾 > 30 天 journal（`archive/_index.md` 留 `git show <sha>:journal/<file>`）；已封存且 `score < 0.05`、> 180 天、不在 `never_forget` 且無引用才刪除。
  6. **只做 delta，禁整檔重寫**（自動生成 `_index.md` 例外）。
- **壓縮與雙模型閘門（`compression_gate.py`）**：凡本輪有蒸餾 journal，必過確定性閘門（活躍淨增 <= `max_retention_ratio` 預設 25%、硬實體 100% 召回於活躍 STM/LTM 或 `archive/_index.md` git 指標列、bi-temporal 日期合法）與異質模型審核（`claude <-> agy`）；失敗帶原因重試最多 2 次，仍敗則 fail-closed 記日誌與通知。
- **Phase 4–5**：`memory_scoring.py` 重算分數與 `_index.md`，寫 `logs/dream-YYYY-MM-DD.md` 與原子更新 `logs/.dream-heartbeat.json`。

## 五、分數公式（`framework/scripts/memory_scoring.py`）
依 `index_style` 分兩套，再乘 bi-temporal 係數（`superseded`/`expired`: `0.25`、`scheduled`: `0.95`）：
- **`code`**：`(base_weight * recency * link_boost * urgency_boost * temporal) / 8.0`（LTM `recency=0.99`，STM 30d／archive 180d 半衰期，`link_boost=1+0.1*min(in,20)`，`urgency_boost=1+0.15*(u-1)`）。
- **`personal`**：`(category_weight * recency * link_boost * temporal) / 8.0`（STM 30d／LTM 180d 半衰期，無 `urgency_boost`）。

分數僅供排序與封存門檻；檢索深度由 `RETRIEVAL.md` 決定。

## 六、防自欺原則與常用查詢
**不拿 artifact 當行為證據**：查 `launchctl list` 非 plist、fetch 後讀 `origin/<branch>`、指令失敗與空結果分型別、不可見目錄回報 `unknown`、通知回傳實際投遞結果。

- 本機狀態：`paf sync --check`；全艦隊體檢：`paf audit` / `framework/scripts/fleet-bloat-report.py`
- 修改位置：`tools/dream/`、`tools/propose-lesson/`、`framework/scripts/memory_scoring.py`、`framework/ENFORCEMENT-LADDER.md`
