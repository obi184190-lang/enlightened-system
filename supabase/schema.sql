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
