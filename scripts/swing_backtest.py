#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 波段濾網簡易回測

比較三種進場規則，出場規則完全相同（模擬「硬停損 + 移動停利」紀律）：
  A 原版        ：Phase 4 技術分數 >= 50%（stock_monitor 的 BUY 門檻）
  B 原版+濾網   ：A 且通過 SniperHunter 技術層（低基期/點火 + 股性）
  C SniperHunter：只用 SniperHunter 技術層
另外把 C 再套「目前」的 ROE/FCF/PE（C+基本面），僅供參考：基本面用的是今天的財報，
有前視偏誤；籌碼濾網沒有歷史 T86 可回測，不在此回測內。

出場（沿用 SniperHunter 風控參數）：
  - 硬停損：盤中低點觸及進場價 -8%（跳空跌破則以開盤價成交）
  - 移動停利：收盤曾達進場價 +15% 後啟動，收盤自最高收盤回落 7% → 隔日開盤出
  - 最長持有 120 個交易日
成本：手續費 0.1425% × 2 + 證交稅 0.3% ≈ 0.585%

用法：python scripts/swing_backtest.py [--start 2019-01-01] [--codes 2330,2317] [--out backtest_out]
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import swing_filter  # noqa: E402

UNIVERSE = [
    # 權值 / 電子
    '2330', '2317', '2454', '2308', '2303', '2382', '2357', '2379', '3034', '3008',
    '2345', '4938', '2395', '3231', '2356', '2377', '2376', '3017', '3443', '2449',
    '2408', '2344', '3711', '3037', '8046', '2368', '6669', '2327', '3045', '2412',
    # 傳產 / 金融 / 航運
    '1301', '1303', '2002', '1101', '1216', '2912', '2207', '2105', '9910', '1476',
    '2881', '2882', '2891', '2886', '2884', '5871', '2603', '2609', '2615', '2637',
]

COST = 0.001425 * 2 + 0.003
STOP_LOSS = 0.08
TRAIL_TRIGGER = 0.15
TRAIL = 0.07
MAX_HOLD = 120


def phase4_score(h: pd.DataFrame) -> pd.Series:
    """stock_monitor.calculate_confidence_phase4 的向量化版本（收盤後資料）。"""
    c = h['Close']
    ma20, ma50 = c.rolling(20).mean(), c.rolling(50).mean()
    d = c.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rsi = 100 - 100 / (1 + gain / loss)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    diff = macd - macd.ewm(span=9, adjust=False).mean()
    cross = (diff > 0) & (diff.shift(1) <= 0)
    golden = cross | cross.shift(1, fill_value=False) | cross.shift(2, fill_value=False)
    vol_ratio = h['Volume'] / h['Volume'].shift(1).rolling(20).mean()
    score = ((c > ma20) * 20 + (ma20 > ma50) * 20 + rsi.between(40, 65) * 20
             + golden * 25 + (vol_ratio > 1.2) * 15)
    return score / 100


