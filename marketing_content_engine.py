#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 - AI 行銷內容工廠（獲客與訂閱變現）

用法：
  python marketing_content_engine.py --mode morning   # 晨間：日報 → 45 秒短影音腳本＋影片 → Telegram
  python marketing_content_engine.py --mode evening   # 盤後：監控訊號（脫敏）→ SEO/GEO 文章 → web/ 部落格
  python marketing_content_engine.py --mode notify    # 盤後文章 push 成功後：Gmail 寄純文字摘要信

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
  EVENING_SUMMARY_PATH                       evening 產出摘要 JSON 的路徑（notify 讀取）；請放在 repo 外
  GMAIL_USER / GMAIL_APP_PASSWORD            notify 用的 Gmail 帳號與應用程式密碼
  NOTIFY_EMAIL_TO                            選填，收件人，預設 obi184190+butler@gmail.com
  MORNING_WAIT_MINUTES                       選填，晨間等待當日日報的分鐘數，預設 15
  SHORT_VIDEO=0                              停用晨間短影音影片步驟（只送腳本文字）
  SHORT_VIDEO_ARTIFACT_DIR                   選填，晨間影片＋caption 另存目錄（供 workflow 上傳 artifact），預設 output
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
import smtplib
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scripts'))
from supabase_publisher import build_headers, describe_bad_url, normalize_supabase_url  # noqa: E402

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
logger = logging.getLogger('marketing')

# ── 可調整常數 ───────────────────────────────────────────────────
CAPAFY_URL = os.getenv('CAPAFY_URL') or 'https://capafy.ai/zh-hant/agent/3857512583'   # 訂閱連結：改這裡即可
SITE_NAME = '開明體系台股量化情報專家'
SITE_URL = 'https://enlightened-system.vercel.app'              # 與 web/lib/site.ts 一致
NOTIFY_EMAIL_TO = os.getenv('NOTIFY_EMAIL_TO') or 'obi184190+butler@gmail.com'
SMTP_HOST, SMTP_PORT = 'smtp.gmail.com', 465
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
MAX_ARTICLE_CHARS = 1800          # 超過就請 LLM 精簡重寫一次
MAX_SCRIPT_CHARS = 240            # 逐字稿超過就請 LLM 精簡重寫一次（目標 180~220 字）
MAX_CARD_CHARS = 18               # 任一字卡超過就一併重寫（目標每張 ≤ 16 字）
TELEGRAM_CAPTION_LIMIT = 1024     # sendVideo caption 上限

MACRO_TABLE = 'daily_macro_reports'
SIGNALS_TABLE = 'stock_monitor_signals'
SIGNAL_SELECT = ('stock_code,stock_name,signal,confidence,price,ma20,ma50,rsi,macd_status,'
                 'vol_ratio,foreign_net_buy,chip_rating,data_date,foreign_data_date,target_price,stop_loss,updated_at')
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


def normalize_macro_markdown(text: str) -> str:
    """晨間日報用詞校正：日報在開盤前產出，觀察項目是「今日」而非「明日」。

    日報由外部排程生成，偶爾會寫成「明日重點觀察項目」；在讀取端統一校正，
    避免錯誤用詞進到短影音腳本與盤後文章。盤後波段的「明日波段觀察清單」
    是正確用詞，不在此列（本函式只套用於晨間日報）。
    """
    if not text:
        return text
    return text.replace('明日重點觀察', '今日重點觀察')


def fetch_latest_macro() -> Optional[Dict]:
    """最新一份晨間《國際台股聯動日報》；沒有 morning 時退回最新一份非盤後波段的日報。"""
    base = {'select': 'report_date,session_type,full_markdown,created_at',
            'order': 'report_date.desc,created_at.desc', 'limit': '1'}
    rows = supabase_get(MACRO_TABLE, {**base, 'session_type': 'eq.morning'})
    if not rows:
        rows = supabase_get(MACRO_TABLE, {**base, 'session_type': 'neq.postmarket_swing'})
    if not rows:
        return None
    row = rows[0]
    if row.get('full_markdown'):
        row = {**row, 'full_markdown': normalize_macro_markdown(row['full_markdown'])}
    return row


