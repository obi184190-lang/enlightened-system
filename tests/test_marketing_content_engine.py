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


# ── 12-12 12:23 文章實際出現的合規問題 ────────────────────────────────
ADVICE_SENTENCES = [
    '中華電(2412)獨家發出BUY訊號，成為唯一進場機會；',
    '信心度0.37偏低，建議等待更強的技術確認。',
    '建議投資人優先關注中華電的買訊發展，對權值股則採取防守策略。',
    '科技權值股普遍陷入弱勢格局，需謹慎評估。',
]
SECTOR_SENTENCES = [
    '反映外資對傳統電信與海運的偏好，對科技權值股的減碼態度明顯。',
    '籌碼評級「極度強勢」，顯示機構看好後市。',
    '籌碼評級達「強勢」等級，顯示大戶積極布局。',
]


def test_advice_detected_and_neutralized_but_disclaimer_kept():
    text = '\n'.join(ADVICE_SENTENCES) + '\n> ⚠️ 免責聲明：' + mce.DISCLAIMER
    assert len(mce.find_advice(text)) >= 4
    out, replaced = mce.neutralize_advice(text)
    assert mce.find_advice(out.replace(mce.DISCLAIMER, '')) == []
    assert '進場機會' not in out and '建議投資人' not in out and '採取防守策略' not in out
    assert mce.DISCLAIMER in out                   # 「不構成任何投資建議」不能被改掉
    assert len(replaced) >= 5


def test_sector_claims_detected_neutral_text_not():
    for s in SECTOR_SENTENCES:
        assert mce.find_sector_claims(s), s
    assert mce.find_sector_claims('聯電外資買超 12,512 張，籌碼評級「極度強勢」。') == []


def test_revision_reasons():
    ok = {'title': 't', 'description': 'd', 'body_markdown': '聯電收盤 83.4 元。', 'faq': []}
    assert mce.revision_reasons(ok) == []
    bad = dict(ok, body_markdown='x' * 2000 + ADVICE_SENTENCES[0] + SECTOR_SENTENCES[0])
    r = '\n'.join(mce.revision_reasons(bad))
    assert '太長' in r and '進場機會' in r and '偏好' in r


def test_notice_always_lists_four_checks():
    ok = mce.build_evening_notice('t', 'web/x.md', {'buy': 1}, 1400, False, 0, [], [], [])
    text = '\n'.join(ok)
    for key in ('🔒 付費牆', '📏 字數', '🔢 數字比對：✅', '⚖️ 合規用語：✅'):
        assert key in text
    assert '字數超標' not in text

    bad = '\n'.join(mce.build_evening_notice('t', 'web/x.md', {'buy': 1}, 2021, True, 2,
                                             ['89.4 元 不是 2303 的數據'], ['進場機會'], ['海運的偏好']))
    assert '字數超標' in bad and '已精簡重寫仍超過' in bad and '2,021' in bad
    assert '1 處待人工確認' in bad and '89.4 元' in bad
    assert '⚖️ 合規用語：⚠️' in bad and '已自動改寫 1 處' in bad and '海運的偏好' in bad
    assert '攔截外洩數字 2 處' in bad
    assert all(len(m) <= mce.TELEGRAM_LIMIT for m in mce.pack_messages(mce.build_evening_notice(
        't', 'x', {'buy': 1}, 9999, True, 0, ['x' * 200] * 30, ['y'] * 30, ['z'] * 30)))


