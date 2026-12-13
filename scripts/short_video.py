#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
晨間短影音影片渲染：腳本 JSON → 1080x1920 直式 mp4。

流程：edge-tts 台灣男聲配音 → PIL 產生影格（寶藍漸層、字卡輪播、逐句字幕）
     → 程式合成 96 BPM 溫和節奏 BGM（壓到旁白約 -22dB）→ ffmpeg 合成。

相依：pillow、edge-tts、ffmpeg / ffprobe（runner 內建）。BGM 只用標準函式庫合成，
不使用任何有版權的音樂素材。所有外部命令失敗都會 raise RuntimeError 並附錯誤摘要。
"""

import logging
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

logger = logging.getLogger('short_video')

WIDTH, HEIGHT = 1080, 1920
FPS = 30
RENDER_FPS = 10               # 影格以 10fps 產生，ffmpeg 再補到 30fps（靜態畫面足夠）
OPENING_SECONDS = 2.0
CTA_SECONDS = 2.0
CARD_FADE_SECONDS = 0.45
BPM = 96
BGM_RELATIVE_DB = -22.0       # BGM RMS 相對旁白 RMS
SAMPLE_RATE = 44100

BRAND = '開明體系台股量化情報專家'
CTA_PLAN = '3天免費試用・每月150次調用・US$6.6/月'
CTA_HINT = '連結在下方'
DISCLAIMER = '本內容為量化模型資訊整理與教育用途，不構成投資建議'

TTS_VOICES = ('zh-TW-YunJheNeural', 'zh-TW-HsiaoChenNeural')

# 寶藍漸層：深寶藍 → 亮寶藍
GRADIENT_TOP = (8, 32, 92)
GRADIENT_BOTTOM = (28, 84, 214)
WHITE = (255, 255, 255)
GOLD = (255, 205, 92)
LIGHT_BLUE = (170, 205, 255)

FONT_CANDIDATES = (
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
)


# ── 外部命令 ─────────────────────────────────────────────────────
def _run(cmd: Sequence[str], what: str, timeout: int = 300) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as e:
        raise RuntimeError(f'{what}：找不到命令 {cmd[0]}（{e}）') from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f'{what}：執行逾時（{timeout} 秒）') from e
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or '').strip()[-500:]
        raise RuntimeError(f'{what} 失敗（exit {proc.returncode}）：{tail}')
    return proc


def _probe_duration(path: Path) -> float:
    proc = _run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                 '-of', 'csv=p=0', str(path)], 'ffprobe 量測音檔長度', timeout=60)
    try:
        return float(proc.stdout.strip())
    except ValueError as e:
        raise RuntimeError(f'ffprobe 無法解析 {path} 的長度：{proc.stdout!r}') from e


# ── 配音（edge-tts）──────────────────────────────────────────────
def synthesize_voice(script: str, out_path: Path) -> Path:
    """用 edge-tts 合成旁白；男聲失敗時 fallback 女聲，兩者都失敗才 raise。"""
    errors = []
    for voice in TTS_VOICES:
        cmd = [sys.executable, '-m', 'edge_tts', '--voice', voice,
               '--text', script, '--write-media', str(out_path)]
        try:
            _run(cmd, f'edge-tts 配音（{voice}）', timeout=180)
        except RuntimeError as e:
            errors.append(str(e))
            logger.warning('edge-tts %s 失敗，嘗試下一個聲音：%s', voice, e)
            continue
        if out_path.exists() and out_path.stat().st_size > 0:
            logger.info('配音完成（%s）', voice)
            return out_path
        errors.append(f'edge-tts（{voice}）未產出音檔')
    raise RuntimeError('edge-tts 配音失敗：' + '；'.join(errors))


# ── 字型 ─────────────────────────────────────────────────────────
def _find_font() -> Tuple[Optional[str], int]:
    """回傳 (字型路徑, ttc index)；優先 Noto Sans CJK TC，找不到回傳 (None, 0)。"""
    paths = [p for p in FONT_CANDIDATES if Path(p).exists()]
    if not paths and shutil.which('fc-match'):
        try:
            proc = subprocess.run(['fc-match', '-f', '%{file}', 'Noto Sans CJK TC'],
                                  capture_output=True, text=True, timeout=15)
            found = proc.stdout.strip()
            if found and Path(found).exists():
                paths = [found]
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not paths:
        logger.warning('找不到 Noto Sans CJK 字型，改用 PIL 預設字型（中文可能無法顯示）')
        return None, 0
    from PIL import ImageFont
    for path in paths:
        for index in range(8):
            try:
                name = ImageFont.truetype(path, 40, index=index).getname()
            except Exception:
                break
            if 'TC' in ' '.join(name):
                return path, index
    return paths[0], 0


class _Fonts:
    def __init__(self):
        from PIL import ImageFont
        self._path, self._index = _find_font()
        self._cache = {}
        self._ImageFont = ImageFont

    def get(self, size: int):
        if size not in self._cache:
            if self._path:
                self._cache[size] = self._ImageFont.truetype(
                    self._path, size, index=self._index)
            else:
                self._cache[size] = self._ImageFont.load_default()
        return self._cache[size]


def _wrap(draw, text: str, font, max_width: int) -> List[str]:
    """逐字量測寬度斷行（中文無空格）；英數字串視為一體，不拆 26.23 / US$6.6。"""
    tokens = re.findall(r'[A-Za-z$]*[0-9][0-9.,%]*|[A-Za-z]+|.', text, re.S)
    lines, buf = [], ''
    for tok in tokens:
        if tok == '\n':
            lines.append(buf)
            buf = ''
            continue
        if buf and draw.textlength(buf + tok, font=font) > max_width:
            lines.append(buf)
            buf = tok
        else:
            buf += tok
    if buf:
        lines.append(buf)
    return lines or ['']


def _draw_centered(draw, lines: List[str], font, center_y: int, fill,
                   line_spacing: float = 1.25) -> None:
    line_h = int(font.size * line_spacing) if hasattr(font, 'size') else 40
    y = center_y - line_h * len(lines) // 2
    for line in lines:
        w = draw.textlength(line, font=font)
        draw.text(((WIDTH - w) / 2, y), line, font=font, fill=fill)
        y += line_h


# ── 背景與影格 ───────────────────────────────────────────────────
def _make_background():
    """寶藍垂直漸層 + 中央偏上柔和光暈，只算一次、每幀複製。"""
    from PIL import Image, ImageDraw, ImageFilter
    img = Image.new('RGB', (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        t = y / (HEIGHT - 1)
        color = tuple(int(a + (b - a) * t) for a, b in zip(GRADIENT_TOP, GRADIENT_BOTTOM))
        draw.line([(0, y), (WIDTH, y)], fill=color)
    glow = Image.new('RGB', (WIDTH, HEIGHT), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([WIDTH * 0.05, HEIGHT * 0.08, WIDTH * 0.95, HEIGHT * 0.55],
               fill=(36, 70, 140))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    from PIL import ImageChops
    return ImageChops.screen(img, glow)


def _split_sentences(script: str) -> List[str]:
    parts = re.findall(r'[^。！？!?]+[。！？!?]?', script.replace('\n', ''))
    return [p.strip() for p in parts if p.strip()] or [script.strip()]


def _timed_segments(items: Sequence[str], start: float, end: float) -> List[Tuple[float, float, str]]:
    """依字數比例把 items 分配到 [start, end] 時間軸。"""
    weights = [max(len(s), 1) for s in items]
    total = sum(weights)
    segments, t = [], start
    for item, w in zip(items, weights):
        dur = (end - start) * w / total
        segments.append((t, t + dur, item))
        t += dur
    if segments:
        segments[-1] = (segments[-1][0], end, segments[-1][2])
    return segments


def _blend(fg, bg, alpha: float):
    return tuple(int(f * alpha + b * (1 - alpha)) for f, b in zip(fg, bg))


_BG_CACHE = {}


def _breathed_background(background, t: float):
    """背景緩慢明暗呼吸（±2.5%、6 秒週期）；量化後快取，避免每幀全圖運算。"""
    level = round(0.025 * math.sin(2 * math.pi * t / 6.0) / 0.005)
    key = (id(background), level)
    if key not in _BG_CACHE:
        factor = 1.0 + level * 0.005
        _BG_CACHE[key] = background.point(lambda v: min(255, int(v * factor)))
    return _BG_CACHE[key]


def _render_frame(background, fonts: _Fonts, *, title: str, cards: List[str],
                  report_date: str, t: float, voice_seconds: float,
                  total_seconds: float, subtitle: str):
    from PIL import ImageDraw
    img = _breathed_background(background, t).copy()
    draw = ImageDraw.Draw(img)
    panel_bg = (16, 44, 110)      # 字卡面板（寶藍底上預先混好的深藍）
    subtitle_bg = (10, 30, 84)

    # 頁首：品牌名 + 日期
    _draw_centered(draw, [BRAND], fonts.get(46), 110, GOLD)
    _draw_centered(draw, [report_date], fonts.get(38), 175, LIGHT_BLUE)
    draw.line([(WIDTH * 0.18, 225), (WIDTH * 0.82, 225)], fill=GOLD, width=3)

    in_cta = t >= voice_seconds
    if in_cta:
        _draw_centered(draw, ['開明體系'], fonts.get(96), 640, WHITE)
        _draw_centered(draw, _wrap(draw, CTA_PLAN, fonts.get(56), WIDTH - 160),
                       fonts.get(56), 860, GOLD)
        _draw_centered(draw, [CTA_HINT], fonts.get(52), 1010, WHITE)
        _draw_centered(draw, _wrap(draw, DISCLAIMER, fonts.get(34), WIDTH - 200),
                       fonts.get(34), 1560, LIGHT_BLUE)
    elif t < OPENING_SECONDS:
        lines = _wrap(draw, title, fonts.get(92), WIDTH - 140)
        _draw_centered(draw, lines, fonts.get(92), 820, WHITE, line_spacing=1.3)
    else:
        # 字卡輪播：淡入後停留，時間依旁白剩餘長度平均分配
        card_span = max(voice_seconds - OPENING_SECONDS, 1.0)
        idx = min(int((t - OPENING_SECONDS) / card_span * len(cards)), len(cards) - 1)
        card_start = OPENING_SECONDS + card_span * idx / len(cards)
        fade = min(1.0, max(0.0, (t - card_start) / CARD_FADE_SECONDS))
        draw.rounded_rectangle([70, 470, WIDTH - 70, 1130], radius=42,
                               fill=_blend(panel_bg, (28, 84, 214), fade),
                               outline=_blend(GOLD, panel_bg, fade), width=3)
        _draw_centered(draw, [f'重點 {idx + 1} / {len(cards)}'], fonts.get(42),
                       570, _blend(GOLD, panel_bg, fade))
        lines = _wrap(draw, cards[idx], fonts.get(80), WIDTH - 260)
        _draw_centered(draw, lines, fonts.get(80), 830,
                       _blend(WHITE, panel_bg, fade), line_spacing=1.3)
        # 進度點
        dot_y, spacing = 1210, 56
        start_x = WIDTH / 2 - spacing * (len(cards) - 1) / 2
        for i in range(len(cards)):
            cx = start_x + spacing * i
            fill = GOLD if i == idx else (140, 170, 225)
            r = 13 if i == idx else 9
            draw.ellipse([cx - r, dot_y - r, cx + r, dot_y + r], fill=fill)

    # 逐句字幕（CTA 段不顯示）
    if subtitle and not in_cta:
        font = fonts.get(50)
        lines = _wrap(draw, subtitle, font, WIDTH - 170)
        line_h = 66
        box_h = line_h * len(lines) + 44
        box_y = HEIGHT - 190 - box_h
        draw.rounded_rectangle([55, box_y, WIDTH - 55, box_y + box_h], radius=28,
                               fill=subtitle_bg)
        _draw_centered(draw, lines, font, box_y + box_h // 2, WHITE,
                       line_spacing=line_h / 50)

    # 底部進度條
    progress = min(1.0, t / total_seconds) if total_seconds > 0 else 0.0
    draw.rectangle([0, HEIGHT - 14, WIDTH, HEIGHT], fill=(90, 130, 200))
    draw.rectangle([0, HEIGHT - 14, WIDTH * progress, HEIGHT], fill=GOLD)
    return img


# ── BGM 合成（標準函式庫，無版權素材）────────────────────────────
# C–G–Am–F 和弦（根音頻率, 三和弦頻率）
_CHORDS = [
    (130.81, (261.63, 329.63, 392.00)),   # C
    (98.00, (246.94, 293.66, 392.00)),    # G
    (110.00, (261.63, 329.63, 440.00)),   # Am
    (87.31, (220.00, 261.63, 349.23)),    # F
]


def _bgm_samples(duration: float) -> List[float]:
    """96 BPM：每拍柔和低音脈衝（強弱交替）＋反拍輕 tick＋和弦墊（每和弦 8 拍）。"""
    beat = 60.0 / BPM
    n = int(duration * SAMPLE_RATE)
    samples = [0.0] * n
    chord_len = beat * 8
    for i in range(n):
        t = i / SAMPLE_RATE
        chord_idx = int(t / chord_len) % len(_CHORDS)
        root, tones = _CHORDS[chord_idx]
        # 和弦墊：切換時 0.8 秒交叉淡化
        pos_in_chord = t % chord_len
        fade = min(1.0, pos_in_chord / 0.8)
        prev_root, prev_tones = _CHORDS[chord_idx - 1]
        pad = 0.0
        for f in tones:
            pad += math.sin(2 * math.pi * f * t)
        pad *= fade
        if fade < 1.0:
            prev = sum(math.sin(2 * math.pi * f * t) for f in prev_tones)
            pad += prev * (1.0 - fade)
        value = pad * 0.055
        # 低音脈衝：每拍一記，指數衰減，強弱交替
        beat_pos = t % beat
        beat_idx = int(t / beat)
        strength = 1.0 if beat_idx % 2 == 0 else 0.65
        value += strength * 0.5 * math.exp(-beat_pos * 9.0) * math.sin(
            2 * math.pi * root * beat_pos)
        # 反拍輕 tick
        tick_pos = (t + beat / 2) % beat
        if tick_pos < 0.05:
            value += 0.05 * math.exp(-tick_pos * 90.0) * math.sin(
                2 * math.pi * 6000 * tick_pos)
        samples[i] = value
    return samples


def _rms(samples: Sequence[float]) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def _write_wav(path: Path, samples: Sequence[float]) -> None:
    peak = max((abs(s) for s in samples), default=0.0)
    scale = 0.95 / peak if peak > 0.95 else 1.0
    frames = b''.join(struct.pack('<h', int(max(-1.0, min(1.0, s * scale)) * 32767))
                       for s in samples)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(frames)


def _voice_rms(voice_path: Path, tmp_dir: Path) -> float:
    """把旁白解碼成 wav 後量 RMS，作為 BGM 音量基準。"""
    wav_path = tmp_dir / 'voice_rms.wav'
    _run(['ffmpeg', '-y', '-v', 'error', '-i', str(voice_path),
          '-ac', '1', '-ar', str(SAMPLE_RATE), str(wav_path)],
         'ffmpeg 解碼旁白量測音量', timeout=120)
    with wave.open(str(wav_path), 'rb') as wf:
        raw = wf.readframes(wf.getnframes())
    count = len(raw) // 2
    if count == 0:
        raise RuntimeError('旁白音檔沒有內容')
    values = struct.unpack(f'<{count}h', raw[:count * 2])
    return _rms([v / 32768.0 for v in values])


# ── 主入口 ───────────────────────────────────────────────────────
def render_short_video(title: str, cards: Sequence[str], script: str,
                       report_date: str, out_path, voice_path=None) -> Path:
    """
    產出晨間短影音 mp4（1080x1920、30fps、H.264+AAC）。

    voice_path 僅供測試／離線時注入現成旁白音檔；正式流程留空，走 edge-tts。
    """
    title = (title or '').strip()
    script = (script or '').strip()
    card_list = [str(c).strip() for c in (cards or []) if str(c).strip()][:5]
    if not title or not script or not card_list:
        raise ValueError('title、script 與至少一張字卡不可為空')
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        raise RuntimeError('找不到 ffmpeg / ffprobe，無法合成影片')
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix='short-video-') as tmp:
        tmp_dir = Path(tmp)
        voice = Path(voice_path) if voice_path else synthesize_voice(
            script, tmp_dir / 'voice.mp3')
        if not voice.exists() or voice.stat().st_size == 0:
            raise RuntimeError(f'旁白音檔不存在或為空：{voice}')
        voice_seconds = _probe_duration(voice)
        total_seconds = voice_seconds + CTA_SECONDS

        # BGM：合成後依旁白 RMS 精確壓到約 -22dB
        bgm = _bgm_samples(total_seconds)
        target_rms = _voice_rms(voice, tmp_dir) * 10 ** (BGM_RELATIVE_DB / 20.0)
        bgm_rms = _rms(bgm)
        if bgm_rms > 0:
            gain = target_rms / bgm_rms
            bgm = [s * gain for s in bgm]
        bgm_path = tmp_dir / 'bgm.wav'
        _write_wav(bgm_path, bgm)

        background = _make_background()
        fonts = _Fonts()
        sentences = _split_sentences(script)
        subtitle_segments = _timed_segments(sentences, 0.0, voice_seconds)

        def subtitle_at(t: float) -> str:
            for start, end, text in subtitle_segments:
                if start <= t < end:
                    return text
            return ''

        fade_out_start = max(total_seconds - 2.5, 0.0)
        cmd = [
            'ffmpeg', '-y', '-v', 'error',
            '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{WIDTH}x{HEIGHT}',
            '-r', str(RENDER_FPS), '-i', '-',
            '-i', str(voice),
            '-i', str(bgm_path),
            '-filter_complex',
            (f'[1:a]aresample={SAMPLE_RATE},apad[voice];'
             f'[2:a]aresample={SAMPLE_RATE},afade=t=in:st=0:d=1.5,'
             f'afade=t=out:st={fade_out_start:.2f}:d=2.5[bgm];'
             f'[voice][bgm]amix=inputs=2:duration=longest:normalize=0[aout]'),
            '-map', '0:v', '-map', '[aout]',
            '-vf', f'fps={FPS},format=yuv420p',
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21',
            '-c:a', 'aac', '-b:a', '160k',
            '-t', f'{total_seconds:.2f}',
            '-movflags', '+faststart',
            str(out),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            frame_count = int(math.ceil(total_seconds * RENDER_FPS))
            for i in range(frame_count):
                t = i / RENDER_FPS
                frame = _render_frame(
                    background, fonts, title=title, cards=card_list,
                    report_date=str(report_date), t=t,
                    voice_seconds=voice_seconds, total_seconds=total_seconds,
                    subtitle=subtitle_at(t))
                proc.stdin.write(frame.tobytes())
            proc.stdin.close()
        except (BrokenPipeError, OSError) as e:
            proc.kill()
            err = proc.stderr.read().decode('utf-8', 'replace')[-500:] if proc.stderr else ''
            raise RuntimeError(f'ffmpeg 合成影片失敗：{e} {err}') from e
        stderr = proc.stderr.read().decode('utf-8', 'replace') if proc.stderr else ''
        if proc.wait(timeout=300) != 0:
            raise RuntimeError(f'ffmpeg 合成影片失敗：{stderr.strip()[-500:]}')

    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(f'影片未產出：{out}')
    logger.info('短影音影片完成：%s（%.1f 秒）', out, total_seconds)
    return out