def simulate(h: pd.DataFrame, signal: pd.Series, code: str, rule: str) -> list:
    """一檔一次只持有一筆；訊號日收盤後決定，隔日開盤進場。"""
    o, hi, lo, c = (h[k].to_numpy() for k in ('Open', 'High', 'Low', 'Close'))
    sig = signal.to_numpy()
    dates = h.index
    trades, i, n = [], 0, len(h)
    while i < n - 1:
        if not sig[i]:
            i += 1
            continue
        e = i + 1
        entry = o[e]
        stop = entry * (1 - STOP_LOSS)
        peak = entry
        exit_px = reason = None
        j = e
        pending = None
        while j < n:
            if pending:  # 前一日收盤觸發，今天開盤出
                exit_px, reason = o[j], pending
                break
            if lo[j] <= stop:
                exit_px, reason = min(o[j], stop), '停損'
                break
            peak = max(peak, c[j])
            if peak >= entry * (1 + TRAIL_TRIGGER) and c[j] <= peak * (1 - TRAIL):
                pending = '移動停利'
            elif j - e + 1 >= MAX_HOLD:
                pending = '到期'
            j += 1
        if exit_px is None:
            j = n - 1
            exit_px, reason = c[j], '未平倉'
        ret = exit_px / entry - 1 - COST
        trades.append({'rule': rule, 'code': code, 'entry_date': dates[e].date(), 'exit_date': dates[j].date(),
                       'entry': round(entry, 2), 'exit': round(exit_px, 2), 'ret': ret,
                       'days': j - e, 'reason': reason})
        i = j + 1
    return trades


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for rule, g in df.groupby('rule', sort=False):
        r = g['ret']
        wins, losses = r[r > 0].sum(), -r[r <= 0].sum()
        rows.append({
            '規則': rule, '筆數': len(g), '勝率': f"{(r > 0).mean():.1%}",
            '平均報酬': f"{r.mean():+.2%}", '中位數': f"{r.median():+.2%}",
            '獲利因子': f"{wins / losses:.2f}" if losses > 0 else '∞',
            '最大單筆虧損': f"{r.min():+.1%}", '最大單筆獲利': f"{r.max():+.1%}",
            '≥+30%大波段': int((r >= 0.30).sum()),
            '停損出場比例': f"{(g['reason'] == '停損').mean():.0%}",
            '平均持有天數': f"{g['days'].mean():.0f}",
        })
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2019-01-01')
    ap.add_argument('--codes', default='')
    ap.add_argument('--out', default='backtest_out')
    ap.add_argument('--config', default=None)
    args = ap.parse_args()

    cfg = swing_filter.load_config(args.config)
    codes = [c.strip() for c in args.codes.split(',') if c.strip()] or UNIVERSE
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    import yfinance as yf
    all_trades, fund_rows = [], []
    for code in codes:
        h = None
        for suffix in ('.TW', '.TWO'):
            t = yf.Ticker(code + suffix)
            try:
                h = t.history(start=args.start, auto_adjust=True).dropna(subset=['Close'])
            except Exception as e:
                print(f"⚠️ {code}{suffix}: {e}")
                h = None
            if h is not None and len(h) > 300:
                break
        if h is None or len(h) <= 300:
            print(f"⚠️ {code} 資料不足，略過")
            continue
        h = h[h['Volume'] > 0]
        tech = swing_filter.compute_technical_frame(h, cfg)
        base = phase4_score(h) >= 0.5
        swing = tech['low_base_ok'] & tech['volatility_ok']
        # 前 260 天是指標暖機期（Phase 4 與 52 週高點都需要），各規則都從同一天開始
        warm = pd.Series(np.arange(len(h)) >= 260, index=h.index)
        all_trades += simulate(h, base & warm, code, 'A 原版')
        all_trades += simulate(h, base & swing & warm, code, 'B 原版+濾網')
        all_trades += simulate(h, swing & warm, code, 'C SniperHunter')

        f = swing_filter.fetch_fundamentals(t)
        chk = swing_filter.evaluate(code, h, cfg, f, None)['checks']
        f_ok = next(c['ok'] for c in chk if c['name'] == '基本面') is not False
        fund_rows.append({'code': code, **f, 'pass': f_ok})
        if f_ok:
            all_trades += simulate(h, swing & warm, code, 'C+基本面(前視)')
        print(f"✅ {code}: {len(h)} 天, 基本面 {'通過' if f_ok else '未過'} (ROE={f['roe']}, FCF={f['fcf']})")

    trades = pd.DataFrame(all_trades)
    if trades.empty:
        print('❌ 沒有任何交易，請檢查資料來源')
        sys.exit(1)
    trades.to_csv(out / 'trades.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame(fund_rows).to_csv(out / 'fundamentals.csv', index=False, encoding='utf-8-sig')

    summary = summarize(trades)
    yearly = trades.assign(year=pd.to_datetime(trades['entry_date']).dt.year).pivot_table(
        index='year', columns='rule', values='ret', aggfunc='mean').map(lambda x: f"{x:+.2%}")

    md = [f"# 波段濾網回測（{args.start} 起，{trades['code'].nunique()} 檔）", '',
          f"出場：硬停損 -{STOP_LOSS:.0%}、獲利 +{TRAIL_TRIGGER:.0%} 後啟動移動停利（最高收盤回落 {TRAIL:.0%}）、最長 {MAX_HOLD} 天；成本 {COST:.3%}", '',
          summary.to_markdown(index=False), '', '## 各年平均單筆報酬', '', yearly.to_markdown(), '',
          '註：C+基本面 用今日財報篩選，有前視偏誤，只當參考；籌碼條件無歷史資料未納入回測。']
    text = '\n'.join(md)
    (out / 'summary.md').write_text(text, encoding='utf-8')
    print('\n' + text)


if __name__ == '__main__':
    main()
