---
name: work-loop
description: 完整的 ticket 處理 9 步工作流（Retrieve -> Analyze -> Debate -> Discuss -> Execute -> Review -> Complete -> Retrospective -> Journal）
version: 2.1.0
owner: project-agent-factory
trigger:
  - work loop {ticket_id}
  - 處理 ticket {ticket_id}
  - handling a formal engineering ticket or wave task
inputs:
  - ticket or wave doc, target repos, and L2 memory indexes
outputs:
  - verified PR delivery, STM update, retrospective, and session journal
used_by:
  - code-agent instances
reversibility: semi-reversible
limitations: Canonical step details live in framework/WORK-LOOP.md; guarded main merges require Leo.
---

# Work Loop

> Source of truth 在 `$FACTORY/framework/WORK-LOOP.md`（探測 `~/src/project-agent-factory` 或 `~/personal_project/project-agent-factory`）。所有記憶操作直接讀寫 instance repo 的 markdown；session 只寫 journal，LTM 由 dream 蒸餾（`framework/RETRIEVAL.md`）。

## Harness 執行對照
- **STM**：`{memory_root}/storage/short_term_memory/{ticket_id}.md`（模板 `framework/templates/stm.md`），直接編輯對應 `##` 區段。
- **檢索與 L4**：讀各 tier `_index.md` + Grep 定位，不預載 L3；外部現況一律查 L4 真實系統。
- **選模（第一步）**：先跑 `paf select-model --title "{ticket_title}" --author-family <claude|gemini>`（`framework/MODEL-BENCHMARK.md`），把 `planner`/`executor`/`reviewer` 模型與 effort 寫入 STM `### Model Plan`。
- **子 agent**：Step 2 explore 與 Step 3 debate trio 依 `framework/WORK-LOOP.md` 派發；無相依子任務預設平行。
- **失敗紀錄**：任一步失敗立即記完整錯誤與假設至 STM `## Failures`，低風險修完續跑，高風險暫停回報。
- **佔位符**：`{ticket_system}`、`{branch_pattern}`、`{memory_root}` 由各 instance `CLAUDE.md` 指定。

## Step 8 & Step 9
- **Step 8**：讀完整 STM，依 `RETROSPECTIVE.md` 寫回 `## Retrospective` 與 `## Lessons Learned`。
- **Step 9**：依 `framework/RETRIEVAL.md` 寫結構化 `journal/YYYY-MM-DD-{slug}.md`（符合 `journal_hygiene.py` 4 KB 與去重），不直寫 LTM。
