---
name: verify
description: 驗證開明體系的修改真的能用。改過 scripts/、marketing_content_engine.py、stocks.txt、risk_rules.yaml、config/、requirements.txt 或 .github/workflows/ 之後，在回報完成、commit 或開 PR 之前使用。
---

# 驗證開明體系

目的是確認使用者最後會收到正確的東西。程式沒有噴錯不算通過。

## 安全界線

- 不推播 Telegram，不寫 Supabase，不觸發正式的 workflow。
- 不要求、不讀取、不印出金鑰。以下步驟都不需要金鑰。
- 這個 repo 是公開的，Actions log 別人看得到。持股、成本、本金不可以出現在 log、commit 或 PR 說明。
- 驗證沒過時修程式，不改檢查條件。檢查本身寫錯才改，並說明理由。

## 步驟

### 1. 安裝與正式環境相同的套件

正式環境是 Python 3.11，套件只設下限，所以會裝到最新版。每次都用新的虛擬環境，才抓得到新版套件造成的問題。

```bash
python3.11 -m venv /tmp/verify && /tmp/verify/bin/pip install -q -r requirements.txt pytest
```

沒有 3.11 就用現有版本，並在回報中註明。

### 2. 單元測試

```bash
/tmp/verify/bin/python -m pytest -q tests
```

### 3. 離線跑完整條監控流程

```bash
/tmp/verify/bin/python .claude/skills/verify/check_monitor.py
```

用假行情跑 `stock_monitor.py`，檢查送出去的內容：每一檔都有結果、單位是張、沒有 NaN、缺漏會點名、出事時 workflow 會變紅。

先在修改前的版本跑一次。原本就失敗的項目照實列出，不算在這次修改頭上，但也不能說成全部通過。

### 4. 依修改範圍加做

| 改了什麼 | 加做 |
| --- | --- |
| 抓資料、單位、日期、指標 | 步驟 5 的真實數據比對 |
| 戰情室、`swing_filter.py`、`risk_rules` | `DRY_RUN=1 FORCE_RUN=1 SNIPER_CODES=2330,2303 /tmp/verify/bin/python scripts/postmarket_swing_report.py`。不要帶 `POSITIONS_JSON` 或 Supabase 金鑰，報告會印出持股 |
| `marketing_content_engine.py` | 只跑 `tests/test_marketing_content_engine.py`。evening 模式即使 `DRY_RUN=1` 也會寫檔 |
| workflow 的 cron | 把 UTC 換算成台北時間寫出來。同步檢查 keepalive 的 `if` 是否還對得上 cron 字串 |
| 新增資料表欄位 | 確認 `supabase/schema.sql` 有同樣的欄位，並提醒使用者要先在 Supabase 執行 |
| 修 bug | 補一個測試，確認它在修正前會失敗、修正後會通過 |

### 5. 真實數據比對（需要能連到 Yahoo 與證交所）

```bash
env -u TELEGRAM_BOT_TOKEN -u TELEGRAM_CHAT_ID -u SUPABASE_URL -u SUPABASE_ANON_KEY -u SUPABASE_SERVICE_ROLE_KEY \
  STOCKS_OVERRIDE=2330,2637,6446 T86_WAIT_DEADLINE=00:00 /tmp/verify/bin/python scripts/stock_monitor.py
```

這三檔分別代表一般上市股、航運股（會用到 BDI）、上櫃股（`.TWO`）。

- 收盤價與成交量：和證交所或櫃買中心同一天的數字比對。Yahoo 的量是「股」，證交所網頁常用「張」。
- 外資買賣超：和證交所 T86 同一天比對，單位是張。
- 日期：確認股價日期與外資日期各是哪一天。盤中看到前一天的外資資料是正常的。

雲端 session 常擋掉 Yahoo，會看到 403。這時把這一步寫成「未驗證」，不要用記憶中的股價代替，也不要說成通過。

## 回報格式

```
結論：可以合併／不可以合併／部分未驗證
| 檢查 | 結果 | 證據（實際輸出的關鍵一行） |
原本就存在的問題：
沒有驗證到的部分與原因：
```

任何一步沒跑，就寫沒跑。