def fetch_signals() -> List[Dict]:
    try:
        return supabase_get(SIGNALS_TABLE, {
            'select': SIGNAL_SELECT,
            'order': 'data_date.desc.nullslast,confidence.desc.nullslast',
        })
    except RuntimeError as e:
        if 'foreign_data_date' not in str(e):
            raise
        # 欄位尚未建：退回舊 select，外資日期未知，文章端會明標未知
        logger.warning('⚠️ stock_monitor_signals 缺 foreign_data_date 欄位，請執行 schema.sql alter')
        return supabase_get(SIGNALS_TABLE, {
            'select': SIGNAL_SELECT.replace('foreign_data_date,', ''),
            'order': 'data_date.desc.nullslast,confidence.desc.nullslast',
        })


def foreign_data_date_of(signals: List[Dict]) -> Optional[str]:
    dates = [str(s['foreign_data_date'])[:10] for s in signals if s.get('foreign_data_date')]
    return max(dates) if dates else None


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


def build_video_caption(title: str, post: str) -> str:
    """sendVideo 的 caption：標題＋社群貼文，截斷至 Telegram 上限內。"""
    caption = '\n\n'.join(p.strip() for p in (title, post) if (p or '').strip())
    if len(caption) > TELEGRAM_CAPTION_LIMIT:
        caption = caption[:TELEGRAM_CAPTION_LIMIT - 1].rstrip() + '…'
    return caption


def send_telegram_video(path, caption: str) -> bool:
    """以 Telegram sendVideo 送出影片檔；DRY_RUN 時只印出不送。"""
    video_path = Path(path)
    caption = (caption or '')[:TELEGRAM_CAPTION_LIMIT]
    if env_flag('DRY_RUN'):
        print(f'\n──── [DRY_RUN] Telegram 影片 {video_path} ────\n{caption}')
        return True
    token = (os.getenv('TELEGRAM_BOT_TOKEN') or '').strip()
    chat_id = (os.getenv('TELEGRAM_CHAT_ID') or '').strip()
    if not token or not chat_id:
        logger.warning('⚠️ 未設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，略過影片推送')
        return False
    api = f'https://api.telegram.org/bot{token}/sendVideo'
    try:
        with video_path.open('rb') as fh:
            r = requests.post(api, data={'chat_id': chat_id, 'caption': caption,
                                         'supports_streaming': 'true'},
                              files={'video': (video_path.name, fh, 'video/mp4')},
                              timeout=180)
    except (OSError, requests.RequestException) as e:
        logger.warning(f'❌ Telegram 影片錯誤: {e}')
        return False
    if r.status_code != 200:
        logger.warning(f'⚠️ Telegram 影片失敗 {r.status_code} {r.text[:200]}')
        return False
    logger.info('✅ Telegram 影片已推送')
    return True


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

MORNING_REWRITE_SYSTEM = f"""你是台灣財經短影音編劇。使用者會給你一份短影音腳本 JSON，但它太長了。
請精簡重寫並只回傳相同格式的 JSON（titles、script、cards、post）：
- 保留所有事實與數字，不可杜撰、不可改動數字，不得推薦買賣特定個股。
- script 精簡到 180~220 字（45 秒口播），純口播文字，不要舞台指示或表情符號。
- cards 共五張，每張 ≤ 16 字。
- titles 三個、post 保留 hashtag 與訂閱連結 {CAPAFY_URL}。"""


def morning_length_issues(data: Dict) -> List[str]:
    """逐字稿或字卡超標時回傳問題清單；沒超標回傳空清單。"""
    issues = []
    script = str(data.get('script') or '').strip()
    if len(script) > MAX_SCRIPT_CHARS:
        issues.append(f'逐字稿 {len(script)} 字，超過 {MAX_SCRIPT_CHARS} 字上限')
    for i, card in enumerate(data.get('cards') or [], 1):
        text = str(card).strip()
        if len(text) > MAX_CARD_CHARS:
            issues.append(f'字卡 {i} 有 {len(text)} 字，超過 {MAX_CARD_CHARS} 字上限')
    return issues


