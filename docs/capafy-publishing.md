# Capafy Agent 發布與維護說明

本檔記錄 `skills/enlightened-taiwan-stock` 如何發布成 Capafy 付費 Agent，以及之後更新、換金鑰時要注意的事。**本檔不含任何金鑰值。**

最後更新：2026-12-06

## Agent 基本資料

| 項目 | 設定 |
|---|---|
| Agent ID | `3857512583`（之後更新一律沿用，不要另建新 Agent） |
| 狀態 | 2026-12-07 審核通過並上架（v1.0.0）；創作者認證 2026-12-07 通過 |
| 公開連結 | https://capafy.ai/zh-hant/agent/3857512583 |
| 名稱 | 開明體系台股情報分析專家 雙引擎自動化投研情報站 |
| 定價 | 每月訂閱 US$6.6，3 天免費試用，每月 150 次請求 |
| 執行方式 | 執行於 Capafy（run_online），隨需啟動 |
| 執行環境 | Claude Code（`claude-sdk`） |
| 技能 | `enlightened-taiwan-stock`，平台路徑 `.claude/skills/enlightened-taiwan-stock` |
| 主模型 | Haiku 4.5（`claude-haiku-4-5-20251001`），預估執行時間 1 分鐘 |
| 資料分享聲明 | AI 服務提供方 Anthropic；其他第三方 Supabase（僅以股票代號查詢唯讀台股資料） |

## Capafy 上託管的金鑰

在 Capafy 審核頁的「金鑰託管」設定，值只存在 Capafy，不在本儲存庫。

| 名稱 | 內容 |
|---|---|
| `ANTHROPIC_API_KEY` | Claude Console 的 `capafy-agent` 金鑰，服務網域 `https://api.anthropic.com` |
| `SUPABASE_URL` | `https://ejxemwuxkcqtsubzggxm.supabase.co` |
| `SUPABASE_ANON_KEY` | Supabase 的 **publishable** 金鑰（`sb_publishable_...`） |

**Capafy 絕對不要放 `sb_secret_` 或 service_role 金鑰。** Agent 只需要唯讀權限。

## Supabase secret 金鑰放在哪裡

| Supabase 金鑰名稱 | 用途 | 存放位置 |
|---|---|---|
| `enlightened_system` | 股票監控寫入 `stock_monitor_signals` | 本儲存庫 Actions secret `SUPABASE_SERVICE_ROLE_KEY` |
| `taiwan_stock_report_v2` | 日報寫入 `daily_macro_reports` | `taiwan-stock-daily-report` 的 Actions secret `SUPABASE_SERVICE_ROLE_KEY` |

Claude Console 的 API 金鑰：日報用 `taiwan-stock-bot`，Capafy Agent 用 `capafy-agent`，兩者共用同一個帳戶餘額。

### 換金鑰的順序

1. 在 Supabase（Project Settings → API Keys）建新的 secret key。
2. 更新所有使用處（GitHub Actions secret）。
3. 手動執行 workflow，確認紀錄出現寫入成功的訊息。
4. 最後才刪除舊金鑰。

## 更新 Agent 的步驟

雲端工作階段結束後，publisher 與登入狀態都會消失，每次更新都要重來：

1. 修改 `skills/enlightened-taiwan-stock` 並推上 GitHub。
2. 依 `https://api.capafy.ai/install-publisher-skill.md` 安裝 capafy-publisher 到 `~/.claude/skills/`。
3. 登入：用 Email 驗證碼（`login-init` → `login-verify`）。驗證碼 5 分鐘內有效，要先同意 Capafy 服務條款與隱私權政策。
4. `publish-init --env claude-sdk --runtime-dir <本儲存庫根目錄> --skill-dir <本儲存庫>/skills/enlightened-taiwan-stock --agent-id 3857512583`，再用 `--selections-file` 送出選擇。
5. 到回傳的網址確認技能，按「確認提交」。
6. `publish-submit --agent-id 3857512583 --action prepare`，再 `--action continue_upload`。
7. 到回傳的審核頁確認金鑰託管，然後提交審核。
8. 用 `publish-remote-status --agent-id 3857512583` 確認平台狀態。

這版 publisher 沒有 `publish-configure` 指令，金鑰託管是在上傳後的審核頁完成。

## 踩過的雷

| 狀況 | 解法 |
|---|---|
| 雲端環境存過無效的 `api.capafy.ai` 網路密鑰，代理會蓋掉登入後的權杖，一直回 401 | 到環境設定刪除該網路密鑰 |
| 審核頁、確認頁是臨時連結，約 1 小時失效，未保存的內容會消失 | 填一段就保存一次；過期用 `publish-refresh-url` 取新連結，不要按「重新上傳套件」 |
| LLM 設定的密鑰值是平台帶入的佔位文字，驗證回 `invalid x-api-key` | 清空後貼上 Claude Console 新建的金鑰（建立時選「其他地方」） |
| `SUPABASE_URL` 留著範例文字 `<專案ID>`，保存時 Internal server error | 填真正的專案網址 |
| 「Agent 工作區」一直紅色 | 資料分享聲明的「AI 服務提供方」是必填 |
| 切到 Codex 執行環境就要 OpenAI 金鑰 | 維持 claude-sdk |
| 金鑰出現在截圖或聊天裡 | 立刻依上面的順序換掉 |

## 待辦（2026-12-05）

- [x] 儲值 Anthropic（2026-12-06）：已加值約 US$10，啟用自動儲值（低於 US$5 補回 US$20），每月支出上限 US$50。
- [x] 修 `stock_monitor_signals` 欄位型別（2026-12-06）：線上 `confidence` 原本是 integer，已改成 numeric；Stock Monitor #464 確認「6 檔訊號已 upsert」。線上表另有 `id` 主鍵與 `stock_code` 唯一鍵，`data_date` 為 text。
- [x] RLS 複檢（2026-12-06）：兩張表都已開啟 RLS，各只有一條 `SELECT to public` 政策，沒有 INSERT／UPDATE／DELETE。
- [ ] 審核通過後上傳 v1.0.1：技能已加上「資料基準」開頭與查無個股的引導（同 Agent ID，`publish-init` 重新走一次）。
- [ ] 審核通過後更新歡迎訊息（3 個引導範例）；「關於你」可隨時填。
- [ ] 等創作者認證與 Agent 審核結果（Email 通知）。
- [ ] 上架後用試用期實測：日報重點、個股訊號、BUY 清單；確認回覆附免責聲明。
