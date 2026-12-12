# 開明體系官網（Next.js App Router）

```bash
cd web
npm install
npm run dev      # http://localhost:3000
npm run build
```

## 部署（Vercel）
- Root Directory 設為 `web`
- 環境變數見 `.env.example`：正式網址寫死在 `lib/site.ts` 的 `SITE_URL`（https://enlightened-system.vercel.app），換網域時改那一行；`NEXT_PUBLIC_CAPAFY_URL`、
  `SUPABASE_URL` + `SUPABASE_ANON_KEY`（AI 診股沙盒；未設定時沙盒顯示示範模式）
- 沙盒只能用 anon / `sb_publishable_` 金鑰，不要放 service_role

## 內容來源
`generated_marketing/blog/*.md` 由根目錄 `marketing_content_engine.py --mode evening` 產生，
GitHub Actions（`.github/workflows/auto_marketing_pipeline.yml`）commit 回 main 後觸發重新部署。
push 成功後會用 Gmail SMTP 寄摘要信到 `obi184190+butler@gmail.com`；需在 GitHub Secrets 設定 `GMAIL_USER` 與 `GMAIL_APP_PASSWORD`（Google 帳戶的應用程式密碼）。
訂閱連結與方案文字集中在 `lib/site.ts`。
