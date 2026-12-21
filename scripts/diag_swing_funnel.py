#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
診斷用（不推送、不寫 Supabase）：全市場海選為什麼通過這麼少。

1. 今日漏斗：每個條件單獨刷掉幾檔、依序漏斗、「只拿掉這一關會多幾檔」（leave-one-out）
2. 近 20 個交易日技術層每日通過數（基本面用今日財報）
3. 放寬情境：今日通過數 + 2019 起全市場技術層回測（基本面為今日財報，有前視偏誤；籌碼無歷史）
"""
import copy
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import risk_rules as rr  # noqa: E402
import SniperHunter_Core as sniper  # noqa: E402
import swing_filter as sf  # noqa: E402
from swing_backtest import simulate  # noqa: E402

OUT = Path('diag_out')
OUT.mkdir(exist_ok=True)
START = '2018-01-01'
BT_FROM = pd.Timestamp('2019-01-01')

BASE = sf.load_config()
RULES = rr.load_rules()
MAX_PRICE_AFFORD = RULES.per_position_budget / RULES.lot_size


def scen(**kw):
    cfg = copy.deepcopy(BASE)
    for path, v in kw.items():
        sec, key = path.split('__')
        cfg[sec][key] = v
    return cfg


SCENARIOS = {
    '現行': scen(),
    '回檔改10~45%': scen(low_base__max_drawdown_from_high=-0.10),
    '回檔改15~50%': scen(low_base__max_drawdown_from_high=-0.15, low_base__min_drawdown_from_high=-0.50),
    '不要求站上季線': scen(low_base__require_close_above_ma60=False),
    'ATR改2.0%': scen(volatility__min_atr_pct=0.020),
    '均量改1000張': scen(volatility__min_avg_volume_lots=1000),
    '均量改500張': scen(volatility__min_avg_volume_lots=500),
    '取消FCF>0': scen(fundamental__require_positive_fcf=False),
    'PE改25': scen(fundamental__max_pe=25),
    'ROE改12%': scen(fundamental__min_roe=0.12),
    'ROE改10%': scen(fundamental__min_roe=0.10),
    '籌碼買超天數改2天': scen(chip__min_positive_days=2),
    '籌碼只看合計買超': scen(chip__min_positive_days=None),
    '組合A(回檔15%+ATR2%+均量1000)': scen(low_base__max_drawdown_from_high=-0.15,
                                    volatility__min_atr_pct=0.020, volatility__min_avg_volume_lots=1000),
    '組合B(A+取消FCF+PE25)': scen(low_base__max_drawdown_from_high=-0.15, volatility__min_atr_pct=0.020,
                              volatility__min_avg_volume_lots=1000, fundamental__require_positive_fcf=False,
                              fundamental__max_pe=25),
    '組合C(B+ROE12%+籌碼2天)': scen(low_base__max_drawdown_from_high=-0.15, volatility__min_atr_pct=0.020,
                               volatility__min_avg_volume_lots=1000, fundamental__require_positive_fcf=False,
                               fundamental__max_pe=25, fundamental__min_roe=0.12, chip__min_positive_days=2),
}


def fund_ok(f, fc):
    if f is None:
        return False
    subs = []
    miss = False if fc.get('missing_policy') == 'fail' else None
    if fc.get('min_roe') is not None:
        subs.append(miss if f.get('roe') is None else f['roe'] >= fc['min_roe'])
    if fc.get('require_positive_fcf'):
        subs.append(miss if f.get('fcf') is None else f['fcf'] > 0)
    for k in ('pe', 'pb'):
        lim = fc.get(f'max_{k}')
        if lim is not None:
            subs.append(miss if f.get(k) is None else 0 < f[k] <= lim)
    return False not in subs


def chip_ok(series, cc):
    if not cc.get('lookback_days'):
        return True
    if series is None:
        return cc.get('missing_policy', 'warn') != 'fail'
    ok = True
    if cc.get('min_net_lots') is not None:
        ok &= sum(series) > cc['min_net_lots']
    if cc.get('min_positive_days') is not None:
        ok &= sum(1 for x in series if x > 0) >= cc['min_positive_days']
    return bool(ok)


def tech_conds(out, close, cfg):
    lb, vol = cfg['low_base'], cfg['volatility']
    c = {}
    dd = out['drawdown_from_high']
    c['回檔不足(離高點<20%)'] = dd <= lb['max_drawdown_from_high'] if lb.get('max_drawdown_from_high') is not None else True
    c['回檔太深(>45%)'] = dd >= lb['min_drawdown_from_high'] if lb.get('min_drawdown_from_high') is not None else True
    c['跌破季線'] = close >= out['ma60'] if lb.get('require_close_above_ma60') else True
    v = lb.get('ignition_min_vol_ratio')
    c['未點火(月線下且量比<1.2)'] = ((close >= out['ma20']) | (out['vol_ratio'] >= v)) if v is not None else True
    c['ATR<2.5%(牛皮)'] = out['atr_pct'] >= vol['min_atr_pct'] if vol.get('min_atr_pct') is not None else True
    c['5日均量<2000張'] = out['avg_volume_lots'] >= vol['min_avg_volume_lots'] if vol.get('min_avg_volume_lots') is not None else True
    c['股價不在15~500'] = (close >= (vol.get('min_price') or 0)) & (close <= (vol.get('max_price') or 1e9))
    c['買不起一張(>每檔預算)'] = close <= MAX_PRICE_AFFORD
    return c


def download_all(tickers):
    data = {}
    syms = [t['yf_symbol'] for t in tickers]
    for i in range(0, len(syms), 100):
        batch = syms[i:i + 100]
        for attempt in range(3):
            try:
                df = yf.download(batch, start=START, auto_adjust=True, group_by='ticker',
                                 threads=True, progress=False)
                break
            except Exception as e:
                print(f'download retry {attempt}: {e}')
                time.sleep(10)
        for s in batch:
            try:
                h = df[s].dropna(subset=['Close'])
                h = h[h['Volume'] > 0]
                if len(h) >= 120:
                    data[s] = h
            except Exception:
                pass
        print(f'下載 {min(i + 100, len(syms))}/{len(syms)}，有效 {len(data)}')
        time.sleep(2)
    return data


def main():
    tickers = sniper.get_all_tw_tickers()
    print(f'全市場 {len(tickers)} 檔')
    hist = download_all(tickers)
    code_of = {t['yf_symbol']: t['code'] for t in tickers}
    name_of = {t['yf_symbol']: t['name'] for t in tickers}
    last_day = max(h.index.max() for h in hist.values())
    print('最新交易日', last_day.date())

    # --- 今日技術層（與 production 相同：只用近一年日線）
    frames_1y, frames_full = {}, {}
    for s, h in hist.items():
        if h.index.max() != last_day:
            continue
        h1 = h[h.index > last_day - pd.Timedelta(days=365)]
        if len(h1) < 120:
            continue
        frames_1y[s] = (h1, {k: sf.compute_technical_frame(h1, cfg) for k, cfg in SCENARIOS.items()})
    print('今日有完整資料', len(frames_1y))

    # 基本面：抓「流動性大致夠」的股票（均量>=300 張、價 10~600），覆蓋各情境需要的範圍
    need = [s for s, (h1, fr) in frames_1y.items()
            if fr['現行']['avg_volume_lots'].iloc[-1] >= 300 and 10 <= h1['Close'].iloc[-1] <= 600]
    print('抓基本面', len(need))

    def getf(s):
        for attempt in range(3):
            try:
                return s, sf.fetch_fundamentals(yf.Ticker(s))
            except Exception as e:
                time.sleep(5)
        return s, None
    with ThreadPoolExecutor(6) as ex:
        funds = dict(ex.map(getf, need))
    print('基本面完成', sum(1 for v in funds.values() if v and v.get('roe') is not None), '有 ROE')

    chips = sf.ChipHistory(days=int(BASE['chip']['lookback_days']))
    chip_series = {s: chips.daily_net(code_of[s], BASE['chip']['investors']) for s in frames_1y}

    # --- 1. 今日逐條件統計（現行門檻）
    rows = []
    for s, (h1, fr) in frames_1y.items():
        out = fr['現行']
        close = h1['Close']
        conds = {k: bool(v.iloc[-1]) if hasattr(v, 'iloc') else True
                 for k, v in tech_conds(out, close, BASE).items()}
        f = funds.get(s)
        fc = BASE['fundamental']
        conds['ROE<15%或無資料'] = bool(f and f.get('roe') is not None and f['roe'] >= fc['min_roe'])
        conds['FCF<=0或無資料'] = bool(f and f.get('fcf') is not None and f['fcf'] > 0)
        conds['PE>20/虧損/無資料'] = bool(f and f.get('pe') is not None and 0 < f['pe'] <= fc['max_pe'])
        conds['法人籌碼未轉強'] = chip_ok(chip_series[s], BASE['chip'])
        rows.append({'symbol': s, 'code': code_of[s], 'name': name_of[s], 'close': float(close.iloc[-1]),
                     'drawdown': float(out['drawdown_from_high'].iloc[-1]),
                     'atr_pct': float(out['atr_pct'].iloc[-1]), 'avg_lots': float(out['avg_volume_lots'].iloc[-1]),
                     'roe': f and f.get('roe'), 'fcf': f and f.get('fcf'), 'pe': f and f.get('pe'),
                     'chip': None if chip_series[s] is None else sum(chip_series[s]),
                     **{f'ok:{k}': v for k, v in conds.items()}})
    df = pd.DataFrame(rows)
    df.to_csv(OUT / 'today_conditions.csv', index=False, encoding='utf-8-sig')
    okcols = [c for c in df.columns if c.startswith('ok:')]
    allok = df[okcols].all(axis=1)
    n = len(df)
    md = [f'# 海選漏斗診斷（{last_day.date()}，有效 {n} 檔，每檔預算上限 {MAX_PRICE_AFFORD:.0f} 元/股）', '',
          f'現行門檻今日全部通過：**{int(allok.sum())} 檔** ' + '、'.join(df.loc[allok, 'name'] + '(' + df.loc[allok, 'code'] + ')'), '',
          '## 1. 各條件（單獨看）刷掉幾檔 ／ 只拿掉這一關會變成幾檔通過', '',
          '| 條件 | 單獨刷掉 | 刷掉比例 | 只拿掉這關→通過數 |', '|---|---|---|---|']
    for c in okcols:
        others = [o for o in okcols if o != c]
        md.append(f"| {c[3:]} | {int((~df[c]).sum())} | {(~df[c]).mean():.0%} | {int(df[others].all(axis=1).sum())} |")
    md += ['', '## 2. 依序漏斗（production 順序）', '', '| 關卡 | 剩下 |', '|---|---|', f'| 起點 | {n} |']
    alive = pd.Series(True, index=df.index)
    for c in okcols:
        alive &= df[c]
        md.append(f'| {c[3:]} | {int(alive.sum())} |')

    # 「差一關」名單
    miss1 = df[df[okcols].sum(axis=1) == len(okcols) - 1].copy()
    miss1['卡在'] = miss1[okcols].apply(lambda r: [c[3:] for c in okcols if not r[c]][0], axis=1)
    md += ['', f'## 3. 只差一關的股票（{len(miss1)} 檔）', '',
           miss1[['code', 'name', 'close', 'drawdown', 'atr_pct', 'avg_lots', 'roe', 'fcf', 'pe', 'chip', '卡在']]
           .round(3).to_markdown(index=False)]

    # --- 4. 情境：今日通過數 + 近 20 交易日技術層×今日基本面
    days = sorted({d for h1, _ in frames_1y.values() for d in h1.index})[-20:]
    md += ['', '## 4. 放寬情境：今日通過數、近 20 交易日平均每日通過數', '',
           '| 情境 | 今日技術層 | 今日+基本面 | 今日+基本面+籌碼(=推送) | 近20日平均(技術+基本面，不含籌碼) |', '|---|---|---|---|---|']
    scen_today = {}
    for k, cfg in SCENARIOS.items():
        t_ok, f_ok_, all_ = [], [], []
        daily = pd.Series(0, index=days)
        for s, (h1, fr) in frames_1y.items():
            out = fr[k]
            close = h1['Close']
            tech = (out['low_base_ok'] & out['volatility_ok'] & (close <= MAX_PRICE_AFFORD))
            fo = fund_ok(funds.get(s), cfg['fundamental'])
            if tech.iloc[-1]:
                t_ok.append(s)
                if fo:
                    f_ok_.append(s)
                    if chip_ok(chip_series[s], cfg['chip']):
                        all_.append(s)
            if fo:
                daily = daily.add(tech.reindex(days).fillna(False).astype(int), fill_value=0)
        scen_today[k] = all_
        md.append(f'| {k} | {len(t_ok)} | {len(f_ok_)} | **{len(all_)}** | {daily.mean():.1f} |')
    md += ['', '各情境今日推送名單：', '']
    for k, lst in scen_today.items():
        md.append(f"- {k}：" + ('、'.join(f'{name_of[s]}({code_of[s]})' for s in lst[:30]) or '（無）'))

    # --- 5. 回測：全市場、2019 起，技術層 × 今日基本面（前視），出場 -8%/+15%/回檔7%
    md += ['', '## 5. 回測（2019 起全市場，技術層＋今日基本面；籌碼無歷史未納入）', '',
           '| 情境 | 筆數 | 每月平均訊號 | 勝率 | 平均報酬 | 中位數 | 獲利因子 | 最大單筆虧損 | ≥+30% 筆數 |', '|---|---|---|---|---|---|---|---|---|']
    months = None
    for k, cfg in SCENARIOS.items():
        trades = []
        for s, h in hist.items():
            if s not in funds or not fund_ok(funds.get(s), cfg['fundamental']):
                continue
            out = sf.compute_technical_frame(h, cfg)
            sig = out['low_base_ok'] & out['volatility_ok'] & (h['Close'] <= MAX_PRICE_AFFORD) & (h.index >= BT_FROM)
            trades += simulate(h, sig, code_of[s], k)
        t = pd.DataFrame(trades)
        if t.empty:
            md.append(f'| {k} | 0 | | | | | | | |')
            continue
        r = t['ret']
        months = months or ((last_day - BT_FROM).days / 30.4)
        pf = r[r > 0].sum() / -r[r <= 0].sum() if (r <= 0).any() else float('inf')
        md.append(f"| {k} | {len(t)} | {len(t) / months:.1f} | {(r > 0).mean():.0%} | {r.mean():+.2%} | {r.median():+.2%} | {pf:.2f} | {r.min():+.1%} | {int((r >= 0.3).sum())} |")
        t.to_csv(OUT / f'trades_{k}.csv', index=False, encoding='utf-8-sig')
    md += ['', '註：回測用今日財報篩基本面（前視偏誤）、只含目前仍上市股（存活者偏誤）；籌碼條件沒有歷史 T86 未納入，實際推送數會比技術+基本面再少。']
    text = '\n'.join(md)
    (OUT / 'summary.md').write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
