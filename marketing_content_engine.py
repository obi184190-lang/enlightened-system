#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - AI 行銷內容工廠（獲客與訂閱變現）

用法：
  python marketing_content_engine.py --mode morning   # 晨間：日報 → 45 秒短影音腳本 → Telegram
  python marketing_content_engine.py --mode evening   # 盤後：監控訊號（脫敏）→ SEO/GEO 文章 → web/ 部落格

讀取的 Supabase 資料表（與 scripts/supabase_publisher.py、supabase/schema.sql 對齊）：
  daily_macro_reports   ：report_date, session_type, full_markdown, created_at
                          《國際台股聯動日報》session_type = 'morning'
                          （'postmarket_swing' 是盤後波段戰情室，含持股，不拿來做行銷）
  stock_monitor_signals ：stock_code, stock_name, signal('BUY'/'HOLD'), confidence(0~1),
                          price, ma20, ma50, rsi, macd_status, vol_ratio, foreign_net_buy,
                          chip_rating, data_date, target_price(+15%), stop_loss(-5%), updated_at

環境變數：
  SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY   必填（唯讀查詢）
  LLM_API_KEY                                必填；OpenAI 或相容端點
  LLM_BASE_URL                               選填，預設 https://api.openai.com/v1
  LLM_MODEL                                  選填，預設 gpt-4o-mini
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID       推送
  CAPAFY_URL                                 選填，覆蓋預設訂閱連結
  MORNING_WAIT_MINUTES                       選填，晨間等待當日日報的分鐘數，預設 15
  FORCE_RUN=1                                日報不是今天 / 文章已存在時仍照樣產出
  DRY_RUN=1                                  只印出內容，不推送 Telegram（evening 仍會寫檔）

