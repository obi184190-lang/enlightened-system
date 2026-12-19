-- 開明體系 Supabase 資料表
-- 在 Supabase Dashboard → SQL Editor 執行一次即可（可重複執行）

-- 《國際台股聯動日報》完整 Markdown
create table if not exists public.daily_macro_reports (
  id            bigint generated always as identity primary key,
  report_date   date        not null,
  session_type  text        not null default 'morning',
  full_markdown text        not null,
  created_at    timestamptz not null default now(),
  unique (report_date, session_type)   -- 同日同時段重跑時覆蓋
);

-- 《股票監控摘要》各檔最新數據（每檔一列）
create table if not exists public.stock_monitor_signals (
  stock_code      text primary key,    -- upsert 衝突鍵
  stock_name      text,
  signal          text,
  confidence      numeric,
  price           numeric,
  ma20            numeric,
  ma50            numeric,
  rsi             numeric,
  macd_status     text,
  vol_ratio       numeric,
  foreign_net_buy bigint,
  chip_rating     text,
  data_date       date,
  foreign_data_date date,  -- T86 外資資料日期（可能早於 data_date，勿冒充當日）
  target_price    numeric,
  stop_loss       numeric,
  updated_at      timestamptz not null default now()
);

-- RLS：anon / publishable 金鑰只能讀；寫入只靠 service_role / sb_secret_（會略過 RLS）
alter table public.daily_macro_reports   enable row level security;
alter table public.stock_monitor_signals enable row level security;

drop policy if exists "anon read" on public.daily_macro_reports;
create policy "anon read" on public.daily_macro_reports
  for select to anon, authenticated using (true);

drop policy if exists "anon read" on public.stock_monitor_signals;
create policy "anon read" on public.stock_monitor_signals
  for select to anon, authenticated using (true);

-- ------------------------------------------------------------
-- ai_swing_candidates：SniperHunter_Core.py 每日海選前 5 名
-- 以 (scan_date, code) upsert；只用 service_role 寫入，不開放 anon 讀取
-- ------------------------------------------------------------
create table if not exists public.ai_swing_candidates (
  scan_date              date not null,
  code                   text not null,
  name                   text,
  close_price            numeric,
  roe_pct                numeric,
  fcf_million            numeric,
  pe                     numeric,
  pb                     numeric,
  drawdown_52w_pct       numeric,
  atr_pct                numeric,
  vol_ratio              numeric,
  chip_net_lots          bigint,
  filter_summary         text,
  suggested_shares       integer,
  est_cost               bigint,
  stop_loss_price        numeric,
  trailing_trigger_price numeric,
  score                  numeric,
  created_at             timestamptz not null default now(),
  primary key (scan_date, code)
);
alter table public.ai_swing_candidates enable row level security;

-- 《盤後波段戰情室》持股部位（Phase 3）
-- 進場後新增一列，出場後把 active 改成 false。
-- 不開放 anon 讀取：只有 service_role / sb_secret_ 金鑰（GitHub Actions）能讀寫
create table if not exists public.swing_positions (
  id          bigint generated always as identity primary key,
  stock_code  text        not null,
  stock_name  text,
  entry_price numeric     not null,          -- 成交均價
  shares      integer     not null,          -- 股數（1 張 = 1000）
  entry_date  date        not null,          -- 移動停利從這天起算最高收盤
  active      boolean     not null default true,
  note        text,
  created_at  timestamptz not null default now()
);
alter table public.swing_positions enable row level security;

-- 既有資料庫補欄位（可重複執行）
alter table public.stock_monitor_signals add column if not exists foreign_data_date date;
