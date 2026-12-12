'use client';

import { useState } from 'react';
import { CAPAFY_URL } from '@/lib/site';

type Result =
  | { mode: 'demo' }
  | { mode: 'live'; found: false; code: string }
  | {
      mode: 'live';
      found: true;
      locked: boolean;
      code: string;
      name: string | null;
      signal: string | null;
      dataDate: string | null;
      rsi: number | null;
      macd: string | null;
      volRatio: number | null;
      foreignNetBuy: number | null;
      chipRating: string | null;
      confidenceBand: string | null;
    };

const QUICK = ['2330', '2454', '2317', '2308', '3711'];
const STEPS = ['讀取最新收盤資料', '計算 RSI / MACD 動能', '比對量能與 20 日均量', '彙整外資籌碼', '產生量化信心度'];

function fmt(v: number | null | undefined, digits = 2) {
  return v == null ? '—' : v.toLocaleString('zh-TW', { maximumFractionDigits: digits });
}

function Locked() {
  return (
    <span className="inline-flex items-center gap-1 rounded bg-amber-400/10 px-2 py-0.5 text-amber-300">
      🔒 會員限定
    </span>
  );
}

export default function Sandbox() {
  const [code, setCode] = useState('');
  const [step, setStep] = useState(-1);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');

  async function diagnose(target: string) {
    const c = target.trim();
    setCode(c);
    setError('');
    setResult(null);
    if (!/^[0-9A-Za-z]{4,6}$/.test(c)) {
      setError('請輸入 4~6 碼台股代號，例如 2330');
      return;
    }
    // 掃描動畫與 API 同時進行
    const anim = (async () => {
      for (let i = 0; i < STEPS.length; i++) {
        setStep(i);
        await new Promise((r) => setTimeout(r, 380));
      }
    })();
    try {
      const [res] = await Promise.all([fetch(`/api/sandbox?code=${encodeURIComponent(c)}`), anim]);
      const data = await res.json();
      if (!res.ok) setError(data.error || '查詢失敗');
      else setResult(data);
    } catch {
      setResult({ mode: 'demo' });
    } finally {
      setStep(-1);
    }
  }

  return (
    <div className="rounded-2xl border border-white/10 bg-slate-900/60 p-6 shadow-2xl shadow-emerald-500/5 backdrop-blur">
      <form
        className="flex flex-col gap-3 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault();
          diagnose(code);
        }}
      >
        <input
          value={code}
          onChange={(e) => setCode(e.target.value)}
          inputMode="numeric"
          placeholder="輸入股票代號，例如 2330"
          aria-label="股票代號"
          className="flex-1 rounded-lg border border-white/10 bg-slate-950 px-4 py-3 font-mono text-lg text-white outline-none placeholder:text-slate-500 focus:border-emerald-400"
        />
        <button
          type="submit"
          disabled={step >= 0}
          className="rounded-lg bg-emerald-500 px-6 py-3 font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-60"
        >
          {step >= 0 ? '分析中…' : 'AI 診股'}
        </button>
      </form>

      <div className="mt-3 flex flex-wrap gap-2 text-sm">
        {QUICK.map((q) => (
          <button
            key={q}
            type="button"
            onClick={() => diagnose(q)}
            disabled={step >= 0}
            className="rounded-full border border-white/10 px-3 py-1 font-mono text-slate-300 hover:border-emerald-400 hover:text-emerald-300"
          >
            {q}
          </button>
        ))}
      </div>

      <div className="mt-6 min-h-48" aria-live="polite">
        {error && <p className="text-rose-400">{error}</p>}

        {step >= 0 && (
          <ol className="space-y-2 font-mono text-sm">
            {STEPS.map((s, i) => (
              <li key={s} className={i < step ? 'text-emerald-400' : i === step ? 'text-white' : 'text-slate-600'}>
                {i < step ? '✓' : i === step ? '›' : '·'} {s}
              </li>
            ))}
          </ol>
        )}

        {result?.mode === 'demo' && (
          <div className="space-y-3 text-slate-300">
            <p className="inline-block rounded bg-slate-800 px-2 py-0.5 text-xs text-slate-400">示範模式・資料庫未連線</p>
            <p>
              沙盒會依序檢查 <b className="text-white">趨勢（MA20 / MA50）</b>、<b className="text-white">動能（RSI、MACD）</b>、
              <b className="text-white">量能比</b> 與 <b className="text-white">外資籌碼</b>，輸出 BUY / HOLD 訊號。
            </p>
            <p>
              量化信心度、進場價、+15% 目標價與 -5% 停損價：<Locked />
            </p>
          </div>
        )}

        {result?.mode === 'live' && !result.found && (
          <p className="text-slate-300">
            <span className="font-mono text-white">{result.code}</span> 目前不在每日追蹤清單。訂閱後可用 AI 情報專家隨時查詢任一檔個股。
          </p>
        )}

        {result?.mode === 'live' && result.found && (
          <div>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-xl font-bold text-white">
                <span className="font-mono">{result.code}</span> {result.name}
              </h3>
              <span className="text-xs text-slate-500">資料日期 {result.dataDate ?? '—'}</span>
            </div>
            <dl className="mt-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
              {[
                ['訊號', <span key="s" className={result.signal === 'BUY' ? 'text-emerald-400' : 'text-slate-200'}>{result.signal ?? '—'}</span>],
                ['RSI(14)', fmt(result.rsi, 1)],
                ['MACD', result.macd ?? '—'],
                ['量比', fmt(result.volRatio)],
                ['外資買賣超', result.foreignNetBuy == null ? '—' : `${fmt(result.foreignNetBuy, 0)} 張`],
                ['籌碼評級', result.chipRating ?? '—'],
                ['量化信心度', result.locked ? <Locked key="c" /> : result.confidenceBand ?? '—'],
                ['進場價', <Locked key="p" />],
                ['目標 / 停損', <Locked key="t" />],
              ].map(([k, v]) => (
                <div key={String(k)} className="rounded-lg bg-slate-950/70 p-3">
                  <dt className="text-xs text-slate-500">{k}</dt>
                  <dd className="mt-1 font-medium text-slate-100">{v}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}

        {result && (
          <a
            href={CAPAFY_URL}
            target="_blank"
            rel="noopener"
            className="mt-6 inline-flex items-center gap-2 text-sm font-semibold text-amber-300 hover:text-amber-200"
          >
            解鎖完整點位與信心度：3 天免費試用 →
          </a>
        )}
      </div>
    </div>
  );
}
