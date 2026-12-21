---
name: retrospective
description: Work Loop Step 8 回顧反思協議
trigger: 由 SKILL.md Step 8 自動觸發，不獨立使用
---

# Retrospective Protocol

> Step 8 讀取完整 STM 檔（`{memory_root}/storage/short_term_memory/{ticket_id}.md`），按以下五項產出回顧並寫回 STM `## Retrospective` 與 `## Lessons Learned`。

## 五項分析

1. **結果比較**：對照 Step 2 初始假設與 Step 7 實況、預期 vs 實際改動檔數／行數，標註 scope 變化（擴大／縮小／一致）。
2. **失敗分析**：提取 STM `## Failures` 每筆紀錄，逐一填寫：失敗描述、根因、是否可預防、修法、耗時、**被違反的不變量**、**最低可強制階**（見 `framework/ENFORCEMENT-LADDER.md` 第 1–7 階與具體機制，例：型別／constraint／hook／CI／測試；凡 1–6 階須帶機制進 lesson PR，不以純 prose 入庫），並寫重做策略。
3. **模式識別**：Grep 過往 STM 與 LTM，標出已知模式匹配、新發現 pattern／gotcha 與需求措辭觀察。
4. **可帶走教訓**：分技術面、流程面、工具面條列具體改進。
5. **信心度（1–5）**：依分析準確度、可預防失敗數、人工介入次數與效率自評：
   `1`=全靠指導、`2`=方向對細節多錯、`3`=多數正確、`4`=僅需微調、`5`=獨立高品質完成。

## 輸出模板

```markdown
# Retrospective: {ticket_id}

## 1. 結果比較
- 初始假設 / 最終結果 / 差異 / 改動範圍（預期 vs 實際）/ Scope 變化

## 2. 失敗分析
- 失敗總數: N | 可預防: M | 重做策略: ...
| 失敗描述 | 根因 | 可預防 | 修法 | 耗時 | 被違反不變量 | 最低可強制階與實作 |
|---|---|---|---|---|---|---|

## 3. 模式識別
- 已知模式匹配 / 新發現 pattern / 需求措辭特點

## 4. 可帶走的教訓
- 技術 / 流程 / 工具

## 5. 信心度
- 分數: N/5 | 理由: ... | 改進方向: ...
```
