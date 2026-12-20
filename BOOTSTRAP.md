# BOOTSTRAP — 新建 Agent 已統一收歸 personal-agent-factory

> 雙工廠邊界（Leo 定版 2026-12-19）：
> - **`project-agent-factory`（本倉）** 專責現有全部 Agent 的執行期引擎、開機與管理規則（`CORE.md`、`profiles/personal.md`、`profiles/engineering.md`）、雙 Harness 同步（`framework/harness/sync_harnesses.py`）、瘦身與 self-improve 系統、`paf` CLI 與 hooks。
> - **`personal-agent-factory`** 專責**從零建立新 Agent 的骨架模板**（`templates/code-agent/`、`templates/memory-agent/`、`templates/service-agent/`）與新建參考型錄（`PATTERNS.md`）。

## 如何建立新 Agent（統一唯一入口）

打開 `personal-agent-factory` 並使用 `.claude/agents/meta-agent.md` 建立新專案，依任務選擇三套骨架之一：

| 類型 | 模板位置（`personal-agent-factory`） | `instance.json` `profile` | 載入的 L1 開機檔（本倉） |
|---|---|---|---|
| 開發與工作 Code Agent | `templates/code-agent/` | `"engineering"` | `profiles/engineering.md` |
| 個人生活與領域記憶 Agent | `templates/memory-agent/` | `"personal"` | `profiles/personal.md` |
| 獨立伺服器機器人產品 | `templates/service-agent/` | `"engineering"`（程式碼維護時） | `profiles/engineering.md` |

## 新建完成後的執行期接線（由本倉提供）

1. **雙 Harness 全域同步（每台機器一次或升級後）**：
   ```bash
   python3 framework/harness/sync_harnesses.py
   bash framework/githooks/install.sh
   ```
2. **驗證 L2 索引與啟動預算**：
   ```bash
   paf score --dir <new_agent_dir>
   python3 framework/harness/session_start_router.py --harness json <<< '{"cwd":"<new_agent_dir>"}'
   ```
3. **掛載夜間記憶整理排程（可選）**：
   ```bash
   bash framework/scripts/install-launchd.sh --agent-dir <new_agent_dir>
   ```
4. **維護紀律**：修改框架、開機 profile、hooks、dream 或 `paf` 一律開在 `project-agent-factory` 的 session 處理，不在產品或 ticket 工作對話裡順手修改。
