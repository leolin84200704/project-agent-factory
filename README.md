# project-agent-factory

Leo 所有既有 Agent 的共用執行期底座：統一管理 L0 底線、個人與工程平行開機設定檔、雙 Harness 橋接、記憶瘦身與 self-improve 系統、`paf` CLI 以及安全攔截 hooks。

> 雙工廠邊界（2026-12-19 定版）：
> - **`project-agent-factory`（本倉）**：管理既有全部 Agent 的瘦身、開機與管理規則、self-improve 系統與執行期工具。
> - **`personal-agent-factory`**：專責創建新 Agent 的骨架模板（`code-agent`、`memory-agent`、`service-agent`）與設計模式參考型錄（`PATTERNS.md`）。

## 分層載入架構

| 層 | 內容 | 位置 |
|---|---|---|
| L0 通用底線 | 7 條 180 中文字不可退讓原則（僅限 Leo 本人直接修改） | `CORE.md`（由 `sync_harnesses.py` 直接內嵌進雙 Harness） |
| L1 平行開機檔 | 依 `.agent-factory/instance.json` `profile` 二選一載入，絕不混載 | `profiles/personal.md` 或 `profiles/engineering.md`（`AGENTS.md` 為指向後者的相容 symlink） |
| Framework | 按需載入的工作流程、檢索協議、第一性原理、工程教訓、hooks、雙 Harness 路由與排程腳本 | `framework/`、`bin/paf`、`skills/` |
| L2/L3 Instance | 各 Agent 自己的專屬記憶、`_index.md` 與 `.agent-factory/instance.json` | 各 Agent 倉庫 |

## 新機器安裝與雙 Harness 同步

```bash
FACTORY=~/personal_project/project-agent-factory   # 工作機放 ~/src/project-agent-factory
git clone git@github.com:leolin84200704/project-agent-factory.git "$FACTORY"
python3 "$FACTORY/framework/harness/sync_harnesses.py"
bash "$FACTORY/framework/githooks/install.sh"
for s in "$FACTORY"/skills/*/; do ln -sfn "$s" ~/.claude/skills/$(basename "$s"); done
```

執行 `python3 framework/harness/sync_harnesses.py --check` 可檢查 `~/.claude` 與 `~/.gemini` 是否與本倉保持同步。

## 目錄

```
CORE.md                      ← L0 底線（≤200 中文字，human_only_files 僅限 Leo 修改）
profiles/
├── personal.md              ← 個人生活型 Agent L1 開機規則（≤4,000 bytes）
└── engineering.md           ← 工程與技術專案 L1 開機規則（AGENTS.md symlink 指向此檔）
bin/paf                      ← 統一 High-Trust CLI（score / verify / ship / factcheck / audit）
BOOTSTRAP.md                 ← 新建 Agent 入口指引（統一委派至 personal-agent-factory）
CONTRIBUTING.md              ← 變更與教訓 PR 規則
framework/
├── harness/                 ← 雙 Harness（Claude Code + Antigravity）開機路由、同步器與 L0 保護
├── checks/                  ← bootstrap_budget.py、dune_lint.py
├── hooks/                   ← PreToolUse 安全與驗證資產攔截 hooks
├── githooks/                ← 全域 git pre-commit / pre-push 門禁
├── scripts/                 ← memory_scoring.py、dream、fleet-bloat-report.py、paf_watcher.py
├── templates/               ← 執行期檔案格式樣板（stm.md、journal.md、settings.json）
└── *.md                     ← 按需載入框架文件（WORK-LOOP、RETRIEVAL、FIRST-PRINCIPLES、SELF-IMPROVEMENT 等）
skills/                      ← 共用 skills
```
