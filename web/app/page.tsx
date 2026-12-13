import Link from 'next/link';
import Sandbox from '@/components/Sandbox';
import SubscribeCard from '@/components/SubscribeCard';
import { getAllPosts } from '@/lib/blog';
import { CAPAFY_URL, PLAN, SITE_DESCRIPTION, SITE_NAME, SITE_URL, jsonLd } from '@/lib/site';

const ENGINES = [
  {
    time: '06:15',
    tag: '晨間引擎',
    title: '國際台股連動日報',
    desc: '開盤前整合美股四大指數、費半、台積電 ADR、美債殖利率、匯率與 BDI 航運指數，推演今日台股的連動方向。',
    points: ['美股收盤與費半連動', 'ADR 溢價與夜盤訊號', '總經與匯率風險提示'],
  },
  {
    time: '16:00',
    tag: '盤後引擎',
    title: '盤後個股量化監控',
    desc: '收盤後待三大法人籌碼公布，以趨勢、動能、量能、外資籌碼四個維度計算量化信心度，輸出 BUY / HOLD 訊號。',
    points: ['MA20 / MA50 趨勢', 'RSI 與 MACD 動能', '量比與外資買賣超'],
  },
];

const STEPS = [
  ['01', '開始免費試用', `${PLAN.trialDays} 天內完整使用所有功能`],
  ['02', '每天自動收到情報', '06:15 日報、16:00 盤後訊號，不用盯盤'],
  ['03', '隨時問 AI 情報專家', `每月 ${PLAN.monthlyCalls} 次個股與盤勢問答`],
];

export default function Home() {
  const latest = getAllPosts().slice(0, 3);
  const orgLd = {
    '@context': 'https://schema.org',
    '@type': 'WebSite',
    name: SITE_NAME,
    url: SITE_URL,
    description: SITE_DESCRIPTION,
    inLanguage: 'zh-Hant-TW',
  };

  return (
    <main>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jsonLd(orgLd) }} />

      {/* Hero */}
      <section className="grid-bg relative overflow-hidden border-b border-white/5">
        <div className="absolute left-1/2 top-0 h-96 w-[48rem] -translate-x-1/2 rounded-full bg-emerald-500/10 blur-3xl" aria-hidden />
        <div className="relative mx-auto max-w-6xl px-6 py-24 text-center sm:py-32">
          <p className="inline-flex items-center gap-2 rounded-full border border-emerald-400/30 bg-emerald-400/10 px-4 py-1 text-sm text-emerald-300">
            <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-400" /> Phase 5.2.3 量化引擎運行中
          </p>
          <h1 className="mt-6 text-4xl font-extrabold leading-tight tracking-tight text-white sm:text-6xl">
            每天兩次，<span className="bg-gradient-to-r from-emerald-300 to-cyan-300 bg-clip-text text-transparent">AI 替你看完台股</span>
          </h1>
          <p className="mx-auto mt-6 max-w-2xl text-lg text-slate-400">
            開盤前的國際連動日報，收盤後的個股量化訊號。用數據取代情緒，把盯盤時間還給你。
          </p>
          <div className="mt-10 flex flex-col items-center justify-center gap-4 sm:flex-row">
            <a href={CAPAFY_URL} target="_blank" rel="noopener" className="w-full rounded-xl bg-emerald-500 px-8 py-4 text-lg font-bold text-slate-950 transition hover:bg-emerald-400 sm:w-auto">
              {PLAN.trialDays} 天免費試用
            </a>
            <Link href="#sandbox" className="w-full rounded-xl border border-white/15 px-8 py-4 text-lg font-semibold text-white transition hover:border-emerald-400 sm:w-auto">
              先玩 AI 診股沙盒
            </Link>
          </div>
          <p className="mt-4 text-sm text-slate-500">
            每月 {PLAN.monthlyCalls} 次調用・US${PLAN.priceUsd}/月・隨時取消
          </p>
        </div>
      </section>

      {/* 雙引擎 */}
      <section id="engines" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-20">
        <h2 className="text-center text-3xl font-bold text-white sm:text-4xl">雙引擎，盤前盤後全覆蓋</h2>
        <p className="mt-3 text-center text-slate-400">交易日自動執行，結果直接推送到你的手機</p>
        <div className="mt-12 grid gap-6 md:grid-cols-2">
          {ENGINES.map((e) => (
            <article key={e.time} className="rounded-2xl border border-white/10 bg-slate-900/50 p-8 transition hover:border-emerald-400/40">
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold uppercase tracking-wider text-emerald-400">{e.tag}</span>
                <span className="font-mono text-4xl font-bold text-white">{e.time}</span>
              </div>
              <h3 className="mt-6 text-2xl font-bold text-white">{e.title}</h3>
              <p className="mt-3 leading-relaxed text-slate-400">{e.desc}</p>
              <ul className="mt-6 flex flex-wrap gap-2">
                {e.points.map((p) => (
                  <li key={p} className="rounded-full bg-slate-800 px-3 py-1 text-sm text-slate-300">{p}</li>
                ))}
              </ul>
            </article>
          ))}
        </div>
      </section>

      {/* 沙盒 + 訂閱 */}
      <section id="sandbox" className="scroll-mt-20 border-y border-white/5 bg-slate-900/30">
        <div className="mx-auto grid max-w-6xl gap-10 px-6 py-20 lg:grid-cols-5">
          <div className="lg:col-span-3">
            <h2 className="text-3xl font-bold text-white">免費體驗 AI 診股沙盒</h2>
            <p className="mt-3 text-slate-400">輸入代號，看看量化引擎怎麼拆解一檔股票。完整點位與信心度保留給會員。</p>
            <div className="mt-8">
              <Sandbox />
            </div>
          </div>
          <div className="lg:col-span-2">
            <SubscribeCard />
          </div>
        </div>
      </section>

      {/* 三步驟 */}
      <section className="mx-auto max-w-6xl px-6 py-20">
        <h2 className="text-center text-3xl font-bold text-white">三步驟開始</h2>
        <div className="mt-12 grid gap-6 md:grid-cols-3">
          {STEPS.map(([n, t, d]) => (
            <div key={n} className="rounded-2xl border border-white/10 p-6">
              <span className="font-mono text-sm text-emerald-400">{n}</span>
              <h3 className="mt-2 text-xl font-semibold text-white">{t}</h3>
              <p className="mt-2 text-slate-400">{d}</p>
            </div>
          ))}
        </div>
      </section>

      {/* 最新文章 */}
      {latest.length > 0 && (
        <section className="mx-auto max-w-6xl px-6 pb-20">
          <div className="flex items-baseline justify-between">
            <h2 className="text-2xl font-bold text-white">最新盤後復盤</h2>
            <Link href="/blog" className="text-sm text-emerald-400 hover:text-emerald-300">全部文章 →</Link>
          </div>
          <div className="mt-6 grid gap-4 md:grid-cols-3">
            {latest.map((p) => (
              <Link key={p.slug} href={`/blog/${p.slug}`} className="rounded-xl border border-white/10 p-5 transition hover:border-emerald-400/40">
                <time className="text-xs text-slate-500">{p.date}</time>
                <h3 className="mt-2 font-semibold text-white">{p.title}</h3>
                <p className="mt-2 line-clamp-2 text-sm text-slate-400">{p.description}</p>
              </Link>
            ))}
          </div>
        </section>
      )}
    </main>
  );
}