def test_run_evening_fixes_advice_and_sends_notice(tmp_path, monkeypatch):
    monkeypatch.setattr(mce, 'BLOG_DIR', tmp_path)
    monkeypatch.setattr(mce, 'ROOT', tmp_path)
    monkeypatch.setattr(mce, 'fetch_signals', lambda: REAL)
    monkeypatch.setattr(mce, 'today_tw', lambda: mce.date(2026, 12, 12))
    monkeypatch.setenv('DRY_RUN', '1')
    faq = [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]
    # LLM 兩次都寫出指示性語句 → 機械改寫兜底
    monkeypatch.setattr(mce, 'call_llm', lambda *a, **k: {
        'title': 't', 'description': 'd', 'keywords': [], 'faq': faq,
        'body_markdown': '## 重點\n中華電成為唯一進場機會。聯電收盤 83.4 元。'})
    sent = []
    monkeypatch.setattr(mce, 'send_telegram', lambda blocks: sent.append('\n'.join(blocks)) or True)
    assert mce.run_evening() == 0
    md = (tmp_path / '2026-12-11-tw-stock-quant-review.md').read_text(encoding='utf-8')
    assert '進場機會' not in md and mce.DISCLAIMER in md
    assert '⚖️ 合規用語：⚠️' in sent[0] and '🔢 數字比對：✅' in sent[0] and '📏 字數' in sent[0]


# ── 晨間短影音：長度檢查、精簡重寫、影片 caption ─────────────────────
def _morning_data(script_len=200, card_len=10):
    return {'titles': ['標題一', '標題二', '標題三'],
            'script': '台' * script_len,
            'cards': ['卡' * card_len] * 5,
            'post': '貼文 #台股'}


def test_morning_length_ok_no_rewrite(monkeypatch):
    monkeypatch.setattr(mce, 'call_llm',
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError('不該重寫')))
    data = _morning_data()
    assert mce.morning_length_issues(data) == []
    assert mce.ensure_morning_length(data) is data


def test_morning_length_rewrite_once_when_script_too_long(monkeypatch):
    calls = []

    def fake_llm(system, user, temperature=0.7):
        calls.append((system, user))
        return _morning_data(script_len=210, card_len=12)

    monkeypatch.setattr(mce, 'call_llm', fake_llm)
    out = mce.ensure_morning_length(_morning_data(script_len=314))
    assert len(calls) == 1 and '314' in calls[0][1]
    assert len(out['script']) == 210 and mce.morning_length_issues(out) == []


def test_morning_length_rewrite_when_card_too_long_and_still_over_accepted(monkeypatch):
    calls = []

    def fake_llm(system, user, temperature=0.7):
        calls.append(user)
        return _morning_data(script_len=300, card_len=20)   # 重寫後仍超標

    monkeypatch.setattr(mce, 'call_llm', fake_llm)
    out = mce.ensure_morning_length(_morning_data(card_len=25))
    assert len(calls) == 1                                  # 只重寫一次，不無限迴圈
    assert len(out['script']) == 300                        # 接受現稿


def test_morning_rewrite_keeps_titles_and_post_if_missing(monkeypatch):
    monkeypatch.setattr(mce, 'call_llm', lambda *a, **k: {
        'script': '台' * 200, 'cards': ['卡'] * 5})
    out = mce.ensure_morning_length(_morning_data(script_len=314))
    assert out['titles'] == ['標題一', '標題二', '標題三'] and out['post'] == '貼文 #台股'


def test_build_video_caption_truncates_to_1024():
    caption = mce.build_video_caption('標題', '貼' * 2000)
    assert len(caption) == mce.TELEGRAM_CAPTION_LIMIT == 1024
    assert caption.startswith('標題') and caption.endswith('…')
    assert mce.build_video_caption('標題', '貼文') == '標題\n\n貼文'
    assert mce.build_video_caption('', '貼文') == '貼文'


def test_send_telegram_video_dry_run(monkeypatch, capsys):
    monkeypatch.setenv('DRY_RUN', '1')
    assert mce.send_telegram_video('/tmp/whatever.mp4', 'caption') is True
    assert 'DRY_RUN' in capsys.readouterr().out


def test_run_morning_short_video_disabled(monkeypatch):
    monkeypatch.setattr(mce, 'wait_for_today_macro',
                        lambda: {'report_date': '2026-12-11', 'session_type': 'morning',
                                 'full_markdown': '日報'})
    monkeypatch.setattr(mce, 'call_llm', lambda *a, **k: _morning_data())
    sent = []
    monkeypatch.setattr(mce, 'send_telegram', lambda blocks: sent.append(blocks) or True)
    monkeypatch.setenv('SHORT_VIDEO', '0')
    assert mce.run_morning() == 0 and len(sent) == 2