付費牆：最新交易日的 BUY 訊號，進場價、信心度、+15% 目標價、-5% 停損價在送進 LLM 之前就移除，
產出後再掃描一次文章，萬一出現這些數字一律換成「🔒 會員限定」。repo 是公開的，文章會被 commit。
"""

import argparse
import html
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scripts'))
from supabase_publisher import build_headers, describe_bad_url, normalize_supabase_url  # noqa: E402

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
logger = logging.getLogger('marketing')

# ── 可調整常數 ───────────────────────────────────────────────────
CAPAFY_URL = os.getenv('CAPAFY_URL') or 'https://capafy.com'   # 訂閱連結：改這裡即可
SITE_NAME = '開明體系台股量化情報專家'
PLAN_TEXT = '3 天免費試用・每月 150 次調用・US$6.6/月'
LOCK = '🔒 會員限定'
DISCLAIMER = ('本內容僅為量化模型之資訊整理與教育用途，不構成任何投資建議或證券買賣推介；'
              '投資人應自行判斷並承擔風險，過去績效不代表未來表現。')

TW_TZ = timezone(timedelta(hours=8))
TIMEOUT = 30
LLM_TIMEOUT = 120
TELEGRAM_LIMIT = 4000          # Telegram 上限 4096，保留餘裕
CODE_CHUNK = 3500              # 單一 <code> 區塊的原始文字上限
BLOG_DIR = ROOT / 'web' / 'generated_marketing' / 'blog'
MIN_ARTICLE_CHARS = 1000

MACRO_TABLE = 'daily_macro_reports'
SIGNALS_TABLE = 'stock_monitor_signals'
SIGNAL_SELECT = ('stock_code,stock_name,signal,confidence,price,ma20,ma50,rsi,macd_status,'
                 'vol_ratio,foreign_net_buy,chip_rating,data_date,target_price,stop_loss,updated_at')
# 最新交易日 BUY 訊號要藏起來的欄位（price 即進場價；ma20/ma50 會讓人反推價位，一併移除）
PAYWALL_FIELDS = ('price', 'confidence', 'target_price', 'stop_loss', 'ma20', 'ma50')


def env_flag(name: str) -> bool:
    return (os.getenv(name) or '').strip().lower() in ('1', 'true', 'yes')


def today_tw() -> date:
    return datetime.now(TW_TZ).date()


# ── Supabase（唯讀）──────────────────────────────────────────────
def supabase_get(table: str, params: Dict[str, str]) -> List[Dict]:
    url = normalize_supabase_url(os.getenv('SUPABASE_URL'))
    key = (os.getenv('SUPABASE_SERVICE_ROLE_KEY') or '').strip()
    if not url or not key:
        raise RuntimeError('未設定 SUPABASE_URL 或 SUPABASE_SERVICE_ROLE_KEY')
    if not url.lower().startswith(('http://', 'https://')):
        raise RuntimeError(describe_bad_url(url))
    headers = build_headers(key)
    headers['Accept'] = 'application/json'
    resp = requests.get(f'{url}/rest/v1/{table}', headers=headers, params=params, timeout=TIMEOUT)
    if resp.status_code != 200:
        raise RuntimeError(f'Supabase {table} 回應 {resp.status_code}: {resp.text[:300]}')
    return resp.json()


def fetch_latest_macro() -> Optional[Dict]:
    """最新一份晨間《國際台股聯動日報》；沒有 morning 時退回最新一份非盤後波段的日報。"""
    base = {'select': 'report_date,session_type,full_markdown,created_at',
            'order': 'report_date.desc,created_at.desc', 'limit': '1'}
    rows = supabase_get(MACRO_TABLE, {**base, 'session_type': 'eq.morning'})
    if not rows:
        rows = supabase_get(MACRO_TABLE, {**base, 'session_type': 'neq.postmarket_swing'})
    return rows[0] if rows else None


def fetch_signals() -> List[Dict]:
    return supabase_get(SIGNALS_TABLE, {
        'select': SIGNAL_SELECT,
        'order': 'data_date.desc.nullslast,confidence.desc.nullslast',
    })


# ── LLM（OpenAI / 相容端點）─────────────────────────────────────
def call_llm(system: str, user: str, temperature: float = 0.7) -> Dict:
    """呼叫 chat/completions 並解析 JSON 回覆；端點不支援 response_format 時自動拿掉重試。"""
    key = (os.getenv('LLM_API_KEY') or '').strip()
    if not key:
        raise RuntimeError('未設定 LLM_API_KEY')
    base = (os.getenv('LLM_BASE_URL') or 'https://api.openai.com/v1').strip().rstrip('/')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')]
    model = (os.getenv('LLM_MODEL') or 'gpt-4o-mini').strip()
    payload = {
        'model': model,
        'temperature': temperature,
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
        'response_format': {'type': 'json_object'},
    }
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    url = f'{base}/chat/completions'
    resp = requests.post(url, headers=headers, json=payload, timeout=LLM_TIMEOUT)
    if resp.status_code == 400 and 'response_format' in resp.text:
        payload.pop('response_format')
        resp = requests.post(url, headers=headers, json=payload, timeout=LLM_TIMEOUT)
    if resp.status_code != 200:
        raise RuntimeError(f'LLM 回應 {resp.status_code}: {resp.text[:300]}')
    content = resp.json()['choices'][0]['message']['content'] or ''
    return parse_json_reply(content)


def parse_json_reply(content: str) -> Dict:
    text = content.strip()
    fence = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end < start:
        raise ValueError(f'LLM 回覆不是 JSON：{content[:200]}')
    return json.loads(text[start:end + 1])


# ── Telegram（HTML + 分段 + 降級純文字）────────────────────────
def code_blocks(text: str, limit: int = CODE_CHUNK) -> List[str]:
    """把一段原始文字切成數個 <code>…</code>（每段原始長度 ≤ limit），避免標籤被切斷。"""
    pieces, buf = [], ''
    for line in (text or '').strip().splitlines():
        while len(line) > limit:              # 單行過長時硬切
            if buf:
                pieces.append(buf)
                buf = ''
            pieces.append(line[:limit])
            line = line[limit:]
        if buf and len(buf) + len(line) + 1 > limit:
            pieces.append(buf)
            buf = ''
        buf = f'{buf}\n{line}' if buf else line
    if buf:
        pieces.append(buf)
    return [f'<code>{html.escape(p)}</code>' for p in pieces]


def pack_messages(blocks: Sequence[str], limit: int = TELEGRAM_LIMIT) -> List[str]:
    """把已是合法 HTML 的區塊依序打包成 ≤ limit 的訊息；區塊本身不會被切開。"""
    messages, buf = [], ''
    for block in blocks:
        if len(block) > limit:                # 理論上不會發生（code_blocks 已切過），保險起見
            if buf:
                messages.append(buf)
                buf = ''
            text = html_to_plain(block)
            messages.extend(html.escape(text[i:i + CODE_CHUNK]) for i in range(0, len(text), CODE_CHUNK))
            continue
        if buf and len(buf) + len(block) + 2 > limit:
            messages.append(buf)
            buf = ''
        buf = f'{buf}\n\n{block}' if buf else block
    if buf:
        messages.append(buf)
    return messages


def html_to_plain(text: str) -> str:
    return html.unescape(re.sub(r'<[^>]+>', '', text))


def send_telegram(blocks: Sequence[str]) -> bool:
    """依序送出；HTML 解析失敗（400）時把該段降級成純文字重送。"""
    messages = pack_messages(blocks)
    if env_flag('DRY_RUN'):
        for i, m in enumerate(messages, 1):
            print(f'\n──── [DRY_RUN] Telegram {i}/{len(messages)}（{len(m)} 字）────\n{m}')
        return True
    token = (os.getenv('TELEGRAM_BOT_TOKEN') or '').strip()
    chat_id = (os.getenv('TELEGRAM_CHAT_ID') or '').strip()
    if not token or not chat_id:
        logger.warning('⚠️ 未設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，略過推送')
        return False
    api = f'https://api.telegram.org/bot{token}/sendMessage'
    ok = True
    for msg in messages:
        try:
            r = requests.post(api, json={'chat_id': chat_id, 'text': msg, 'parse_mode': 'HTML',
                                         'disable_web_page_preview': True}, timeout=15)
            if r.status_code != 200:
                logger.warning(f'⚠️ Telegram HTML 失敗 {r.status_code} {r.text[:200]}，改用純文字重送')
                plain = html_to_plain(msg)
                for i in range(0, len(plain), TELEGRAM_LIMIT):
                    r = requests.post(api, json={'chat_id': chat_id, 'text': plain[i:i + TELEGRAM_LIMIT],
                                                 'disable_web_page_preview': True}, timeout=15)
                    if r.status_code != 200:
                        logger.warning(f'⚠️ Telegram 純文字也失敗 {r.status_code} {r.text[:200]}')
                        ok = False
        except requests.RequestException as e:
            logger.warning(f'❌ Telegram 錯誤: {e}')
            ok = False
        time.sleep(0.5)                       # 同一聊天室避免觸發頻率限制
    if ok:
        logger.info(f'✅ Telegram 已推送 {len(messages)} 則')
    return ok


def notify_failure(mode: str, err: Exception) -> None:
    run_url = ''
    if os.getenv('GITHUB_RUN_ID'):
        run_url = (f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/"
                   f"{os.getenv('GITHUB_REPOSITORY', '')}/actions/runs/{os.getenv('GITHUB_RUN_ID')}")
    send_telegram([f'🚨 <b>行銷內容工廠失敗</b>（{mode}）',
                   html.escape(str(err)[:500]), html.escape(run_url)])


# ── morning：45 秒短影音腳本 ─────────────────────────────────────
MORNING_SYSTEM = f"""你是台灣財經短影音編劇，替「{SITE_NAME}」把晨間日報改寫成 45 秒直式短影音。
規則：
- 繁體中文、台灣用語，口語、有節奏，開頭 3 秒就要有鉤子。
- 只能使用日報裡出現的事實與數字，不可杜撰；不得出現「保證獲利」「必漲」等字眼，不得推薦買賣特定個股。
- 逐字稿是純口播文字：不要括號舞台指示、不要表情符號、不要分鏡標記；約 180~220 字（45 秒）。
- 結尾 CTA：引導觀眾到「開明體系」訂閱，提到 {PLAN_TEXT}。
只回傳 JSON，格式：
{{"titles": ["標題1","標題2","標題3"],
  "script": "完整口播逐字稿",
  "cards": ["字卡1","字卡2","字卡3","字卡4","字卡5"],
  "post": "社群貼文文案（含 3~5 個 hashtag 與訂閱連結 {CAPAFY_URL}）"}}
