#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 波段進場濾網（Phase 2）

四層量化漏斗，全部通過才算「可列入波段觀察」（預設門檻沿用 SniperHunter_Core.py）：
  1. 低基期   ：距 52 週高點回檔 20%~45%、站穩季線，且站上月線或量比 >= 1.2（點火）
  2. 基本面   ：ROE >= 15%、自由現金流 > 0、PE <= 20
  3. 籌碼轉強 ：近 N 日外資＋投信合計買超，且多數日子是買超（TWSE T86，僅上市股）
  4. 股性     ：ATR% >= 2.5%（排除牛皮）、5 日均量 >= 2000 張、股價 15~500 元

門檻全部放在 config/swing_filter.json，任何一項設 null 即停用。
技術面（1、4）用向量化計算，回測腳本 swing_backtest.py 直接共用同一份邏輯。
"""

import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import requests

TW_TZ = timezone(timedelta(hours=8))
CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'swing_filter.json'

DEFAULT_CONFIG = {
    # 預設值與 SniperHunter_Core.py 原本寫死的門檻一致
    'low_base': {
        'min_drawdown_from_high': -0.45,
        'max_drawdown_from_high': -0.20,
        'require_close_above_ma60': True,
        'ignition_min_vol_ratio': 1.2,
        'max_52w_position': None,
        'max_close_to_ma240': None,
    },
    'fundamental': {
        'min_roe': 0.15,
        'require_positive_fcf': True,
        'max_pe': 20,
        'max_pb': None,
        'missing_policy': 'fail',
    },
    'chip': {
        'lookback_days': 5,
        'investors': ['foreign', 'trust'],
        'min_net_lots': 0,
        'min_positive_days': 3,
        'missing_policy': 'warn',
    },
    'volatility': {
        'atr_days': 20,
        'min_atr_pct': 0.025,
        'volume_days': 5,
        'min_avg_volume_lots': 2000,
        'min_price': 15,
        'max_price': 500,
    },
    'gate_buy_signal': False,
}


def load_config(path: Optional[Path] = None) -> Dict:
    """讀設定檔並與預設值合併；以 _ 開頭的鍵是說明文字，略過。"""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    path = Path(path) if path else CONFIG_PATH
    try:
        with open(path, 'r', encoding='utf-8') as f:
            user = json.load(f)
    except FileNotFoundError:
        print(f"⚠️ 找不到 {path}，波段濾網使用預設門檻")
        return cfg
    for key, val in user.items():
        if key.startswith('_'):
            continue
        if isinstance(val, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update({k: v for k, v in val.items() if not k.startswith('_')})
        else:
            cfg[key] = val
    return cfg


# ---------------------------------------------------------------------------
# 技術面：低基期 + 點火 + 排除牛皮/流動性（向量化，回測共用）
# ---------------------------------------------------------------------------

def compute_technical_frame(hist: pd.DataFrame, cfg: Dict) -> pd.DataFrame:
    """
    hist 需有 High/Low/Close/Volume 欄位（yfinance 格式）。
    回傳每一天的指標與 low_base_ok / volatility_ok 布林欄位。
    52 週高低點至少要 120 個交易日才算（與 SniperHunter 原本的 len>=120 一致）。
    """
    lb, vol = cfg['low_base'], cfg['volatility']
    close, high, low, volume = hist['Close'], hist['High'], hist['Low'], hist['Volume']
    out = pd.DataFrame(index=hist.index)

    high_52w = high.rolling(252, min_periods=120).max()
    low_52w = low.rolling(252, min_periods=120).min()
    out['drawdown_from_high'] = close / high_52w - 1
    out['pos_52w'] = (close - low_52w) / (high_52w - low_52w).where(lambda x: x > 0)
    out['ma20'] = close.rolling(20).mean()
    out['ma60'] = close.rolling(60).mean()
    out['ma240'] = close.rolling(240).mean()
    out['close_to_ma240'] = close / out['ma240']
    out['vol_ratio'] = volume / volume.rolling(20).mean()

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    out['atr_pct'] = tr.rolling(int(vol.get('atr_days') or 20)).mean() / close
    out['avg_volume_lots'] = volume.rolling(int(vol.get('volume_days') or 5)).mean() / 1000

    def cond(val, fn):
        return fn(val) if val is not None else True

    ok = pd.Series(True, index=hist.index)
    ok &= cond(lb.get('min_drawdown_from_high'), lambda v: out['drawdown_from_high'] >= v)
    ok &= cond(lb.get('max_drawdown_from_high'), lambda v: out['drawdown_from_high'] <= v)
    ok &= cond(lb.get('max_52w_position'), lambda v: out['pos_52w'] <= v)
    ok &= cond(lb.get('max_close_to_ma240'), lambda v: out['close_to_ma240'] <= v)
    if lb.get('require_close_above_ma60'):
        ok &= close >= out['ma60']
    # 點火：站上月線，或量能放大到 20 日均量的 N 倍
    ok &= cond(lb.get('ignition_min_vol_ratio'),
               lambda v: (close >= out['ma20']) | (out['vol_ratio'] >= v))
    out['low_base_ok'] = ok.fillna(False).astype(bool)

    ok = pd.Series(True, index=hist.index)
    ok &= cond(vol.get('min_atr_pct'), lambda v: out['atr_pct'] >= v)
    ok &= cond(vol.get('min_avg_volume_lots'), lambda v: out['avg_volume_lots'] >= v)
    ok &= cond(vol.get('min_price'), lambda v: close >= v)
    ok &= cond(vol.get('max_price'), lambda v: close <= v)
    out['volatility_ok'] = ok.fillna(False).astype(bool)
    return out


# ---------------------------------------------------------------------------
# 基本面：ROE + 自由現金流（yfinance）
# ---------------------------------------------------------------------------

def _first_row(df: Optional[pd.DataFrame], names: List[str]) -> Optional[float]:
    if df is None or df.empty:
        return None
    for name in names:
        if name in df.index:
            s = df.loc[name].dropna()
            if not s.empty:
                return float(s.iloc[0])  # yfinance 財報欄位由新到舊
    return None


def fetch_fundamentals(ticker) -> Dict:
    """
    ticker 為 yfinance.Ticker。
    回傳 {'roe': float|None, 'fcf': float|None, 'source': str}。
    先用 info 的現成數字，缺的再由年報自己算。
    """
    roe = fcf = pe = pb = None
    source = []
    try:
        info = ticker.info or {}
        roe = info.get('returnOnEquity')
        fcf = info.get('freeCashflow')
        pe = info.get('trailingPE')
        pb = info.get('priceToBook')
        if roe is not None or fcf is not None:
            source.append('info')
    except Exception as e:
        print(f"⚠️ 基本面 info 抓取失敗: {e}")

    if roe is None:
        try:
            ni = _first_row(ticker.financials, ['Net Income', 'Net Income Common Stockholders'])
            eq = _first_row(ticker.balance_sheet, ['Stockholders Equity', 'Common Stock Equity',
                                                   'Total Equity Gross Minority Interest'])
            if ni is not None and eq:
                roe = ni / eq
                source.append('年報計算ROE')
        except Exception as e:
            print(f"⚠️ ROE 年報計算失敗: {e}")

    if fcf is None:
        try:
            cf = ticker.cashflow
            fcf = _first_row(cf, ['Free Cash Flow'])
            if fcf is None:
                ocf = _first_row(cf, ['Operating Cash Flow'])
                capex = _first_row(cf, ['Capital Expenditure'])
                if ocf is not None and capex is not None:
                    fcf = ocf + capex  # capex 為負數
            if fcf is not None:
                source.append('年報計算FCF')
        except Exception as e:
            print(f"⚠️ FCF 年報計算失敗: {e}")

    return {
        'roe': float(roe) if roe is not None else None,
        'fcf': float(fcf) if fcf is not None else None,
        'pe': float(pe) if pe is not None else None,
        'pb': float(pb) if pb is not None else None,
        'source': '+'.join(source) or '無',
    }


# ---------------------------------------------------------------------------
# 籌碼：近 N 日三大法人買賣超（TWSE T86，整張表按日期快取）
# ---------------------------------------------------------------------------

class ChipHistory:
    """抓最近 N 個有資料的交易日 T86，提供每檔股票的逐日法人買賣超（張）。"""

    FIELD_PREFIX = {
        'foreign': ['外陸資買賣超股數', '外資買賣超'],
        'trust': ['投信買賣超股數'],
        'dealer': ['自營商買賣超股數'],
    }
    HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

    def __init__(self, days: int = 5, max_calendar_back: int = 20):
        self.days = days
        self.max_calendar_back = max_calendar_back
        self.tables: List[Dict] = []  # [{'date': 'YYYYMMDD', 'rows': {code: {foreign, trust, dealer}}}]
        self._loaded = False

    @staticmethod
    def _find_idx(fields, prefixes):
        for p in prefixes:
            for i, f in enumerate(fields):
                if f.strip().startswith(p):
                    return i
        return None

    @staticmethod
    def _to_lots(v) -> int:
        try:
            return int(str(v).replace(',', '').strip()) // 1000
        except ValueError:
            return 0

    def load(self) -> bool:
        if self._loaded:
            return bool(self.tables)
        self._loaded = True
        now = datetime.now(TW_TZ)
        for back in range(self.max_calendar_back):
            if len(self.tables) >= self.days:
                break
            d = now - timedelta(days=back)
            if d.weekday() >= 5:
                continue
            date_str = d.strftime('%Y%m%d')
            try:
                resp = requests.get(
                    'https://www.twse.com.tw/rwd/zh/fund/T86',
                    params={'response': 'json', 'date': date_str, 'selectType': 'ALLBUT0999'},
                    headers=self.HEADERS, timeout=15,
                )
                data = resp.json() if resp.status_code == 200 else {}
            except Exception as e:
                print(f"⚠️ T86 {date_str} 抓取失敗: {e}")
                data = {}
            time.sleep(1.5)  # TWSE 對連續請求很敏感
            rows, fields = data.get('data'), data.get('fields')
            if not rows or not fields:
                continue
            idx = {k: self._find_idx(fields, p) for k, p in self.FIELD_PREFIX.items()}
            if idx['foreign'] is None:
                print(f"⚠️ T86 欄位格式改變: {fields}")
                break
            table = {}
            for r in rows:
                code = str(r[0]).strip()
                table[code] = {k: (self._to_lots(r[i]) if i is not None else 0) for k, i in idx.items()}
            self.tables.append({'date': date_str, 'rows': table})
        if self.tables:
            dates = ', '.join(t['date'] for t in self.tables)
            print(f"✅ 波段濾網籌碼：取得 {len(self.tables)} 個交易日 T86（{dates}）")
        return bool(self.tables)

    def daily_net(self, stock_code: str, investors: List[str]) -> Optional[List[int]]:
        """回傳由新到舊的逐日合計買賣超（張）；該股不在 T86（例如上櫃股）則回 None。"""
        if not self.load():
            return None
        series = []
        for t in self.tables:
            row = t['rows'].get(stock_code)
            if row is None:
                return None
            series.append(sum(row.get(inv, 0) for inv in investors))
        return series


# ---------------------------------------------------------------------------
# 綜合判斷
# ---------------------------------------------------------------------------

def _policy_result(policy: str) -> Optional[bool]:
    """缺資料時：warn → None（放行但標註）；fail → False。"""
    return False if policy == 'fail' else None


def evaluate(stock_code: str, hist: pd.DataFrame, cfg: Dict,
             fundamentals: Optional[Dict] = None,
             chip_series: Optional[List[int]] = None) -> Dict:
    """
    回傳 {'passed': bool, 'checks': [{'name', 'ok', 'detail'}], 'summary': str}
    ok 為 True/False，或 None（資料缺、依 missing_policy=warn 放行）。
    """
    checks = []
    tech = compute_technical_frame(hist, cfg)
    last = tech.iloc[-1]

    # 1. 低基期 + 點火
    if pd.isna(last['drawdown_from_high']) or pd.isna(last['ma60']):
        checks.append({'name': '低基期', 'ok': False, 'detail': '日線不足 120 天，無法判斷基期'})
    else:
        c = hist['Close'].iloc[-1]
        lb = cfg['low_base']
        dd_lo, dd_hi = lb.get('min_drawdown_from_high'), lb.get('max_drawdown_from_high')
        dd_thr = (f"（門檻 {dd_hi:+.0%}~{dd_lo:+.0%}）"
                  if dd_lo is not None and dd_hi is not None else '')
        ign = lb.get('ignition_min_vol_ratio')
        ign_thr = f"（點火門檻 ≥{ign} 或站上月線）" if ign is not None else ''
        detail = (f"距52週高點{last['drawdown_from_high']:+.1%}{dd_thr}、"
                  f"{'站上' if c >= last['ma60'] else '跌破'}季線、"
                  f"{'站上' if c >= last['ma20'] else '跌破'}月線、量比{last['vol_ratio']:.1f}{ign_thr}")
        checks.append({'name': '低基期', 'ok': bool(last['low_base_ok']), 'detail': detail})

    # 2. 基本面
    fc = cfg['fundamental']
    if fundamentals is not None:
        roe, fcf = fundamentals.get('roe'), fundamentals.get('fcf')
        missing = _policy_result(fc.get('missing_policy', 'warn'))
        parts, subs = [], []
        if fc.get('min_roe') is not None:
            if roe is None:
                subs.append(missing)
                parts.append('ROE無資料')
            else:
                subs.append(roe >= fc['min_roe'])
                parts.append(f"ROE {roe:.1%}（門檻 ≥{fc['min_roe']:.0%}）")
        if fc.get('require_positive_fcf'):
            if fcf is None:
                subs.append(missing)
                parts.append('FCF無資料')
            else:
                subs.append(fcf > 0)
                parts.append(f"FCF {fcf / 1e8:+,.1f}億（門檻 >0）")
        for key, label in (('pe', 'PE'), ('pb', 'PB')):
            limit = fc.get(f'max_{key}')
            if limit is None:
                continue
            v = fundamentals.get(key)
            if v is None:
                subs.append(missing)
                parts.append(f'{label}無資料')
            else:
                subs.append(0 < v <= limit)  # 虧損（PE<=0）也不收
                parts.append(f"{label} {v:.1f}（門檻 ≤{limit:g}）")
        ok = False if False in subs else (None if None in subs else True)
        checks.append({'name': '基本面', 'ok': ok, 'detail': '、'.join(parts) or '未啟用'})

    # 3. 籌碼
    cc = cfg['chip']
    if cc.get('lookback_days'):
        if chip_series is None:
            checks.append({'name': '籌碼', 'ok': _policy_result(cc.get('missing_policy', 'warn')),
                           'detail': '無法人資料（上櫃股或 T86 抓不到）'})
        else:
            total = sum(chip_series)
            pos_days = sum(1 for x in chip_series if x > 0)
            ok = True
            if cc.get('min_net_lots') is not None:
                ok &= total > cc['min_net_lots']
            if cc.get('min_positive_days') is not None:
                ok &= pos_days >= cc['min_positive_days']
            who = '+'.join({'foreign': '外資', 'trust': '投信', 'dealer': '自營'}[i] for i in cc['investors'])
            checks.append({'name': '籌碼', 'ok': bool(ok),
                           'detail': f"{who}近{len(chip_series)}日 {total:+,}張"
                                     f"（門檻 >{cc.get('min_net_lots')}張）、"
                                     f"買超{pos_days}天（門檻 ≥{cc.get('min_positive_days')}天）"})

    # 4. 排除牛皮 / 流動性 / 價格帶
    if pd.isna(last['atr_pct']):
        checks.append({'name': '股性', 'ok': False, 'detail': '資料不足'})
    else:
        vol = cfg['volatility']
        checks.append({'name': '股性', 'ok': bool(last['volatility_ok']),
                       'detail': f"ATR {last['atr_pct']:.1%}（門檻 ≥{(vol.get('min_atr_pct') or 0):.1%}）、"
                                 f"5日均量{last['avg_volume_lots']:,.0f}張"
                                 f"（門檻 ≥{vol.get('min_avg_volume_lots')}張）、"
                                 f"股價{hist['Close'].iloc[-1]:.1f}"
                                 f"（門檻 {vol.get('min_price')}~{vol.get('max_price')}）"})

    passed = all(c['ok'] is not False for c in checks)
    marks = ' '.join(f"{c['name']}{'✓' if c['ok'] else ('?' if c['ok'] is None else '✗')}" for c in checks)
    return {'passed': passed, 'checks': checks, 'summary': marks}


def near_miss_failed_check(result: Dict) -> Optional[Dict]:
    """四層恰好一層失敗（其餘通過，含缺資料放行的 None）時回傳失敗那層，否則 None。

    四層全過（passed）與差兩層以上都回 None；失敗原因是資料缺失
    （detail 含「無資料」/「不足」）也回 None——那是資料缺口，
    不是「差一點」，列出來只會誤導。
    """
    checks = result.get('checks') or []
    failed = [c for c in checks if c.get('ok') is False]
    if len(checks) != 4 or len(failed) != 1:
        return None
    detail = failed[0].get('detail') or ''
    if ('無資料' in detail or '不足' in detail) and '門檻' not in detail:
        return None
    return failed[0]


def format_block(result: Dict) -> str:
    """Telegram 用的波段濾網區塊（純文字）。"""
    head = '✅ 通過' if result['passed'] else '❌ 未通過'
    lines = [f"🧭 波段濾網: {head}"]
    for c in result['checks']:
        mark = '✓' if c['ok'] else ('?' if c['ok'] is None else '✗')
        lines.append(f" {mark} {c['name']}: {c['detail']}")
    return '\n'.join(lines) + '\n'


def fetch_history(stock_code: str, period: str = '2y'):
    """抓日線；上市抓不到時改試上櫃（.TWO）。回傳 (ticker, hist) 或 (None, None)。"""
    import yfinance as yf
    for suffix in ('.TW', '.TWO'):
        try:
            t = yf.Ticker(f"{stock_code}{suffix}")
            h = t.history(period=period).dropna(subset=['Close'])
            if not h.empty:
                return t, h
        except Exception as e:
            print(f"⚠️ {stock_code}{suffix} 日線抓取失敗: {e}")
    return None, None