def test_run_morning_video_failure_returns_1_and_notifies(monkeypatch):
    monkeypatch.setattr(mce, 'wait_for_today_macro',
                        lambda: {'report_date': '2026-12-11', 'session_type': 'morning',
                                 'full_markdown': '日報'})
    monkeypatch.setattr(mce, 'call_llm', lambda *a, **k: _morning_data())
    monkeypatch.setattr(mce, 'send_telegram', lambda blocks: True)
    monkeypatch.delenv('SHORT_VIDEO', raising=False)
    notified = []
    monkeypatch.setattr(mce, 'notify_failure', lambda mode, err: notified.append((mode, err)))
    # short_video 模組不存在於測試環境路徑時 import 會失敗 → 應通知並回傳 1
    import sys as _sys
    monkeypatch.setitem(_sys.modules, 'short_video', None)
    assert mce.run_morning() == 1
    assert notified and notified[0][0] == 'morning-video'


# ── 盤後 push 成功後的 Gmail 摘要信 ──────────────────────────────────
SUMMARY = {'date': '2026-12-11', 'title': '12/11 台股量化復盤', 'body_chars': 1234,
           'buy_locked': 2, 'url': f'{mce.SITE_URL}/blog/2026-12-11-tw-stock-quant-review',
           'file': 'web/generated_marketing/blog/2026-12-11-tw-stock-quant-review.md'}


def test_build_email_subject_and_body():
    msg = mce.build_email(SUMMARY, 'bot@gmail.com', 'obi184190+butler@gmail.com')
    assert msg['Subject'] == '[籌碼官] 台股盤後 SEO 文章已產出 - 2026-12-11'
    assert msg['To'] == 'obi184190+butler@gmail.com'
    assert msg.get_content_type() == 'text/plain'
    body = msg.get_content()
    for s in ('12/11 台股量化復盤', '1,234 字', 'BUY 上鎖檔數：2 檔',
              'https://enlightened-system.vercel.app/blog/2026-12-11-tw-stock-quant-review'):
        assert s in body


def test_run_evening_writes_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(mce, 'BLOG_DIR', tmp_path / 'blog')
    monkeypatch.setattr(mce, 'ROOT', tmp_path)
    monkeypatch.setattr(mce, 'fetch_signals', lambda: REAL)
    monkeypatch.setattr(mce, 'today_tw', lambda: mce.date(2026, 12, 12))
    monkeypatch.setenv('DRY_RUN', '1')
    summary_path = tmp_path / 'summary.json'
    monkeypatch.setenv('EVENING_SUMMARY_PATH', str(summary_path))
    faq = [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]
    monkeypatch.setattr(mce, 'call_llm', lambda *a, **k: {
        'title': '標題 A', 'description': 'd', 'keywords': ['台股'],
        'body_markdown': '## 重點\n' + '聯電收盤 83.4 元。' * 100, 'faq': faq})
    assert mce.run_evening() == 0
    s = mce.json.loads(summary_path.read_text(encoding='utf-8'))
    assert s['date'] == '2026-12-11' and s['title'] == '標題 A'
    assert s['url'] == 'https://enlightened-system.vercel.app/blog/2026-12-11-tw-stock-quant-review'
    assert s['body_chars'] > 0 and isinstance(s['buy_locked'], int)


