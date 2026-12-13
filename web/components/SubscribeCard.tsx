import { CAPAFY_URL, PLAN } from '@/lib/site';

const FEATURES = [
  '06:15 國際台股連動日報完整版',
  '16:00 盤後個股 BUY / HOLD 訊號與量化信心度',
  '進場價、+15% 目標價、-5% 停損價完整點位',
  `AI 情報專家問答：每月 ${PLAN.monthlyCalls} 次調用`,
];

export default function SubscribeCard({ compact = false }: { compact?: boolean }) {
  return (
    <div className="relative overflow-hidden rounded-2xl border border-emerald-400/30 bg-gradient-to-br from-emerald-500/10 via-slate-900 to-slate-950 p-8 shadow-xl shadow-emerald-500/10">
      <div className="absolute -right-16 -top-16 h-48 w-48 rounded-full bg-emerald-500/20 blur-3xl" aria-hidden />
      <p className="inline-block rounded-full bg-amber-400/15 px-3 py-1 text-sm font-semibold text-amber-300">
        {PLAN.trialDays} 天免費試用
      </p>
      <div className="mt-4 flex items-baseline gap-2">
        <span className="text-5xl font-extrabold tracking-tight text-white">US${PLAN.priceUsd}</span>
        <span className="text-slate-400">/ 月</span>
      </div>
      <p className="mt-2 text-slate-300">
        {PLAN.trialDays} 天免費試用・每月 {PLAN.monthlyCalls} 次調用・US${PLAN.priceUsd}/月，隨時可取消
      </p>
      {!compact && (
        <ul className="mt-6 space-y-2 text-slate-200">
          {FEATURES.map((f) => (
            <li key={f} className="flex gap-2">
              <span className="text-emerald-400">✓</span>
              {f}
            </li>
          ))}
        </ul>
      )}
      <a
        href={CAPAFY_URL}
        target="_blank"
        rel="noopener"
        className="mt-8 block rounded-xl bg-emerald-500 px-6 py-4 text-center text-lg font-bold text-slate-950 transition hover:bg-emerald-400"
      >
        立即開始免費試用
      </a>
      <p className="mt-3 text-center text-xs text-slate-500">透過 Capafy 安全訂閱・試用期內取消不收費</p>
    </div>
  );
}
