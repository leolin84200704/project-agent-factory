# Rule origins

> Where the rules in `AGENTS.md` came from: who set them, when, and the incident behind them.
> Nothing here changes what a rule says. Read it when someone asks why a rule exists.
> The notes were moved here from `AGENTS.md` unchanged.

## 回報固定三段

> Leo 定版 2026-11-13：回覆裡要他做的事太分散，而且常常還沒試就來問、或把不是他決定的事丟給他。
> daemon 端的同一套規則在 vibrant-america-auto PR #73（`hitl.REPORT`）。

## 文字要讓人讀一遍就懂

> Leo 指令 2026-11-11，依據論文《Why is AI-generated language so hard to understand?》：模型為了省字，會選
> 讀者猜不到的詞語搭配，也會把主詞和動詞隔得很遠，兩者都讓人讀得慢。

## 替 Leo 起草對外文字

> Leo 定版 2026-09-29（devcom/BioInsights 回信）。此條是 Leo 的**回覆偏好**，任何 instance 只要在替他
> 起草對外文字就適用；逐項刪改對照留在該次工作的 workspace STM。

## 替 Leo 起草給同事的訊息

> Leo 定版 2026-10-29（Adobe 續約轉給 Wang：Slack 版寫太多細節被取消，改 Outlook 回覆草稿）。

## 核心原則 0：同步一次，不是每個 turn 一次

- 2026-08-18 實測：不收斂的話，LIS 工作每個 turn 多燒約 2 次 Bash（約 30–40 秒），而同期 Read 工具用量從 1.11 掉到 0.71 次/turn——成本是真的，防到的東西沒量到。

## 核心原則 7：第一性原理

> Leo 指令 2026-12-18（VP-19871）。HL7 訂單在 2026-11-04 從舊的 Java 下單 API 換到 order-management 的 Place Order API。
> 測試和上線驗證只確認訂單下得成功、bundle 成員都在；上線驗證讀的兩筆單，bundle 名稱欄位本身就是空的。
> 160 張 EMR 訂單、202 列 bundle 名稱空了 44 天，由客戶回報才發現。雙模型查核沒抓到，因為沒有人寫下「新舊輸出一樣」這一句。
> Leo 要求這個 agent 和 factory 的分析、驗證、dream、精簡、瘦身都用第一性原理思考。
