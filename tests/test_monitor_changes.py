# -*- coding: utf-8 -*-
"""與上次相比、股價日期標示、BDI 空值處理（mock，不需網路）"""

import json
import sys
import types

from test_monitor_expansion import monitor
import market_data_fetcher


def _r(code, signal, conf):
    return {'code': code, 'name': f'N{code}', 'signal': signal, 'confidence': conf, 'price': 10.0}


def _p(signal, conf):
    return {'signal': signal, 'confidence': conf, 'updated_at': '2026-12-24T01:14:00+00:00'}


def test_change_lines():
    results = [_r('1', 'BUY', .55), _r('2', 'HOLD', .47), _r('3', 'BUY', .85), _r('4', 'BUY', .6)]
    prev = {'1': _p('HOLD', .35), '2': _p('BUY', .64), '3': _p('BUY', .93)}
    text = '\n'.join(monitor.build_change_lines(results, prev))
    assert '上次 12/24 09:14' in text
    assert '新進 BUY：1 N1\n' in text      # 4 沒有上一輪資料，不算新進
    assert '掉出 BUY：2 N2' in text
    assert text.index('↑ 1') < text.index('↓ 2') < text.index('↓ 3')
    assert '93% → 85%' in text


def test_change_lines_unchanged_and_unavailable():
    assert '沒有變動' in monitor.build_change_lines([_r('1', 'BUY', .55)], {'1': _p('BUY', .55)})[1]
    assert '無法取得' in monitor.build_change_lines([_r('1', 'BUY', .55)], {})[0]


def test_price_date_line():
    f = monitor.build_price_date_line
    assert '前一交易日收盤（2026-12-23）' in f(['2026-12-23'] * 3, '2026-12-24')
    assert f(['2026-12-24'], '2026-12-24') == '股價日期：2026-12-24'
    assert '1/2 支' in f(['2026-12-23', '2026-12-24'], '2026-12-24')


def test_summary_worst_case_within_limit():
    results = [_r(str(1000 + i), 'BUY', .9) for i in range(52)]
    prev = {r['code']: _p('HOLD', .1) for r in results}
    msg = monitor.build_telegram_summary(
        results, 52, change_lines=monitor.build_change_lines(results, prev),
        price_date_line='股價日期：2026-12-24')
    assert len(msg) <= 4096
    assert msg.index('與上次相比') < msg.index('🟢 BUY 訊號')


def test_save_nan_becomes_null(monkeypatch):
    sent = {}

    def post(url, headers, json, timeout):
        sent.update(json)
        return types.SimpleNamespace(status_code=201)
    monkeypatch.setattr(monitor, 'SUPABASE_URL', 'https://x.supabase.co')
    monkeypatch.setattr(monitor, 'SUPABASE_ANON_KEY', 'k')
    monkeypatch.setattr(monitor.requests, 'post', post, raising=False)
    assert monitor.save_to_supabase({'stock_code': '2603', 'bdi_index': float('nan'), 'price': 258.0})
    assert sent == {'stock_code': '2603', 'bdi_index': None, 'price': 258.0}
    json.dumps(sent, allow_nan=False)


def test_bdi_skips_nan_bar(monkeypatch):
    import pytest
    pd = pytest.importorskip('pandas')
    hist = pd.DataFrame({'Close': [14.0, 15.0, float('nan')]})
    fake = types.SimpleNamespace(Ticker=lambda s: types.SimpleNamespace(history=lambda period: hist))
    monkeypatch.setitem(sys.modules, 'yfinance', fake)
    bdi = market_data_fetcher.BDIFetcher._get_bdi_via_yfinance()
    assert bdi['value'] == 1500.0
    assert round(bdi['change_percent'], 2) == 7.14
