# -*- coding: utf-8 -*-
"""行銷內容工廠測試：付費牆脫敏、Telegram 分段、文章格式"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import marketing_content_engine as mce  # noqa: E402

SIGNALS = [
    {'stock_code': '2330', 'stock_name': '台積電', 'signal': 'BUY', 'confidence': 0.7234,
     'price': 1085.0, 'ma20': 1050.12, 'ma50': 1010.5, 'rsi': 61.2, 'macd_status': '金叉',
     'vol_ratio': 1.35, 'data_date': '2026-12-11', 'target_price': 1247.75, 'stop_loss': 1030.75},
    {'stock_code': '2454', 'stock_name': '聯發科', 'signal': 'HOLD', 'confidence': 0.41,
     'price': 1320.0, 'rsi': 48.0, 'data_date': '2026-12-11', 'target_price': None, 'stop_loss': None},
    {'stock_code': '2317', 'stock_name': '鴻海', 'signal': 'BUY', 'confidence': 0.55,
     'price': 210.5, 'data_date': '2026-12-10', 'target_price': 242.08, 'stop_loss': 199.98},
]


def test_redact_hides_latest_buy_fields():
    latest = mce.latest_trading_date(SIGNALS)
    assert latest == '2026-12-11'
    rows, hidden = mce.redact_signals(SIGNALS, latest)
    tsmc = rows[0]
    for f in mce.PAYWALL_FIELDS:
        assert f not in tsmc
    assert 'paywall' in tsmc
    assert {1085.0, 0.7234, 1247.75, 1030.75} <= set(hidden)
    # HOLD 與舊日期 BUY 保留價格，但不放目標/停損
    assert rows[1]['price'] == 1320.0 and 'target_price' not in rows[1]
    assert rows[2]['price'] == 210.5 and 'stop_loss' not in rows[2]


def test_scrub_replaces_leaked_numbers_only():
    _, hidden = mce.redact_signals(SIGNALS, '2026-12-11')
    text = '台積電進場 1,085.00 元，信心度 72.3%，目標 1247.75，RSI 61.2，聯發科 1320。'
    out, n = mce.scrub_hidden_numbers(text, hidden)
    assert '1,085.00' not in out and '72.3%' not in out and '1247.75' not in out
    assert 'RSI 61.2' in out and '1320' in out
    assert n == 3


def test_code_blocks_split_and_escape():
    text = '\n'.join(['<a&b>' + 'x' * 100] * 100)
    blocks = mce.code_blocks(text, limit=1000)
    assert len(blocks) > 1
    assert all(b.startswith('<code>') and b.endswith('</code>') for b in blocks)
    assert '&lt;a&amp;b&gt;' in blocks[0]
    msgs = mce.pack_messages(['<b>標題</b>'] + blocks, limit=2000)
    assert all(len(m) <= 2000 for m in msgs)
    assert all(m.count('<code>') == m.count('</code>') for m in msgs)


def test_build_article_format():
    data = {'title': '12/11 台股量化復盤', 'description': '說明', 'keywords': ['台股', 'AI 選股'],
            'body_markdown': '# 不要的 H1\n\n## 重點\n內文',
            'faq': [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]}
    md = mce.build_article('2026-12-11', data, {'total': 3, 'buy': 1})
    assert md.startswith('---\ntitle: "12/11 台股量化復盤"')
    assert 'slug: "2026-12-11-tw-stock-quant-review"' in md
    assert '# 不要的 H1' not in md
    assert '## 常見問題 Q&A' in md and '### Q3：問題3' in md
    assert mce.DISCLAIMER in md


def test_parse_json_reply_with_fence():
    assert mce.parse_json_reply('```json\n{"a": 1}\n```') == {'a': 1}


def test_foreign_net_buy_renamed_with_unit():
    rows, _ = mce.redact_signals([{'stock_code': '2412', 'signal': 'HOLD', 'foreign_net_buy': 2700,
                                   'data_date': '2026-12-11'}], '2026-12-11')
    assert rows[0]['foreign_net_buy_lots'] == 2700 and 'foreign_net_buy' not in rows[0]


def test_faq_in_body_is_removed():
    body = '## 重點\n內文\n\n---\n\n## 常見問題\n\n### Q1：重複\nA：重複\n\n---\n'
    assert mce.strip_faq_section(body) == '## 重點\n內文'
    body2 = '## 重點\n內文\n\n### FAQ\n問\n\n## 市場觀察\n結論'
    assert mce.strip_faq_section(body2) == '## 重點\n內文\n\n## 市場觀察\n結論'
    data = {'title': 't', 'description': 'd', 'keywords': [], 'body_markdown': body,
            'faq': [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]}
    md = mce.build_article('2026-12-11', data, {'total': 1, 'buy': 0})
    assert md.count('### Q1') == 1 and '重複' not in md


# ── 12-11 實際出錯的資料（聯電價格被寫成慧洋-KY 的、淨額算錯）────────────────
REAL = [
    {'stock_code': '2412', 'stock_name': '中華電', 'signal': 'BUY', 'confidence': 0.55, 'price': 130.5,
     'ma20': 128.0, 'ma50': 127.0, 'rsi': 62.79, 'macd_status': 'Golden Cross', 'vol_ratio': 0.3,
     'foreign_net_buy': 2700, 'chip_rating': '強勢', 'data_date': '2026-12-11',
     'target_price': 150.08, 'stop_loss': 123.98},
    {'stock_code': '2303', 'stock_name': '聯電', 'signal': 'HOLD', 'confidence': 0.37, 'price': 83.4,
     'ma20': 89.89, 'ma50': 110.8, 'rsi': 37.28, 'macd_status': 'Bullish', 'vol_ratio': 0.5,
     'foreign_net_buy': 12512, 'chip_rating': '極度強勢', 'data_date': '2026-12-11'},
    {'stock_code': '2637', 'stock_name': '慧洋-KY', 'signal': 'HOLD', 'confidence': 0.47, 'price': 89.4,
     'ma20': 90.22, 'ma50': 95.69, 'rsi': 43.79, 'macd_status': 'Bullish', 'vol_ratio': 1.41,
     'foreign_net_buy': 197, 'chip_rating': '略為看好', 'data_date': '2026-12-11'},
    {'stock_code': '2330', 'stock_name': '台積電', 'signal': 'HOLD', 'confidence': 0.1, 'price': 2010,
     'ma20': 2161.02, 'ma50': 2200, 'rsi': 34.88, 'macd_status': 'Dead Cross', 'vol_ratio': 0.8,
     'foreign_net_buy': -4967, 'chip_rating': '弱勢', 'data_date': '2026-12-11'},
    {'stock_code': '2317', 'stock_name': '鴻海', 'signal': 'HOLD', 'confidence': 0.1, 'price': 206,
     'ma20': 217.9, 'ma50': 220, 'rsi': 38.05, 'macd_status': 'Dead Cross', 'vol_ratio': 0.9,
     'foreign_net_buy': -5075, 'chip_rating': '極度弱勢', 'data_date': '2026-12-11'},
    {'stock_code': '4938', 'stock_name': '和碩', 'signal': 'HOLD', 'confidence': 0.22, 'price': 80.1,
     'ma20': 83.31, 'ma50': 85, 'rsi': 39.22, 'macd_status': 'Bullish', 'vol_ratio': 0.7,
     'foreign_net_buy': -1026, 'chip_rating': '弱勢', 'data_date': '2026-12-11'},
]


def _real_rows():
    return mce.redact_signals(REAL, '2026-12-11')[0]


def test_rsi_zone():
    assert mce.rsi_zone(62.79) == '中性偏多'
    assert mce.rsi_zone(70) == '超買' and mce.rsi_zone(30) == '超賣' and mce.rsi_zone(43.79) == '中性偏弱'


def test_foreign_totals_precomputed():
    t = mce.foreign_totals(_real_rows())
    assert t == {'buy': 15409, 'sell': 11068, 'net': 4341, 'buy_count': 3, 'sell_count': 3}


def test_evening_input_is_one_line_per_stock_and_locked():
    rows = _real_rows()
    text = mce.build_evening_input('2026-12-11', rows, {'total': 6, 'buy': 1}, mce.foreign_totals(rows))
    lines = [l for l in text.splitlines() if l.startswith('- ') and '(' in l]
    assert len(lines) == 6
    cht = next(l for l in lines if '中華電' in l)
    assert '130.5' not in cht and '0.55' not in cht and mce.LOCK in cht and 'MA20' not in cht
    umc = next(l for l in lines if '聯電' in l)
    assert '收盤價 83.4 元' in umc and 'RSI 37.28（中性偏弱）' in umc and '+12,512 張' in umc
    assert '籌碼評級 極度強勢' in umc
    assert '淨額 +4,341 張' in text


def test_check_numbers_catches_real_mistakes():
    rows = _real_rows()
    totals = mce.foreign_totals(rows)
    article = ('---\ntitle: "x"\n---\n\n'
               '- **價位**：聯電 89.4元，距離 MA20（89.89元）\n'
               '- **淨額**：買超約+3,341張\n'
               '聯電外資買超 12,512 張，股價 83.4 元。\n'
               '外資合計買超 15,409 張、淨額 +4,341 張。\n'
               '1 張 = 1000 股\n')
    issues = mce.check_numbers(article, rows, totals)
    assert any('89.4' in i and '張冠李戴' in i for i in issues)
    assert any('3,341' in i and '不在原始資料' in i for i in issues)
    assert len(issues) == 2


def test_run_evening_rewrites_when_too_long(tmp_path, monkeypatch):
    monkeypatch.setattr(mce, 'BLOG_DIR', tmp_path)
    monkeypatch.setattr(mce, 'ROOT', tmp_path)
    monkeypatch.setattr(mce, 'fetch_signals', lambda: REAL)
    monkeypatch.setattr(mce, 'today_tw', lambda: mce.date(2026, 12, 12))
    monkeypatch.setenv('DRY_RUN', '1')
    faq = [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]
    calls = []

    def fake_llm(system, user, temperature=0.7):
        calls.append(user)
        assert '130.5' not in user and '0.55' not in user          # 付費數字不送 LLM
        body = '## 重點\n' + ('聯電收盤 83.4 元。' * (400 if len(calls) == 1 else 100))
        return {'title': 't', 'description': 'd', 'keywords': ['台股'], 'body_markdown': body, 'faq': faq}

    monkeypatch.setattr(mce, 'call_llm', fake_llm)
    assert mce.run_evening() == 0
    assert len(calls) == 2 and '太長了' in calls[1]
    md = (tmp_path / '2026-12-11-tw-stock-quant-review.md').read_text(encoding='utf-8')
    assert md.count('聯電收盤') == 100