def ensure_morning_length(data: Dict) -> Dict:
    """超標時請 LLM 依原 JSON 精簡重寫一次；仍超標就接受並 log warning。"""
    issues = morning_length_issues(data)
    if not issues:
        return data
    logger.warning('⚠️ 短影音腳本超標，請 LLM 精簡重寫：%s', '；'.join(issues))
    try:
        rewritten = call_llm(
            MORNING_REWRITE_SYSTEM,
            '以下腳本太長了（' + '；'.join(issues) + '），請精簡重寫：\n\n'
            + json.dumps(data, ensure_ascii=False))
    except Exception as e:
        logger.warning('⚠️ 精簡重寫失敗，沿用原腳本：%s', e)
        return data
    if not str(rewritten.get('script') or '').strip() or not rewritten.get('cards'):
        logger.warning('⚠️ 精簡重寫回覆不完整，沿用原腳本')
        return data
    # 重寫若漏了 titles / post，沿用原稿的，避免下游缺欄位
    for key in ('titles', 'post'):
        if not rewritten.get(key):
            rewritten[key] = data.get(key)
    remaining = morning_length_issues(rewritten)
    if remaining:
        logger.warning('⚠️ 精簡重寫後仍超標，接受現稿：%s', '；'.join(remaining))
    return rewritten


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
    data = ensure_morning_length(data)
    first, second = build_morning_blocks(report_date, data)
    ok1 = send_telegram(first)
    ok2 = send_telegram(second)
    if not (ok1 and ok2):
        return 1
    if (os.getenv('SHORT_VIDEO') or '').strip() == '0':
        logger.info('SHORT_VIDEO=0，略過短影音影片步驟')
        return 0
    # 文字已送出，接著產影片並以 sendVideo 送出；失敗要通知，不要吞掉錯誤
    try:
        from short_video import render_short_video
        titles = [str(t).strip() for t in (data.get('titles') or []) if str(t).strip()]
        title = titles[0] if titles else f'晨間短影音｜{report_date}'
        cards = [str(c).strip() for c in (data.get('cards') or []) if str(c).strip()][:5]
        script = str(data.get('script') or '').strip()
        post = str(data.get('post') or '').strip()
        if CAPAFY_URL not in post:
            post = f'{post}\n\n👉 {CAPAFY_URL}'
        # 另存一份到固定路徑，供 workflow 上傳 artifact（Muse 取回備 Instagram 草稿）
        artifact_dir = Path(os.getenv('SHORT_VIDEO_ARTIFACT_DIR') or 'output')
        artifact_dir.mkdir(parents=True, exist_ok=True)
        out_path = artifact_dir / f'short-video-{report_date}.mp4'
        render_short_video(title, cards, script, report_date, out_path)
        caption_path = artifact_dir / 'short_video_caption.txt'
        caption_path.write_text(
            '\n\n'.join(part.strip() for part in (title, post) if part.strip()) + '\n',
            encoding='utf-8')
        logger.info(f'💾 短影音 artifact 已另存：{out_path}、{caption_path}')
        if not send_telegram_video(out_path, build_video_caption(title, post)):
            raise RuntimeError('Telegram 影片推送失敗（詳見上方 log）')
    except Exception as e:
        logger.error(f'❌ 短影音影片步驟失敗（腳本文字已送出）：{e}')
        notify_failure('morning-video', e)
        return 1
    return 0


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
- 數據是「每檔一行」，每一行只屬於該檔股票：引用某檔的數字時，只能取自那一檔自己的那一行，不可把別檔的數字寫到這一檔。
- 外資買賣超單位是「張」（+ 為買超、- 為賣超），一律寫「X 張」，絕對不可寫成元、萬元或億元。
- 外資合計、檔數統計已由系統算好並附在數據最後：要提合計只能照抄，不可自行加總或計算任何數字。
- 外資資料日期以數據標示為準：若外資日期早於交易日，必須明寫「外資資料為 X 月 X 日」，不可寫成當日外資。
- RSI 判讀一律依數據中括號內的判讀（≥70 超買、≤30 超賣、其餘為中性），不可自行改判。
- chip_rating 中文一律寫「籌碼評級」，不可寫成「芯片評級」或其他譯名。
- 開頭第一段用 2~3 句直接回答「今天台股量化訊號重點是什麼」（GEO 友善的結論先行）。
- 只能使用提供的數據，不可杜撰價位或數字。標示 paywall 的個股，進場價、信心度、目標價、停損價一律寫「{LOCK}」，
  不可推測、不可用均線或其他數字反推；可以描述它的 RSI、MACD、量比與籌碼面。
- 不得出現「保證」「必漲」「穩賺」，不構成投資建議；文末不用寫免責聲明（系統會自動附上）。
- 只描述數據與模型訊號，禁止任何指示性語句：不可寫「建議」「進場機會」「應該買進／賣出」「逢低布局」
  「採取防守策略」「需謹慎評估」等叫人採取行動的話；BUY 只能寫成「模型發出 BUY 訊號」。