def test_run_notify_skips_without_summary(tmp_path, monkeypatch):
    monkeypatch.setenv('EVENING_SUMMARY_PATH', str(tmp_path / 'missing.json'))
    monkeypatch.setattr(mce.smtplib, 'SMTP_SSL', lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert mce.run_notify() == 0


def test_run_notify_sends_via_gmail(tmp_path, monkeypatch):
    p = tmp_path / 'summary.json'
    p.write_text(mce.json.dumps(SUMMARY, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('EVENING_SUMMARY_PATH', str(p))
    monkeypatch.setenv('GMAIL_USER', 'bot@gmail.com')
    monkeypatch.setenv('GMAIL_APP_PASSWORD', 'abcd efgh ijkl mnop')
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent['host'] = (host, port)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def login(self, u, pw):
            sent['login'] = (u, pw)
        def send_message(self, msg):
            sent['msg'] = msg

    monkeypatch.setattr(mce.smtplib, 'SMTP_SSL', FakeSMTP)
    assert mce.run_notify() == 0
    assert sent['host'] == ('smtp.gmail.com', 465)
    assert sent['login'] == ('bot@gmail.com', 'abcdefghijklmnop')
    assert sent['msg']['Subject'].endswith('2026-12-11')


def test_notify_missing_credentials_fails(tmp_path, monkeypatch):
    p = tmp_path / 'summary.json'
    p.write_text(mce.json.dumps(SUMMARY), encoding='utf-8')
    monkeypatch.setenv('EVENING_SUMMARY_PATH', str(p))
    monkeypatch.delenv('GMAIL_USER', raising=False)
    monkeypatch.delenv('GMAIL_APP_PASSWORD', raising=False)
    monkeypatch.setattr(mce, 'send_telegram', lambda blocks: True)
    assert mce.main(['--mode', 'notify']) == 1


def test_normalize_macro_markdown_today_wording():
    text = '明日重點觀察項目：一、台積電；二、加權指數。明日波段觀察清單另見盤後報告。'
    out = mce.normalize_macro_markdown(text)
    assert '今日重點觀察項目' in out
    assert '明日重點觀察' not in out
    # 盤後波段的正確用詞不被誤改
    assert '明日波段觀察清單' in out
    assert mce.normalize_macro_markdown('') == ''


def _article_data():
    return {'title': 't', 'description': 'd', 'keywords': [],
            'body_markdown': '## 重點\n內文',
            'faq': [{'q': f'問題{i}', 'a': f'回答{i}'} for i in range(1, 4)]}


def test_stale_data_rows_excludes_swing():
    rows = [
        {'stock_code': '2412', 'stock_name': '中華電', 'signal': 'BUY', 'data_date': '2026-12-22'},
        {'stock_code': '2330', 'stock_name': '台積電', 'signal': 'HOLD', 'data_date': '2026-12-23'},
        {'stock_code': '4541', 'stock_name': '晟田', 'signal': 'SWING', 'data_date': '2026-12-22'},
        {'stock_code': '2317', 'stock_name': '鴻海', 'signal': 'HOLD', 'data_date': None},
    ]
    stale = mce.stale_data_rows(rows, '2026-12-23')
    assert [r['stock_code'] for r in stale] == ['2412', '2317']
    notice = mce.stale_data_notice(rows, '2026-12-23')
    assert '中華電(2412)（資料日 2026-12-22）' in notice
    assert '鴻海(2317)（資料日 未知）' in notice
    assert '不可寫成當日數據' in notice
    assert mce.stale_data_notice(rows[1:3], '2026-12-23') == ''


def test_evening_input_and_article_label_stale_data():
    rows = [{'stock_code': '2412', 'stock_name': '中華電', 'signal': 'BUY',
             'data_date': '2026-12-22', 'foreign_net_buy_lots': 933,
             'chip_rating': '略為看好', 'rsi': 65.29, 'macd_status': 'bullish',
             'vol_ratio': 0.4, 'confidence': 0.67}]
    totals = {'buy': 933, 'sell': 0, 'net': 933, 'buy_count': 1, 'sell_count': 0}
    text = mce.build_evening_input('2026-12-23', rows, {'total': 1, 'buy': 0}, totals,
                                   '2026-12-23')
    assert '資料日期提醒' in text and '必須明標其資料日' in text
    md = mce.build_article('2026-12-23', _article_data(), {'total': 1, 'buy': 0}, rows)
    assert '## 資料日期提醒' in md
    assert '中華電(2412)（資料日 2026-12-22）' in md
    # 全部當日時不加提醒段落
    fresh = [dict(rows[0], data_date='2026-12-23')]
    md2 = mce.build_article('2026-12-23', _article_data(), {'total': 1, 'buy': 1}, fresh)
    assert '資料日期提醒' not in md2
