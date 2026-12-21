# Regression Suite — 私有行為與記憶評測

> 以真實失敗轉化的可機械判定題庫，量測記憶與規則改動是否帶來淨收益（勿用公開 benchmark）。

## 佈局與題目格式（per instance）
- 題庫：`{instance}/eval-tasks/{task-id}.md`（私有，禁進公開 repo）
- 輸出：`{instance}/eval-output/{date}-regression-{label}.json`

```markdown
---
id: gcp-project-id
source: journal/YYYY-MM-DD-slug.md
created: YYYY-MM-DD
type: recall   # recall | discipline | behavior
expect: "expected-pattern"
expect_all:
  - "token-a"
forbid: "wrong-pattern"
---
（單一具體問題 prompt）
```

## 出題與 Grader 紀律
1. **源於真實失敗**：每題 `source:` 指明 STM Failures／journal／LTM gotcha，只考模型無法自推的 non-inferable 事實或紀律。
2. **純程式判定**：用 regex 或腳本 grader，不用 LLM judge；`expect_all` 一律用 YAML block list。
3. **先驗 grader 再入庫**：手寫正解確認判定可過（防 regex 跳脫錯誤），失敗時保留原回答至 `eval-output/failed-outputs/`。
4. **維護**：維持 20–50 題；連續 6 個月全過且來源失效時於 frontmatter 標 `retired: YYYY-MM-DD`。

## 執行與對照
- **預設 `k=3`（`pass^3`）**：`k=1` 僅作 smoke；釘住 `REGRESSION_MODEL`、僅開 Read/Glob/Grep、設 `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`，記 pass/fail、tokens、turns、耗時。
- **Memory-ablation（月跑）**：於乾淨 `git worktree` 清空 memory（保留 `CLAUDE.md`）重跑；`pass_delta > 0` 或 ablated tokens/turns 明顯較高才證實記憶淨收益，跑完刪 worktree。
- **Lesson eval gate**：跨倉 lesson PR 合前在 branch 與 `main` 對照；pass 降或 tokens 顯著升即附數據駁回。
