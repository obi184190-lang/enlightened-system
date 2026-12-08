#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開明體系 Phase 1 —— 帳戶與資金風控憲法

從 risk_rules.yaml 載入風控規則，提供：
  - 硬停損價／移動停利價計算
  - 依每檔預算換算建議張數
  - 持有部位（positions.yaml）的出場判斷與違規檢查
  - 新 BUY 訊號的檔數上限與預算檢查
  - Telegram 訊息用的文字片段

本模組不依賴 yfinance / 網路，方便單元測試。
"""

import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_PATH = REPO_ROOT / 'risk_rules.yaml'
DEFAULT_POSITIONS_PATH = REPO_ROOT / 'positions.yaml'

# 憲法硬性上下限：設定檔只能在這個範圍內調整，超出就拒絕啟動
HARD_LIMITS = {
    'hard_stop_loss_pct': (-0.10, -0.03),   # 停損不得寬於 -10%，也不得緊於 -3%
    'core_pool_ratio': (0.10, 1.00),
    'max_positions': (1, 10),
    'trailing_trigger_pct': (0.03, 1.00),
    'trailing_drawdown_pct': (0.02, 0.30),
}
FORBIDDEN_FLAGS = ('allow_margin', 'allow_short', 'allow_day_trade')

EPS = 1e-9


def tick_size(price: float) -> float:
    """台股升降單位"""
    if price < 10:
        return 0.01
    if price < 50:
        return 0.05
    if price < 100:
        return 0.1
    if price < 500:
        return 0.5
    if price < 1000:
        return 1.0
    return 5.0


def round_tick_up(price: float) -> float:
    """往上取到合法跳動單位：停損價往上取，確保實際虧損不超過設定值"""
    t = tick_size(price)
    return round(math.ceil(price / t - EPS) * t, 2)

# 出場動作
HOLD = 'HOLD'
STOP_LOSS = 'STOP_LOSS'
TRAIL_EXIT = 'TRAIL_EXIT'


class RiskRuleError(ValueError):
    """設定檔違反風控憲法"""


@dataclass(frozen=True)
class RiskRules:
    total_capital: float
    core_pool_ratio: float
    max_positions: int
    lot_size: int
    allow_margin: bool
    allow_short: bool
    allow_day_trade: bool
    hard_stop_loss_pct: float
    trailing_trigger_pct: float
    trailing_drawdown_pct: float

    @property
    def per_position_budget(self) -> int:
        """每檔預算（元，無條件捨去）"""
        return int(self.total_capital * self.core_pool_ratio / self.max_positions)

    # ---------- 價位計算 ----------
    # 價位皆往上取到升降單位，可直接填入券商條件單
    def stop_loss_price(self, entry_price: float) -> float:
        return round_tick_up(entry_price * (1 + self.hard_stop_loss_pct))

    def trailing_trigger_price(self, entry_price: float) -> float:
        return round_tick_up(entry_price * (1 + self.trailing_trigger_pct))

    def trailing_stop_price(self, peak_price: float) -> float:
        return round_tick_up(peak_price * (1 - self.trailing_drawdown_pct))

    # ---------- 部位大小 ----------
    def suggested_shares(self, price: float) -> int:
        """每檔預算內可買的整張股數；連一張都買不起回傳 0"""
        if price <= 0:
            return 0
        lots = math.floor(self.per_position_budget / (price * self.lot_size) + EPS)
        return int(lots * self.lot_size)


def _require(d: Dict, key: str, section: str):
    if key not in d:
        raise RiskRuleError(f'risk_rules.yaml 缺少 {section}.{key}')
    return d[key]


def _check_range(name: str, value: float):
    lo, hi = HARD_LIMITS[name]
    if not (lo - EPS <= value <= hi + EPS):
        raise RiskRuleError(f'{name}={value} 超出憲法允許範圍 [{lo}, {hi}]')


def parse_rules(data: Dict) -> RiskRules:
    if not isinstance(data, dict):
        raise RiskRuleError('risk_rules.yaml 格式錯誤')
    capital = data.get('capital') or {}
    account = data.get('account') or {}
    exit_ = data.get('exit') or {}

    for flag in FORBIDDEN_FLAGS:
        if account.get(flag, False) is not False:
            raise RiskRuleError(f'account.{flag} 必須為 false：風控憲法禁止融資、融券與當沖')

    # 實際資金不進 repo（公開）：GitHub Secret ACCOUNT_CAPITAL 優先於設定檔預設值
    total = os.getenv('ACCOUNT_CAPITAL') or _require(capital, 'total', 'capital')
    rules = RiskRules(
        total_capital=float(total),
        core_pool_ratio=float(_require(capital, 'core_pool_ratio', 'capital')),
        max_positions=int(_require(capital, 'max_positions', 'capital')),
        lot_size=int(capital.get('lot_size', 1000)),
        allow_margin=False,
        allow_short=False,
        allow_day_trade=False,
        hard_stop_loss_pct=float(_require(exit_, 'hard_stop_loss_pct', 'exit')),
        trailing_trigger_pct=float(_require(exit_, 'trailing_trigger_pct', 'exit')),
        trailing_drawdown_pct=float(_require(exit_, 'trailing_drawdown_pct', 'exit')),
    )

    if rules.total_capital <= 0:
        raise RiskRuleError('capital.total 必須大於 0')
    if rules.lot_size <= 0:
        raise RiskRuleError('capital.lot_size 必須大於 0')
    _check_range('core_pool_ratio', rules.core_pool_ratio)
    _check_range('max_positions', rules.max_positions)
    _check_range('hard_stop_loss_pct', rules.hard_stop_loss_pct)
    _check_range('trailing_trigger_pct', rules.trailing_trigger_pct)
    _check_range('trailing_drawdown_pct', rules.trailing_drawdown_pct)
    return rules


def load_rules(path: Optional[os.PathLike] = None) -> RiskRules:
    """讀取並驗證風控憲法；檔案不存在或違規都直接丟例外（寧可不推播，也不推錯誤停損價）"""
    p = Path(path or os.getenv('RISK_RULES_PATH') or DEFAULT_RULES_PATH)
    with open(p, 'r', encoding='utf-8') as f:
        return parse_rules(yaml.safe_load(f))


# ============================================================
# 持有部位
# ============================================================

@dataclass
class Position:
    code: str
    entry_price: float
    shares: int
    entry_date: Optional[date] = None
    margin: bool = False
    name: str = ''

    @property
    def cost(self) -> float:
        return self.entry_price * self.shares


def _to_date(v) -> Optional[date]:
    if v is None or v == '':
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v), '%Y-%m-%d').date()


def parse_positions(data) -> List[Position]:
    items = (data or {}).get('positions') or [] if isinstance(data, dict) else (data or [])
    out = []
    for i, it in enumerate(items):
        try:
            out.append(Position(
                code=str(it.get('code') or it['stock_code']).strip(),
                entry_price=float(it['entry_price']),
                shares=int(it['shares']),
                entry_date=_to_date(it.get('entry_date')),
                margin=bool(it.get('margin', False)),
                name=str(it.get('name') or it.get('stock_name') or ''),
            ))
        except (KeyError, TypeError, ValueError) as e:
            raise RiskRuleError(f'positions.yaml 第 {i + 1} 筆格式錯誤: {e}')
    return out


def load_positions(path: Optional[os.PathLike] = None) -> List[Position]:
    """
    讀取本機 positions.yaml（已列入 .gitignore，不進公開 repo）；檔案不存在視為空倉。
    GitHub Actions 上的持股來源是 Supabase swing_positions 或 Secret POSITIONS_JSON，
    由 stock_monitor.load_positions_from_sources() 處理後交給 parse_positions。
    """
    p = Path(path or os.getenv('POSITIONS_PATH') or DEFAULT_POSITIONS_PATH)
    if not p.exists():
        return []
    with open(p, 'r', encoding='utf-8') as f:
        return parse_positions(yaml.safe_load(f))


@dataclass
class PositionStatus:
    action: str                       # HOLD / STOP_LOSS / TRAIL_EXIT
    pnl_pct: float                    # 報酬率（小數）
    stop_loss_price: float            # 硬停損價
    trailing_trigger_price: float     # 移動停利啟動價
    trailing_active: bool
    trailing_stop_price: Optional[float]
    effective_stop_price: float       # 目前應掛的停損／停利價（取較高者）


def evaluate_position(rules: RiskRules, entry_price: float, current_price: float,
                      peak_price: Optional[float] = None) -> PositionStatus:
    """
    判斷持有部位的出場動作。
    peak_price：進場後的最高收盤價（未提供則以 max(進場價, 現價) 代替）。
    硬停損優先：跌到 -8%（含）就是 STOP_LOSS。
    """
    if entry_price <= 0:
        raise RiskRuleError('entry_price 必須大於 0')
    peak = max(entry_price, current_price, peak_price or 0)
    pnl = current_price / entry_price - 1
    stop = rules.stop_loss_price(entry_price)
    trigger = rules.trailing_trigger_price(entry_price)

    trailing_active = peak / entry_price - 1 >= rules.trailing_trigger_pct - EPS
    trail_stop = rules.trailing_stop_price(peak) if trailing_active else None
    effective = max(stop, trail_stop) if trail_stop is not None else stop

    if pnl <= rules.hard_stop_loss_pct + EPS or current_price <= stop + EPS:
        action = STOP_LOSS
    elif trailing_active and current_price <= trail_stop + EPS:
        action = TRAIL_EXIT
    else:
        action = HOLD

    return PositionStatus(action, pnl, stop, trigger, trailing_active, trail_stop, effective)


def position_violations(rules: RiskRules, positions: List[Position],
                        budget_tolerance: float = 0.05) -> Dict[str, List[str]]:
    """
    檢查持有部位本身是否違憲。回傳 {code: [違規說明]}，
    另以 '_portfolio' 為鍵放整體違規（例如檔數超過上限）。
    """
    out: Dict[str, List[str]] = {}
    budget = rules.per_position_budget
    for p in positions:
        v = []
        if p.margin:
            v.append('使用融資（憲法禁止）')
        if p.cost > budget * (1 + budget_tolerance):
            v.append(f'持股成本 {p.cost:,.0f} 超過每檔預算 {budget:,}')
        if v:
            out[p.code] = v
    if len(positions) > rules.max_positions:
        out['_portfolio'] = [f'持有 {len(positions)} 檔，超過上限 {rules.max_positions} 檔']
    total_cost = sum(p.cost for p in positions)
    pool = rules.total_capital * rules.core_pool_ratio
    if total_cost > pool * (1 + budget_tolerance):
        out.setdefault('_portfolio', []).append(
            f'總持股成本 {total_cost:,.0f} 超過核心池 {pool:,.0f}')
    return out


# ============================================================
# 新進場訊號
# ============================================================

def buy_signal_check(rules: RiskRules, price: float) -> Dict:
    """回傳單一 BUY 訊號的風控計畫與違規"""
    shares = rules.suggested_shares(price)
    violations = []
    if shares == 0:
        violations.append(
            f'一張 {price * rules.lot_size:,.0f} 元超過每檔預算 {rules.per_position_budget:,} 元，不得進場')
    return {
        'shares': shares,
        'est_cost': round(shares * price),
        'stop_loss_price': rules.stop_loss_price(price),
        'trailing_trigger_price': rules.trailing_trigger_price(price),
        'violations': violations,
    }


def allocate_buy_slots(rules: RiskRules, buy_codes_by_confidence: List[str],
                       held_codes: List[str]) -> Dict[str, Optional[str]]:
    """
    依信心度排序的 BUY 代號，配給剩餘可用檔數。
    回傳 {code: None 表示可進場 / 字串為不得進場原因}。
    已持有的代號不佔新名額（視為加碼，交由人工判斷）。
    """
    held = set(held_codes)
    slots = max(rules.max_positions - len(held), 0)
    result: Dict[str, Optional[str]] = {}
    for code in buy_codes_by_confidence:
        if code in held:
            result[code] = '已持有，不重複進場'
        elif slots > 0:
            result[code] = None
            slots -= 1
        else:
            result[code] = f'已達最多 {rules.max_positions} 檔上限，不得新增'
    return result


# ============================================================
# Telegram 文字
# ============================================================

def format_constitution_header(rules: RiskRules) -> str:
    return (
        '🛡️ 風控憲法\n'
        f' • 純現股｜禁融資｜禁當沖\n'
        f' • 最多 {rules.max_positions} 檔，每檔上限 ${rules.per_position_budget:,}\n'
        f' • 硬停損 {rules.hard_stop_loss_pct:.0%}｜'
        f'+{rules.trailing_trigger_pct:.0%} 啟動移動停利｜回檔 {rules.trailing_drawdown_pct:.0%} 出清\n'
    )


def format_buy_plan(rules: RiskRules, plan: Dict, slot_block: Optional[str] = None) -> str:
    lines = ['']
    if plan['shares'] > 0:
        lines.append(f"📐 建議 {plan['shares'] // rules.lot_size} 張（約 ${plan['est_cost']:,}）")
    lines.append(f"🛑 硬停損: {plan['stop_loss_price']:.2f} ({rules.hard_stop_loss_pct:.0%})")
    lines.append(f"🎯 移動停利啟動: {plan['trailing_trigger_price']:.2f} "
                 f"(+{rules.trailing_trigger_pct:.0%}，之後自高點回檔 {rules.trailing_drawdown_pct:.0%} 出清)")
    reasons = list(plan['violations'])
    if slot_block:
        reasons.append(slot_block)
    for r in reasons:
        lines.append(f'⛔ 風控違規: {r}')
    return '\n'.join(lines) + '\n'


_ACTION_TEXT = {
    HOLD: '✅ 續抱',
    STOP_LOSS: '🛑 觸及硬停損，明日開盤無條件出場',
    TRAIL_EXIT: '💰 觸及移動停利，明日出清',
}


def format_position_line(rules: RiskRules, pos: Position, current_price: float,
                         status: PositionStatus, violations: List[str]) -> str:
    title = f'{pos.code} {pos.name}'.strip()
    s = (f'{_ACTION_TEXT[status.action]}  {title}\n'
         f' • 成本 {pos.entry_price:.2f} → 現價 {current_price:.2f} ({status.pnl_pct:+.1%})\n'
         f' • 硬停損 {status.stop_loss_price:.2f}')
    if status.trailing_active:
        s += f'｜移動停利 {status.trailing_stop_price:.2f}（已啟動）'
    else:
        s += f'｜移動停利啟動 {status.trailing_trigger_price:.2f}'
    s += f'\n • 條件單停損價: {status.effective_stop_price:.2f}\n'
    for v in violations:
        s += f'⛔ 風控違規: {v}\n'
    return s