- 禁止推測產業或資金偏好：不可寫「外資偏好某產業」「減碼科技股」「資金輪動到某族群」「顯示大戶布局／機構看好」，
  只能陳述個股自己的數字與籌碼評級。
- 正文最後一段自然帶出訂閱誘因：完整點位與信心度在會員方案（{PLAN_TEXT}）。
- faq 三題要是一般投資人真的會搜尋的問題，回答 60~120 字、可獨立閱讀。
只回傳 JSON：
{{"title": "≤ 32 字、含「台股」與日期的標題",
  "description": "≤ 90 字的 meta description",
  "keywords": ["關鍵字1", "...", "共 5~8 個"],
  "body_markdown": "正文 Markdown（不要放 H1，也不要放常見問題 / Q&A 段落，問答只放在 faq 欄位）",
  "faq": [{{"q": "問題1", "a": "回答1"}}, {{"q": "問題2", "a": "回答2"}}, {{"q": "問題3", "a": "回答3"}}]}}"""


REVISE_NOTE = (
    '\n\n以下是你上一版的 JSON，需要修正：\n{reasons}\n'
    '保留結論與所有引用的數字（不可改動、不可新增數字），表格最多一個，用相同 JSON 格式回傳。\n')

# 指示性（投資建議）語句：先請 LLM 改寫，仍殘留就機械替換成中性說法
ADVICE_REPLACEMENTS = [
    (r'建議投資人', '可觀察'),
    (r'(?:唯一|最佳|絕佳|難得的)?進場(?:機會|時機|點)', '模型 BUY 訊號'),
    (r'(?:應該|應|宜|可以|值得)(?:買進|買入|加碼|布局)', '模型訊號偏多'),
    (r'(?:應該|應|宜|可以)(?:賣出|減碼|出場|停損)', '模型訊號偏弱'),
    (r'逢低(?:布局|買進|承接)', '留意後續訊號'),
    (r'採取防守策略', '訊號偏弱'),
    (r'(?:再|才)?考慮(?:進場|介入|買進)', '留意後續訊號'),
    (r'(?:需|應|值得)警惕', '訊號偏弱'),
    (r'需(?:謹慎|審慎)評估', '訊號偏弱'),
    (r'(?<!投資)建議(?!書)', '可留意'),      # 免責聲明的「投資建議」不動
]
# 產業／資金偏好推論：只偵測並請 LLM 改寫，不機械替換（無法安全改寫）
SECTOR_PATTERNS = [
    r'(?:偏好|青睞|看好|減碼|撤出|轉向|輪動)[^，。；\n]{0,10}(?:類股|產業|族群|權值股|科技股|電信|海運|航運|半導體)',
    r'(?:類股|產業|族群|權值股|科技股|電信|海運|航運|半導體)[^，。；\n]{0,6}(?:偏好|青睞|減碼|看好|謹慎|悲觀)',
    r'(?:顯示|反映)(?:大戶|主力|機構|法人|市場)[^，。；\n]{0,8}(?:布局|看好|偏好|謹慎|悲觀)',
]


def find_advice(text: str) -> List[str]:
    hits = []
    for pat, _ in ADVICE_REPLACEMENTS:
        hits += re.findall(pat, text)
    return list(dict.fromkeys(hits))


def find_sector_claims(text: str) -> List[str]:
    hits = []
    for pat in SECTOR_PATTERNS:
        hits += re.findall(pat, text)
    return list(dict.fromkeys(hits))


def neutralize_advice(text: str) -> Tuple[str, List[str]]:
    """把殘留的指示性語句換成中性說法，回傳 (新文字, 被換掉的原文)。"""
    replaced = []
    for pat, new in ADVICE_REPLACEMENTS:
        def _sub(m, new=new):
            replaced.append(m.group(0))
            return new
        text = re.sub(pat, _sub, text)
    return text, replaced


def revision_reasons(data: Dict) -> List[str]:
    text = '\n'.join([str(data.get('title') or ''), str(data.get('description') or ''),
                      str(data.get('body_markdown') or '')] +
                     [f"{f.get('q', '')} {f.get('a', '')}" for f in (data.get('faq') or []) if isinstance(f, dict)])
    reasons = []
    n = body_length(data)
    if n > MAX_ARTICLE_CHARS:
        reasons.append(f'- 正文約 {n} 字，太長了，請精簡到 1,200~1,500 字。')
    advice = find_advice(text)
    if advice:
        reasons.append(f'- 出現指示性（投資建議）用語：{"、".join(advice)}。請改成只描述數據與模型訊號的中性句子。')
    sector = find_sector_claims(text)
    if sector:
        reasons.append(f'- 出現產業／資金偏好推論：{"、".join(sector)}。請刪除推論，只陳述個股數字與籌碼評級。')
    return reasons


def build_evening_notice(title: str, rel_path: str, stats: Dict, body_chars: int, revised: bool,
                         leaks: int, issues: List[str], advice_fixed: List[str],
                         sector_left: List[str]) -> List[str]:
    """盤後完成通知：每次都列出四項品質檢查，通過顯示 ✅、有問題顯示 ⚠️。"""
    esc = html.escape
    blocks = ['📝 <b>盤後 SEO 文章已產出</b>',
              f'標題：{esc(title)}\n檔案：<code>{esc(rel_path)}</code>']
    checks = ['<b>━━ 品質檢查 ━━</b>']
    checks.append(f'🔒 付費牆：BUY {stats["buy"]} 檔已上鎖'
                  + (f'｜⚠️ 攔截外洩數字 {leaks} 處' if leaks else '｜無外洩'))
    over = body_chars > MAX_ARTICLE_CHARS
    checks.append(f'📏 字數：正文約 {body_chars:,} 字（上限 {MAX_ARTICLE_CHARS:,}）'
                  + (f'｜⚠️ <b>字數超標</b>{"（已精簡重寫仍超過）" if revised else ""}' if over
                     else f'｜✅{"（已精簡重寫）" if revised else ""}'))
    checks.append('🔢 數字比對：✅ 全部對得上原始資料' if not issues
                  else f'🔢 數字比對：⚠️ <b>{len(issues)} 處待人工確認</b>')
    if advice_fixed or sector_left:
        checks.append(f'⚖️ 合規用語：⚠️ <b>{len(advice_fixed) + len(sector_left)} 處</b>'
                      + (f'（已自動改寫 {len(advice_fixed)} 處）' if advice_fixed else ''))
    else:
        checks.append('⚖️ 合規用語：✅ 未發現指示性語句或產業推論')
    blocks.append('\n'.join(checks))
    if issues:
        blocks.append('<b>🔢 待確認數字</b>\n' + '\n'.join(f'• {esc(m)}' for m in issues[:15]))
    if advice_fixed:
        blocks.append('<b>⚖️ 已自動改寫的指示性用語</b>\n' + '\n'.join(
            f'• {esc(m)}' for m in list(dict.fromkeys(advice_fixed))[:15]))
    if sector_left:
        blocks.append('<b>⚖️ 產業推論待人工刪改</b>\n' + '\n'.join(f'• {esc(m)}' for m in sector_left[:15]))
    return blocks


def rsi_zone(rsi) -> str:
    if rsi is None:
        return ''
    return '超買' if rsi >= 70 else '超賣' if rsi <= 30 else '中性偏多' if rsi >= 50 else '中性偏弱'


def _num(v) -> str:
    """數字轉成固定寫法（去掉多餘的 0），讓 LLM 照抄、事後比對都用同一種格式。"""
    if v is None:
        return '—'
    f = float(v)
    return f'{f:,.0f}' if f.is_integer() else f'{f:,.2f}'.rstrip('0').rstrip('.')


def _lots(v) -> str:
    return '—' if v is None else f'{int(v):+,} 張'


def stock_label(r: Dict) -> str:
    return f"{r.get('stock_name') or ''}({r.get('stock_code')})"


def format_stock_line(r: Dict) -> str:
    parts = [stock_label(r), f"訊號 {r.get('signal') or '—'}", f"資料日 {str(r.get('data_date') or '—')[:10]}"]
    if r.get('paywall'):
        parts.append(f'進場價／信心度／目標價／停損價／均線 {LOCK}')
    else:
        parts += [f"收盤價 {_num(r.get('price'))} 元", f"MA20 {_num(r.get('ma20'))} 元",
                  f"MA50 {_num(r.get('ma50'))} 元"]
    rsi = r.get('rsi')
    parts.append(f'RSI {_num(rsi)}（{rsi_zone(rsi)}）' if rsi is not None else 'RSI —')
    parts += [f"MACD {r.get('macd_status') or '—'}", f"量比 {_num(r.get('vol_ratio'))}",
              f"外資買賣超 {_lots(r.get('foreign_net_buy_lots'))}", f"籌碼評級 {r.get('chip_rating') or '—'}"]
    if not r.get('paywall'):
        parts.append(f"信心度 {_num(r.get('confidence'))}")
    return '｜'.join(parts)


def foreign_totals(rows: List[Dict]) -> Dict[str, int]:
    vals = [int(r['foreign_net_buy_lots']) for r in rows if r.get('foreign_net_buy_lots') is not None]
    buy = sum(v for v in vals if v > 0)
    sell = -sum(v for v in vals if v < 0)
    return {'buy': buy, 'sell': sell, 'net': buy - sell,
            'buy_count': sum(1 for v in vals if v > 0), 'sell_count': sum(1 for v in vals if v < 0)}


def stale_data_rows(rows: List[Dict], latest: str) -> List[Dict]:
    """核心監控中 data_date 不是交易日的列（價格/技術指標可能是舊資料）。

    SWING 列在盤後海選（17:00）才更新，產文（16:15）時本來就是前一交易日，不算異常。
    """
    return [r for r in rows if r.get('signal') != 'SWING'
            and str(r.get('data_date') or '')[:10] != latest]


def stale_data_notice(rows: List[Dict], latest: str) -> str:
    """非當日資料的明標文字；全部當日則回空字串（不加噪音）。"""
    stale = stale_data_rows(rows, latest)
    if not stale:
        return ''
    items = '、'.join(
        f"{stock_label(r)}（資料日 {str(r.get('data_date') or '未知')[:10]}）" for r in stale)
    return (f'⚠️ 資料日期提醒：以下 {len(stale)} 檔的價格與技術指標資料日不是交易日 {latest}，'
            f'解讀時請以各檔標示的資料日為準，不可寫成當日數據：{items}')


def build_evening_input(latest: str, rows: List[Dict], stats: Dict, totals: Dict,
                        foreign_date: Optional[str] = None) -> str:
    if foreign_date and foreign_date[:10] == latest:
        fline = f'外資資料日期：{foreign_date[:10]}（與交易日相同）'
    elif foreign_date:
        fline = (f'外資資料日期：{foreign_date[:10]}（早於交易日 {latest}，'
                 '文章必須明標此日期，不可寫成當日外資）')
    else:
        fline = '外資資料日期：未知（文章不可宣稱外資為當日資料）'
    lines = [f'交易日：{latest}', fline]
    notice = stale_data_notice(rows, latest)
    if notice:
        lines.append(notice + '。文章談到這些個股時必須明標其資料日。')
    lines += ['', '【監控數據：每檔一行，已脫敏】']
    lines += [f'- {format_stock_line(r)}' for r in rows]
    lines += ['', '【系統已算好的統計：要提合計只能照抄】',
              f"- 追蹤 {stats['total']} 檔，當日 BUY 訊號 {stats['buy']} 檔、其餘 {stats['total'] - stats['buy']} 檔",
              f"- 外資買超 {totals['buy_count']} 檔，合計 +{totals['buy']:,} 張",
              f"- 外資賣超 {totals['sell_count']} 檔，合計 -{totals['sell']:,} 張",
              f"- 外資買賣超淨額 {totals['net']:+,} 張"]
    return '\n'.join(lines)


def body_length(data: Dict) -> int:
    return len(re.sub(r'\s', '', str(data.get('body_markdown') or '')))


_UNIT_NUM = re.compile(r'([+-]?\d[\d,]*(?:\.\d+)?)\s*(元|張)')


def _norm(x: str) -> float:
    return round(abs(float(x.replace(',', ''))), 2)


def check_numbers(article: str, rows: List[Dict], totals: Dict) -> List[str]:
    """
    比對文章中「X 元」「X 張」的數字：
      - 不在任何原始欄位或系統統計裡 → 疑似杜撰或算錯
      - 該行只提到一檔股票，數字卻屬於另一檔 → 疑似張冠李戴
    只做提醒，不改文章。
    """
    own: Dict[str, Dict[str, set]] = {}
    for r in rows:
        prices = {_norm(str(r[f])) for f in ('price', 'ma20', 'ma50') if r.get(f) is not None}
        lots = {_norm(str(r['foreign_net_buy_lots']))} if r.get('foreign_net_buy_lots') is not None else set()
        names = {n for n in (r.get('stock_name'), r.get('stock_code')) if n}
        own[str(r.get('stock_code'))] = {'元': prices, '張': lots, 'names': names}
    total_lots = {_norm(str(totals[k])) for k in ('buy', 'sell', 'net')}
    all_vals = {'元': set().union(*(o['元'] for o in own.values())) if own else set(),
                '張': set().union(*(o['張'] for o in own.values()), total_lots) if own else total_lots}

    body = article.split('\n---\n', 1)[-1]           # 不掃 frontmatter
    issues = []
    for line in body.splitlines():
        mentioned = [c for c, o in own.items() if any(n in line for n in o['names'])]
        for raw, unit in _UNIT_NUM.findall(line):
            v = _norm(raw)
            if unit == '張' and v < 10:                 # 「1 張 = 1000 股」之類的說明，不比對
                continue
            snippet = line.strip()[:40]
            if v not in all_vals[unit]:
                issues.append(f'{raw} {unit} 不在原始資料或系統統計中：「{snippet}」')
            elif len(mentioned) == 1 and v not in own[mentioned[0]][unit] and \
                    not (unit == '張' and v in total_lots):
                issues.append(f'{raw} {unit} 不是 {mentioned[0]} 的數據（疑似張冠李戴）：「{snippet}」')
    return list(dict.fromkeys(issues))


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


def build_article(trade_date: str, data: Dict, stats: Dict,
                  rows: Optional[List[Dict]] = None) -> str:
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
    notice = stale_data_notice(rows, trade_date) if rows else ''
    notice_section = f'\n\n## 資料日期提醒\n\n{notice}' if notice else ''
    return ('\n'.join(fm) + '\n\n' + body + notice_section + '\n\n' + '\n\n'.join(qa) +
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

    # 盤後賽跑修復：16:15 產文時 16:00 監控可能還在等當日 T86 公布，
    # 若外資日期早於交易日且未到上限（預設 17:00），等監控寫入當日外資再產文；
    # 等不到就照常產文，但 build_evening_input 會明標外資日期。
    import time as _time
    deadline_hm = os.getenv('T86_WAIT_DEADLINE', '17:00')
    try:
        dh, dm = (int(x) for x in deadline_hm.split(':'))
    except Exception:
        dh, dm = 17, 0
    while foreign_data_date_of(signals) != latest:
        now = datetime.now(TW_TZ)
        if now.weekday() >= 5 or now.hour < 15 or now >= now.replace(hour=dh, minute=dm, second=0, microsecond=0):
            break
        logger.info(f'⏳ 外資資料尚未更新到 {latest}，等監控寫入（上限 {deadline_hm}）')
        _time.sleep(60)
        signals = fetch_signals()
        latest = latest_trading_date(signals) or latest

    rows, hidden = redact_signals(signals, latest)
    stats = {'total': len(rows), 'buy': sum(1 for r in rows if r.get('signal') == 'BUY'
                                            and str(r.get('data_date'))[:10] == latest)}
    logger.info(f'📊 {latest}：{stats["total"]} 檔，BUY {stats["buy"]} 檔（已脫敏）')
    totals = foreign_totals(rows)
    user = build_evening_input(latest, rows, stats, totals, foreign_data_date_of(signals))
    data = call_llm(EVENING_SYSTEM, user, temperature=0.3)
    revised = False
    reasons = revision_reasons(data)
    if reasons:                                      # 太長、指示性語句、產業推論 → 請 LLM 修一次
        logger.info('✂️ 請 LLM 修正：' + ' '.join(reasons))
        try:
            fixed = call_llm(EVENING_SYSTEM, user + REVISE_NOTE.format(reasons='\n'.join(reasons)) +
                             json.dumps(data, ensure_ascii=False), temperature=0.3)
            if body_length(fixed) > 0 and len(fixed.get('faq') or []) >= 3 and \
                    len(revision_reasons(fixed)) <= len(reasons) and body_length(fixed) <= body_length(data):
                data, revised = fixed, True
        except Exception as e:                       # 修正失敗就用原稿，不中斷
            logger.warning(f'⚠️ LLM 修正失敗，沿用原稿：{e}')
    body_chars = body_length(data)
    stale = stale_data_rows(rows, latest)
    if stale:
        logger.warning('⚠️ %d 檔 data_date 不是 %s，文章已明標：%s', len(stale), latest,
                       '、'.join(stock_label(r) for r in stale))
    article = build_article(latest, data, stats, rows)
    article, leaks = scrub_hidden_numbers(article, hidden)
    if leaks:
        logger.warning(f'⚠️ 文章出現 {leaks} 處付費數字，已替換為「{LOCK}」')
    article, advice_fixed = neutralize_advice(article)
    if advice_fixed:
        logger.warning(f'⚠️ 指示性用語已自動改寫：{"、".join(advice_fixed)}')
    sector_left = find_sector_claims(article)
    for m in sector_left:
        logger.warning(f'⚠️ 產業推論待人工刪改：{m}')

    issues = check_numbers(article, rows, totals)
    for msg in issues:
        logger.warning(f'⚠️ 數字待查：{msg}')
    path.write_text(article, encoding='utf-8', newline='\n')
    if body_chars < MIN_ARTICLE_CHARS:
        logger.warning(f'⚠️ 正文僅 {body_chars} 字，低於 {MIN_ARTICLE_CHARS}')
    if body_chars > MAX_ARTICLE_CHARS:
        logger.warning(f'⚠️ 正文 {body_chars} 字，超過上限 {MAX_ARTICLE_CHARS}')
    logger.info(f'✅ 已寫入 {path.relative_to(ROOT)}（正文 {body_chars} 字）')

    title = re.search(r'^title: (.*)$', article, re.M)
    title = json.loads(title.group(1)) if title else latest
    write_evening_summary({'date': latest, 'title': title, 'body_chars': body_chars,
                           'buy_locked': stats['buy'], 'url': f'{SITE_URL}/blog/{path.stem}',
                           'file': str(path.relative_to(ROOT)).replace(os.sep, '/')})
    send_telegram(build_evening_notice(
        title,
        str(path.relative_to(ROOT)).replace(os.sep, '/'),
        stats, body_chars, revised, leaks, issues, advice_fixed, sector_left))
    return 0


# ── notify：盤後文章 push 成功後寄 Gmail 摘要信 ─────────────────
def write_evening_summary(summary: Dict) -> None:
    """把本次文章摘要寫到 EVENING_SUMMARY_PATH，供 push 成功後的 --mode notify 讀取。"""
    target = (os.getenv('EVENING_SUMMARY_PATH') or '').strip()
    if not target:
        return
    try:
        Path(target).write_text(json.dumps(summary, ensure_ascii=False), encoding='utf-8')
    except OSError as e:                             # 摘要寫不出來只影響寄信，不中斷產文
        logger.warning(f'⚠️ 無法寫入摘要 {target}：{e}')


def build_email(summary: Dict, sender: str, to: str) -> EmailMessage:
    msg = EmailMessage()
    msg['Subject'] = f'[籌碼官] 台股盤後 SEO 文章已產出 - {summary["date"]}'
    msg['From'] = sender
    msg['To'] = to
    msg.set_content('\n'.join([
        '盤後 SEO 文章已產出並推送到 main。',
        '',
        f'文章標題：{summary["title"]}',
        f'正文字數：約 {int(summary["body_chars"]):,} 字',
        f'BUY 上鎖檔數：{summary["buy_locked"]} 檔',
        f'官網文章連結：{summary["url"]}',
        '',
        '（官網由 Vercel 重新部署，連結可能需數分鐘後才能開啟）',
        '',
        f'— {SITE_NAME} 自動通知',
    ]), charset='utf-8')
    return msg


def run_notify() -> int:
    target = (os.getenv('EVENING_SUMMARY_PATH') or '').strip()
    if not target or not Path(target).is_file():
        logger.info('ℹ️ 本次沒有新文章摘要，不寄信')
        return 0
    summary = json.loads(Path(target).read_text(encoding='utf-8'))
    user = (os.getenv('GMAIL_USER') or '').strip()
    password = re.sub(r'\s', '', os.getenv('GMAIL_APP_PASSWORD') or '')   # 應用程式密碼常帶空格
    if not user or not password:
        raise RuntimeError('未設定 GMAIL_USER 或 GMAIL_APP_PASSWORD')
    msg = build_email(summary, user, NOTIFY_EMAIL_TO)
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=TIMEOUT) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    logger.info(f'📧 已寄出摘要信：{msg["Subject"]}')
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='開明體系 AI 行銷內容工廠')
    p.add_argument('--mode', required=True, choices=['morning', 'evening', 'notify'])
    args = p.parse_args(argv)
    try:
        if args.mode == 'notify':
            return run_notify()
        return run_morning() if args.mode == 'morning' else run_evening()
    except Exception as e:
        logger.error(f'❌ {args.mode} 失敗：{e}')
        notify_failure(args.mode, e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
