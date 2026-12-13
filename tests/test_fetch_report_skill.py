# -*- coding: utf-8 -*-
"""Capafy skill fetch_report 測試：查無股票的清楚訊息與正常輸出（mock query，不需網路）"""

import importlib.util
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parent.parent
          / 'skills' / 'enlightened-taiwan-stock' / 'scripts' / 'fetch_report.py')
spec = importlib.util.spec_from_file_location('fetch_report', SCRIPT)
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)

SIGNALS = [
    {'stock_code': '2330', 'stock_name': '台積電', 'signal': 'BUY', 'confidence': 0.72,
     'price': 1085.0, 'ma20': 1050.12, 'ma50': 1010.5, 'rsi': 61.2, 'macd_status': '金叉',
     'vol_ratio': 1.35, 'foreign_net_buy': 1234, 'chip_rating': 'A',
     'target_price': 1247.75, 'stop_loss': 1030.75, 'data_date': '2026-12-11',
     'updated_at': '2026-12-11T16:00:00'},
    {'stock_code': '2317', 'stock_name': '鴻海', 'signal': 'HOLD', 'confidence': 0.41,
     'price': 210.5, 'ma20': 205.0, 'ma50': 198.0, 'rsi': 48.0, 'macd_status': '死叉',
     'vol_ratio': 0.9, 'foreign_net_buy': None, 'chip_rating': None,
     'target_price': None, 'stop_loss': None, 'data_date': '2026-12-11',
     'updated_at': '2026-12-11T16:00:00'},
]


def fake_query_factory(rows):
    def fake_query(table, params):
        assert table == 'stock_monitor_signals'
        if params.get('select') == 'stock_code':
            return [{'stock_code': r['stock_code']} for r in rows]
        code = params.get('stock_code', '').removeprefix('eq.')
        return [r for r in rows if not code or r['stock_code'] == code]
    return fake_query


def test_unknown_symbol_explains_not_monitored(monkeypatch, capsys):
    monkeypatch.setattr(fr, 'query', fake_query_factory(SIGNALS))
    rc = fr.main(['--mode', 'signals', '--symbol', '3368'])
    out = capsys.readouterr().out
    assert rc == 0
    assert '查無 3368 的監控訊號' in out
    assert '不在開明體系監控清單' in out
    assert '2330' in out and '2317' in out
    assert '資料服務暫時無法取得' not in out


def test_known_symbol_outputs_signal(monkeypatch, capsys):
    monkeypatch.setattr(fr, 'query', fake_query_factory(SIGNALS))
    rc = fr.main(['--mode', 'signals', '--symbol', '2330'])
    out = capsys.readouterr().out
    assert rc == 0
    assert '2330' in out and '台積電' in out and 'BUY' in out


def test_macro_no_data_is_not_error(monkeypatch, capsys):
    monkeypatch.setattr(fr, 'query', lambda table, params: [])
    rc = fr.main(['--mode', 'macro'])
    out = capsys.readouterr().out
    assert rc == 0
    assert '尚未產出' in out
