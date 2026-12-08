#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - 波段進場濾網（Phase 2）

四道量化濾網，全部通過才算「可列入波段觀察」：
  1. 低基期   ：52 週位置偏低、離年線不遠，且已站上月線（開始轉強）
  2. 基本面   ：ROE 夠高、自由現金流為正
  3. 籌碼轉強 ：近 N 日外資＋投信合計買超，且多數日子是買超（TWSE T86）
  4. 排除牛皮 ：近 N 日平均日內振幅與成交金額要夠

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
    'low_base': {
        'max_52w_position': 0.5,
        'max_close_to_ma240': 1.15,
        'require_close_above_ma20': True,
    },
    'fundamental': {
        'min_roe': 0.12,
        'require_positive_fcf': True,
        'missing_policy': 'warn',
    },
    'chip': {
        'lookback_days': 5,
        'investors': ['foreign', 'trust'],
        'min_net_lots': 0,
        'min_positive_days': 3,
        'missing_policy': 'warn',
    },
    'volatility': {
        'lookback_days': 20,
        'min_avg_range_pct': 0.02,
        'min_avg_turnover_twd': 50_000_000,
    },
    'gate_buy_signal': True,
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
# 技術面：低基期 + 排除牛皮（向量化，回測共用）
# ---------------------------------------------------------------------------

def compute_technical_frame(hist: pd.DataFrame, cfg: Dict) -> pd.DataFrame:
    """
    hist 需有 Open/High/Low/Close/Volume 欄位（yfinance 格式）。
    回傳每一天的指標與 low_base_ok / volatility_ok 布林欄位。
    指標暖機期不足（例如上市未滿一年）的日子，對應條件為 False。
    """
    lb, vol = cfg['low_base'], cfg['volatility']
    close = hist['Close']
    out = pd.DataFrame(index=hist.index)

    high_252 = hist['High'].rolling(252, min_periods=240).max()
    low_252 = hist['Low'].rolling(252, min_periods=240).min()
    span = (high_252 - low_252).where(lambda s: s > 0)
    out['pos_52w'] = (close - low_252) / span
    out['ma20'] = close.rolling(20).mean()
    out['ma240'] = close.rolling(240).mean()
    out['close_to_ma240'] = close / out['ma240']

    n = int(vol.get('lookback_days') or 20)
    prev_close = close.shift(1)
    out['avg_range_pct'] = ((hist['High'] - hist['Low']) / prev_close).rolling(n).mean()
    out['avg_turnover'] = (close * hist['Volume']).rolling(n).mean()

    ok = pd.Series(True, index=hist.index)
    if lb.get('max_52w_position') is not None:
        ok &= out['pos_52w'] <= lb['max_52w_position']
    if lb.get('max_close_to_ma240') is not None:
        ok &= out['close_to_ma240'] <= lb['max_close_to_ma240']
    if lb.get('require_close_above_ma20'):
        ok &= close > out['ma20']
    out['low_base_ok'] = ok.fillna(False).astype(bool)

    ok = pd.Series(True, index=hist.index)
    if vol.get('min_avg_range_pct') is not None:
        ok &= out['avg_range_pct'] >= vol['min_avg_range_pct']
    if vol.get('min_avg_turnover_twd') is not None:
        ok &= out['avg_turnover'] >= vol['min_avg_turnover_twd']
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
    roe = fcf = None
    source = []
    try:
        info = ticker.info or {}
        roe = info.get('returnOnEquity')
        fcf = info.get('freeCashflow')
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

    # 1. 低基期
    if pd.isna(last['pos_52w']) or pd.isna(last['ma240']):
        checks.append({'name': '低基期', 'ok': False, 'detail': '上市未滿一年，無法判斷基期'})
    else:
        detail = (f"52週位置{last['pos_52w']:.0%}、離年線{last['close_to_ma240'] - 1:+.0%}"
                  f"、{'站上' if hist['Close'].iloc[-1] > last['ma20'] else '跌破'}月線")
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
                parts.append(f"ROE {roe:.1%}")
        if fc.get('require_positive_fcf'):
            if fcf is None:
                subs.append(missing)
                parts.append('FCF無資料')
            else:
                subs.append(fcf > 0)
                parts.append(f"FCF {fcf / 1e8:+,.0f}億")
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
                           'detail': f"{who}近{len(chip_series)}日 {total:+,}張、買超{pos_days}天"})

    # 4. 排除牛皮
    if pd.isna(last['avg_range_pct']):
        checks.append({'name': '振幅', 'ok': False, 'detail': '資料不足'})
    else:
        checks.append({'name': '振幅', 'ok': bool(last['volatility_ok']),
                       'detail': f"日均振幅{last['avg_range_pct']:.1%}、日均成交{last['avg_turnover'] / 1e8:.1f}億"})

    passed = all(c['ok'] is not False for c in checks)
    marks = ' '.join(f"{c['name']}{'✓' if c['ok'] else ('?' if c['ok'] is None else '✗')}" for c in checks)
    return {'passed': passed, 'checks': checks, 'summary': marks}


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
            h = t.history(period=period, auto_adjust=False).dropna(subset=['Close'])
            if not h.empty:
                return t, h
        except Exception as e:
            print(f"⚠️ {stock_code}{suffix} 日線抓取失敗: {e}")
    return None, None