每張字卡 ≤ 16 字。"""


def build_morning_blocks(report_date: str, data: Dict) -> Tuple[List[str], List[str]]:
    """回傳兩則推播的區塊：(標題 + 逐字稿, 字卡 + 貼文)。"""
    titles = [str(t).strip() for t in (data.get('titles') or [])][:3]
    cards = [str(c).strip() for c in (data.get('cards') or [])][:5]
    script = str(data.get('script') or '').strip()
    post = str(data.get('post') or '').strip()
    if not script or not post:
        raise ValueError('LLM 回覆缺少 script 或 post')
    if CAPAFY_URL not in post:
        post = f'{post}\n\n👉 {CAPAFY_URL}'

    first = [f'🎬 <b>晨間短影音腳本</b>｜{html.escape(report_date)}',
             '<b>📌 三個標題（擇一）</b>\n' + '\n'.join(
                 f'{i}. {html.escape(t)}' for i, t in enumerate(titles, 1)),
             f'<b>🎙️ 口播逐字稿</b>（約 {len(script)} 字，點一下即可複製）']
    first += code_blocks(script)

    second = ['<b>🪧 五張字卡</b>\n' + '\n'.join(
        f'{i}️⃣ {html.escape(c)}' for i, c in enumerate(cards, 1)),
        '<b>📣 社群貼文</b>（點一下即可複製）']
    second += code_blocks(post)
    return first, second


def wait_for_today_macro() -> Optional[Dict]:
    """日報 06:15 產出，可能晚到：最多等 MORNING_WAIT_MINUTES 分鐘。"""
    wait_min = int(os.getenv('MORNING_WAIT_MINUTES') or 15)
    deadline = time.time() + wait_min * 60
    today = today_tw().isoformat()
    while True:
        report = fetch_latest_macro()
        if report and str(report.get('report_date')) == today:
            return report
        if env_flag('FORCE_RUN'):
            return report
        if time.time() >= deadline:
            got = report.get('report_date') if report else '無'
            logger.warning(f'⚠️ 等不到 {today} 的晨間日報（最新：{got}），本次不產出')
            return None
        logger.info('⏳ 今日日報尚未寫入，60 秒後重試')
        time.sleep(60)


def run_morning() -> int:
    report = wait_for_today_macro()
    if not report:
        return 0
    md = report.get('full_markdown') or ''
    report_date = str(report.get('report_date'))
    logger.info(f'📰 取得日報 {report_date}（{report.get("session_type")}，{len(md)} 字）')
    data = call_llm(MORNING_SYSTEM, f'今日日報（{report_date}）：\n\n{md[:12000]}')
    first, second = build_morning_blocks(report_date, data)
    ok1 = send_telegram(first)
    ok2 = send_telegram(second)
    return 0 if (ok1 and ok2) else 1


# ── evening：付費牆脫敏 + SEO/GEO 文章 ────────────────────────────
def latest_trading_date(signals: List[Dict]) -> Optional[str]:
    dates = [str(s['data_date'])[:10] for s in signals if s.get('data_date')]
    return max(dates) if dates else None


def redact_signals(signals: List[Dict], latest: Optional[str]) -> Tuple[List[Dict], List[float]]:
    """
    最新交易日的 BUY 訊號：移除 PAYWALL_FIELDS，回傳脫敏後的列與被藏起來的數值（供產出後掃描）。
    其他列（HOLD、舊日期）也不放 target_price / stop_loss。
    """
    out, hidden = [], []
    for s in signals:
        row = dict(s)
        is_locked = row.get('signal') == 'BUY' and str(row.get('data_date') or '')[:10] == latest
        if is_locked:
            for f in PAYWALL_FIELDS:
                v = row.pop(f, None)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    hidden.append(float(v))
            row['paywall'] = f'進場價、信心度、目標價、停損價：{LOCK}'
        else:
            row.pop('target_price', None)
            row.pop('stop_loss', None)
        row.pop('updated_at', None)
        if 'foreign_net_buy' in row:              # 單位是「張」，改名讓 LLM 不會寫成金額
            row['foreign_net_buy_lots'] = row.pop('foreign_net_buy')
        out.append(row)
    return out, hidden


def _number_variants(v: float) -> List[str]:
    """一個數值可能被寫成的樣子；信心度 0~1 另外產生百分比寫法。"""
    forms = {f'{v:.2f}', f'{v:,.2f}', f'{v:.1f}', f'{v:g}'}
    if 0 < v <= 1:
        forms |= {f'{v * 100:.1f}%', f'{v * 100:.0f}%', f'{v * 100:.2f}%'}
    # 太短的純數字（如 15）誤殺率高，只掃 ≥ 3 個字元者；百分比寫法（72%）一律掃
    return sorted((f for f in forms if f.endswith('%') or len(f.replace(',', '')) >= 3),
                  key=len, reverse=True)


def scrub_hidden_numbers(text: str, hidden: Sequence[float]) -> Tuple[str, int]:
    count = 0
    for v in hidden:
        for form in _number_variants(v):
            pattern = rf'(?<![\d.,]){re.escape(form)}(?![\d%]|\.\d)'
            text, n = re.subn(pattern, LOCK, text)
            count += n
    return text, count


EVENING_SYSTEM = f"""你是台股量化分析的 SEO / GEO（生成式引擎最佳化）內容編輯，替「{SITE_NAME}」撰寫盤後復盤文章。
規則：
- 繁體中文、台灣用語，正文約 1,200 字（不超過 1,500 字），使用 Markdown 的 ## / ### 小標、條列與「最多一個」表格，方便搜尋引擎與 AI 摘要擷取。
- 欄位單位：foreign_net_buy_lots 是外資買賣超「張數」（正為買超、負為賣超），一律寫「X 張」，絕對不可寫成元、萬元或億元；
  confidence 是 0~1 的量化信心度；vol_ratio 是當日量 ÷ 20 日均量；price / ma20 / ma50 單位為新台幣元。
