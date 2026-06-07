-- RouteMind Supabase Schema Migration
-- Run this in your Supabase SQL Editor: https://supabase.com/dashboard/project/_/sql

-- ============================================================
-- 1. VESSELS table
-- ============================================================
create table if not exists public.vessels (
  id             text primary key,
  vessel         text not null,
  status         text not null default 'normal' check (status in ('normal', 'warning', 'critical')),
  eta            text,
  cargo          text,
  origin         jsonb not null,
  destination    jsonb not null,
  waypoints      jsonb default '[]'::jsonb,
  distance_total float default 0,
  distance_covered float default 0,
  risk_score     int default 0 check (risk_score >= 0 and risk_score <= 100),
  name           text,
  created_at     timestamp with time zone default now(),
  updated_at     timestamp with time zone default now()
);

-- Auto-update updated_at on any row change
create or replace function public.handle_updated_at()
returns trigger as $$
begin
  new.updated_at = now();
  return new;
end;
$$ language plpgsql;

drop trigger if exists vessels_updated_at on public.vessels;
create trigger vessels_updated_at
  before update on public.vessels
  for each row execute procedure public.handle_updated_at();

-- ============================================================
-- 2. ALERTS table
-- ============================================================
create table if not exists public.alerts (
  id              text primary key default gen_random_uuid()::text,
  type            text not null check (type in ('weather', 'conflict', 'traffic', 'piracy', 'system')),
  severity        text not null check (severity in ('low', 'medium', 'high', 'critical')),
  region          text,
  title           text not null,
  description     text,
  affected_routes jsonb default '[]'::jsonb,
  acknowledged    boolean default false,
  created_at      timestamp with time zone default now()
);

-- Index for fast recent-first queries
create index if not exists alerts_created_at_idx on public.alerts(created_at desc);
create index if not exists alerts_acknowledged_idx on public.alerts(acknowledged);

-- ============================================================
-- 3. SYSTEM_CONFIG table
-- ============================================================
create table if not exists public.system_config (
  key        text primary key,
  value      jsonb not null,
  updated_at timestamp with time zone default now()
);

drop trigger if exists system_config_updated_at on public.system_config;
create trigger system_config_updated_at
  before update on public.system_config
  for each row execute procedure public.handle_updated_at();

-- ============================================================
-- 4. PREDICTION_LOGS table (create if it doesn't exist)
-- ============================================================
create table if not exists public.prediction_logs (
  id                text primary key default gen_random_uuid()::text,
  route_id          text,
  risk_score        float default 0,
  confidence        float default 0,
  recommendation    text,
  reasoning         text,
  raw_data          jsonb,
  alternative_route jsonb,
  created_at        timestamp with time zone default now()
);

create index if not exists prediction_logs_created_at_idx on public.prediction_logs(created_at desc);
create index if not exists prediction_logs_route_id_idx on public.prediction_logs(route_id);

-- ============================================================
-- 5. SEED: Default system config
-- ============================================================
insert into public.system_config (key, value) values
  ('risk_weights', '{"weather": 0.28, "traffic": 0.22, "news": 0.15, "distance": 0.20, "duration": 0.15}'::jsonb),
  ('thresholds', '{"reroute_risk": 70, "min_confidence": 85}'::jsonb),
  ('alert_rules', '{"weather": true, "conflict": true, "traffic": true, "piracy": true}'::jsonb)
on conflict (key) do nothing;

-- ============================================================
-- 6. SEED: Initial vessels
-- ============================================================
insert into public.vessels (id, vessel, status, eta, cargo, origin, destination, waypoints, distance_total, distance_covered, risk_score, name)
values
  (
    'route-2', 'EVER GIVEN II',
    'normal', 'Oct 15', 'Electronics',
    '{"name":"Shanghai, China","lat":31.23,"lng":121.47}'::jsonb,
    '{"name":"Rotterdam, Netherlands","lat":51.92,"lng":4.47}'::jsonb,
    '[{"lat":31.23,"lng":121.47},{"lat":1.35,"lng":103.81},{"lat":6.93,"lng":79.84},{"lat":12.0,"lng":50.0},{"lat":26.0,"lng":55.0},{"lat":51.92,"lng":4.47}]'::jsonb,
    14000, 6400, 25, 'Asia-EU Priority'
  ),
  (
    'route-3', 'MSC OSCAR',
    'normal', 'Oct 12', 'Machinery',
    '{"name":"New York, USA","lat":40.65,"lng":-74.04}'::jsonb,
    '{"name":"Southampton, UK","lat":50.88,"lng":-1.39}'::jsonb,
    '[{"lat":40.65,"lng":-74.04},{"lat":45.0,"lng":-40.0},{"lat":50.88,"lng":-1.39}]'::jsonb,
    5500, 2200, 15, 'Transatlantic Fast'
  ),
  (
    'route-4', 'OOCL HONG KONG',
    'normal', 'Oct 18', 'Textiles',
    '{"name":"Singapore","lat":1.35,"lng":103.81}'::jsonb,
    '{"name":"Barcelona, Spain","lat":41.38,"lng":2.17}'::jsonb,
    '[{"lat":1.35,"lng":103.81},{"lat":12.0,"lng":60.0},{"lat":31.2,"lng":29.9},{"lat":41.38,"lng":2.17}]'::jsonb,
    9800, 4100, 20, 'Med Express'
  )
on conflict (id) do nothing;

-- ============================================================
-- 7. SEED: Initial alerts
-- ============================================================
insert into public.alerts (id, type, severity, region, title, description, affected_routes)
values
  (
    'alert-init-1', 'weather', 'high', 'North Atlantic',
    'Storm System Developing',
    'A developing low-pressure system in the North Atlantic may affect transatlantic shipping lanes over the next 72 hours.',
    '["route-3"]'::jsonb
  ),
  (
    'alert-init-2', 'conflict', 'critical', 'Red Sea',
    'Heightened Houthi Activity',
    'Increased drone and missile activity reported in the southern Red Sea corridor. All vessels advised to consider Cape of Good Hope rerouting.',
    '["route-2"]'::jsonb
  ),
  (
    'alert-init-3', 'traffic', 'medium', 'Suez Canal',
    'Elevated Canal Congestion',
    'Vessel queuing at Suez Canal anchorage has increased. Estimated additional transit delay of 6-12 hours.',
    '["route-2","route-4"]'::jsonb
  )
on conflict (id) do nothing;

-- ============================================================
-- 8. Enable Row Level Security (optional but recommended)
-- ============================================================
-- Uncomment if you want RLS (requires auth setup):
-- alter table public.vessels enable row level security;
-- alter table public.alerts enable row level security;
-- alter table public.system_config enable row level security;
-- alter table public.prediction_logs enable row level security;

-- Grant anon read access (adjust as needed for your security model)
grant select, insert, update on public.vessels to anon;
grant select, insert, update on public.alerts to anon;
grant select, insert, update on public.system_config to anon;
grant select, insert on public.prediction_logs to anon;
