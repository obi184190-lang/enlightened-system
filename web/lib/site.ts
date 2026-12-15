// 全站常數：改訂閱連結或方案文字只需改這裡（或設定環境變數）
export const CAPAFY_URL =
  process.env.NEXT_PUBLIC_CAPAFY_URL || 'https://capafy.ai/zh-hant/agent/3857512583';

// 正式網址（sitemap、robots、canonical、JSON-LD 都用這個）。
// 刻意寫死、不讀環境變數：Vercel 的專案專屬網址（*-projects.vercel.app）若被設成 SITE_URL，
// Google Search Console 會判定 sitemap 為「不允許的網址」。換網域時只改這一行。
export const SITE_URL = 'https://enlightened-system.vercel.app';
export const SITE_NAME = '開明體系台股量化情報專家';
export const SITE_DESCRIPTION =
  '每日 06:15 國際台股連動日報、16:00 盤後個股量化監控：以 RSI、MACD、量能與外資籌碼建構的台股 AI 量化情報。';

export const PLAN = {
  trialDays: 3,
  monthlyCalls: 150,
  priceUsd: 6.6,
} as const;

export const DISCLAIMER =
  '本網站內容僅為量化模型之資訊整理與教育用途，不構成任何投資建議或證券買賣推介。' +
  '投資涉及風險，投資人應自行判斷並承擔損益，過去績效不代表未來表現。' +
  '本服務非證券投資顧問事業，不提供個別化投資建議。';

/** 把 JSON-LD 安全地塞進 <script>：避免內容裡的 </script> 截斷標籤 */
export function jsonLd(data: unknown): string {
  return JSON.stringify(data).replace(/</g, '\\u003c');
}