- 開頭第一段用 2~3 句直接回答「今天台股量化訊號重點是什麼」（GEO 友善的結論先行）。
- 只能使用提供的數據，不可杜撰價位或數字。標示 paywall 的個股，進場價、信心度、目標價、停損價一律寫「{LOCK}」，
  不可推測、不可用均線或其他數字反推；可以描述它的 RSI、MACD、量比與籌碼面。
- 不得出現「保證」「必漲」「穩賺」，不構成投資建議；文末不用寫免責聲明（系統會自動附上）。
- 正文最後一段自然帶出訂閱誘因：完整點位與信心度在會員方案（{PLAN_TEXT}）。
- faq 三題要是一般投資人真的會搜尋的問題，回答 60~120 字、可獨立閱讀。
只回傳 JSON：
{{"title": "≤ 32 字、含「台股」與日期的標題",
  "description": "≤ 90 字的 meta description",
  "keywords": ["關鍵字1", "...", "共 5~8 個"],
  "body_markdown": "正文 Markdown（不要放 H1，也不要放常見問題 / Q&A 段落，問答只放在 faq 欄位）",
  "faq": [{{"q": "問題1", "a": "回答1"}}, {{"q": "問題2", "a": "回答2"}}, {{"q": "問題3", "a": "回答3"}}]}}"""


def yaml_str(s: str) -> str:
    return json.dumps(str(s), ensure_ascii=False)     # JSON 字串即合法的 YAML 雙引號字串


def strip_faq_section(body: str) -> str:
    """移除正文裡的「常見問題 / FAQ / Q&A」段落（到下一個非問答的 ## 為止）與結尾殘留的分隔線。"""
    m = re.search(r'^#{2,3}\s*(?:常見問題|FAQ|Q\s*&\s*A)[^\n]*$', body, re.M | re.I)
    if m:
        rest = body[m.end():]
        nxt = re.search(r'^##\s(?!#)', rest, re.M)
        body = body[:m.start()] + (rest[nxt.start():] if nxt else '')
    return re.sub(r'(?:\s*\n-{3,}\s*)+$', '', body.rstrip()).rstrip()


