import { NextResponse } from 'next/server';

// 免費 AI 診股沙盒：讀 stock_monitor_signals（與 scripts/supabase_publisher.py 欄位一致），
// 套用與 marketing_content_engine.py 相同的付費牆：最新交易日 BUY 的進場價、信心度、
// +15% 目標價、-5% 停損價（以及可反推價位的 MA20/MA50）不回傳。
// 只用 anon / sb_publishable_ 金鑰；不要在網站放 service_role。

type SignalRow = {
  stock_code: string;
  stock_name: string | null;
  signal: string | null;
  confidence: number | null;
  price: number | null;
  rsi: number | null;
  macd_status: string | null;
  vol_ratio: number | null;
  foreign_net_buy: number | null;
  chip_rating: string | null;
  data_date: string | null;
};

const SELECT =
  'stock_code,stock_name,signal,confidence,price,rsi,macd_status,vol_ratio,foreign_net_buy,chip_rating,data_date';

function supabaseConfig() {
  const url = (process.env.SUPABASE_URL || '').trim().replace(/\/+$/, '').replace(/\/rest\/v1$/, '');
  const key = (process.env.SUPABASE_ANON_KEY || '').trim();
  if (!/^https?:\/\//.test(url) || !key) return null;
  const headers: Record<string, string> = { apikey: key, Accept: 'application/json' };
  if (!key.startsWith('sb_publishable_') && !key.startsWith('sb_secret_')) headers.Authorization = `Bearer ${key}`;
  return { url, headers };
}

export async function GET(req: Request) {
  const code = (new URL(req.url).searchParams.get('code') || '').trim().toUpperCase().replace(/\.TWO?$/, '');
  if (!/^[0-9A-Z]{4,6}$/.test(code)) {
    return NextResponse.json({ error: '請輸入 4~6 碼台股代號，例如 2330' }, { status: 400 });
  }

  const cfg = supabaseConfig();
  if (!cfg) return NextResponse.json({ mode: 'demo' });

  try {
    const [one, latest] = await Promise.all([
      fetch(`${cfg.url}/rest/v1/stock_monitor_signals?select=${SELECT}&stock_code=eq.${code}`, {
        headers: cfg.headers,
        next: { revalidate: 300 },
      }),
      fetch(`${cfg.url}/rest/v1/stock_monitor_signals?select=data_date&order=data_date.desc.nullslast&limit=1`, {
        headers: cfg.headers,
        next: { revalidate: 300 },
      }),
    ]);
    if (!one.ok || !latest.ok) return NextResponse.json({ mode: 'demo' });
    const rows = (await one.json()) as SignalRow[];
    const latestDate = ((await latest.json()) as { data_date: string | null }[])[0]?.data_date ?? null;
    const row = rows[0];
    if (!row) return NextResponse.json({ mode: 'live', found: false, code });

    const locked = row.signal === 'BUY' && row.data_date === latestDate;
    return NextResponse.json({
      mode: 'live',
      found: true,
      locked,
      code: row.stock_code,
      name: row.stock_name,
      signal: row.signal,
      dataDate: row.data_date,
      rsi: row.rsi,
      macd: row.macd_status,
      volRatio: row.vol_ratio,
      foreignNetBuy: row.foreign_net_buy,
      chipRating: row.chip_rating,
      // 非上鎖的列：只給信心度區間，不給精確值
      confidenceBand: locked || row.confidence == null ? null : row.confidence >= 0.5 ? '中高' : row.confidence >= 0.3 ? '中性' : '偏低',
    });
  } catch {
    return NextResponse.json({ mode: 'demo' });
  }
}
