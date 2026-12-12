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