def build_article(trade_date: str, data: Dict, stats: Dict) -> str:
    title = str(data.get('title') or f'{trade_date} 台股量化盤後復盤').strip()
    desc = str(data.get('description') or '').strip()
    keywords = [str(k).strip() for k in (data.get('keywords') or []) if str(k).strip()][:8]
    body = str(data.get('body_markdown') or '').strip()
    faq = [f for f in (data.get('faq') or []) if isinstance(f, dict) and f.get('q') and f.get('a')][:3]
    if not body or len(faq) < 3:
        raise ValueError('LLM 回覆缺少 body_markdown 或 3 題 faq')
    body = re.sub(r'^#\s+.*\n', '', body)            # 標題由 frontmatter 產生
    body = strip_faq_section(body)                   # LLM 有時把 Q&A 也寫進正文，避免重複

    fm = ['---',
          f'title: {yaml_str(title)}',
          f'description: {yaml_str(desc)}',
          f'date: {yaml_str(trade_date)}',
          f'slug: {yaml_str(f"{trade_date}-tw-stock-quant-review")}',
          'keywords:'] + [f'  - {yaml_str(k)}' for k in keywords] + [
          f'author: {yaml_str(SITE_NAME)}',
          f'buy_signals: {stats["buy"]}',
          f'tracked_stocks: {stats["total"]}',
          f'cta_url: {yaml_str(CAPAFY_URL)}',
          '---']
    qa = ['## 常見問題 Q&A']
    for i, f in enumerate(faq, 1):
        qa.append(f'### Q{i}：{str(f["q"]).strip()}\n\n{str(f["a"]).strip()}')
    return ('\n'.join(fm) + '\n\n' + body + '\n\n' + '\n\n'.join(qa) +
            f'\n\n---\n\n> ⚠️ 免責聲明：{DISCLAIMER}\n')


def run_evening() -> int:
    signals = fetch_signals()
    if not signals:
        raise RuntimeError(f'{SIGNALS_TABLE} 沒有資料')
    latest = latest_trading_date(signals)
    if not latest:
        raise RuntimeError('訊號都沒有 data_date')
    if (today_tw() - date.fromisoformat(latest)).days > 4 and not env_flag('FORCE_RUN'):
        logger.warning(f'⚠️ 最新訊號日期 {latest} 已過期，本次不產出')
        return 0

    BLOG_DIR.mkdir(parents=True, exist_ok=True)
    path = BLOG_DIR / f'{latest}-tw-stock-quant-review.md'
    if path.exists() and not env_flag('FORCE_RUN'):
        logger.info(f'ℹ️ {path.name} 已存在（休市日或重跑），略過')
        return 0

    rows, hidden = redact_signals(signals, latest)
    stats = {'total': len(rows), 'buy': sum(1 for r in rows if r.get('signal') == 'BUY'
                                            and str(r.get('data_date'))[:10] == latest)}
    logger.info(f'📊 {latest}：{stats["total"]} 檔，BUY {stats["buy"]} 檔（已脫敏）')
    user = (f'交易日：{latest}\n追蹤 {stats["total"]} 檔，當日 BUY 訊號 {stats["buy"]} 檔。\n'
            f'監控數據（JSON，已脫敏）：\n{json.dumps(rows, ensure_ascii=False, default=str)}')
    data = call_llm(EVENING_SYSTEM, user, temperature=0.6)
    article = build_article(latest, data, stats)
    article, leaks = scrub_hidden_numbers(article, hidden)
    if leaks:
        logger.warning(f'⚠️ 文章出現 {leaks} 處付費數字，已替換為「{LOCK}」')

    path.write_text(article, encoding='utf-8', newline='\n')
    body_chars = len(re.sub(r'\s', '', article.split('---', 2)[-1]))
    if body_chars < MIN_ARTICLE_CHARS:
        logger.warning(f'⚠️ 文章僅 {body_chars} 字，低於 {MIN_ARTICLE_CHARS}')
    logger.info(f'✅ 已寫入 {path.relative_to(ROOT)}（{body_chars} 字）')

    title = re.search(r'^title: (.*)$', article, re.M)
    send_telegram([
        '📝 <b>盤後 SEO 文章已產出</b>',
        f'標題：{html.escape(json.loads(title.group(1)) if title else latest)}',
        f'檔案：<code>{html.escape(str(path.relative_to(ROOT)).replace(os.sep, "/"))}</code>',
        f'字數：約 {body_chars} 字｜BUY {stats["buy"]} 檔已上鎖'
        + (f'｜攔截外洩數字 {leaks} 處' if leaks else ''),
    ])
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='開明體系 AI 行銷內容工廠')
    p.add_argument('--mode', required=True, choices=['morning', 'evening'])
    args = p.parse_args(argv)
    try:
        return run_morning() if args.mode == 'morning' else run_evening()
    except Exception as e:
        logger.error(f'❌ {args.mode} 失敗：{e}')
        notify_failure(args.mode, e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
