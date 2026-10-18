-- 002: слой raw — данные «как есть» из источников, только добавление (append-only).
-- Каждая запись хранит исходный payload, хэш содержимого и ссылку на загрузку (load_id).
-- Уникальность по record_hash обеспечивает идемпотентность: повторная загрузка тех же
-- данных не создаёт дублей, а изменённая в источнике запись сохраняется как новая версия.

CREATE SCHEMA IF NOT EXISTS raw;

-- Результаты сыгранных матчей АПЛ (football-data.co.uk, CSV по сезонам)
CREATE TABLE IF NOT EXISTS raw.fd_results (
    id           bigserial PRIMARY KEY,
    season       text   NOT NULL,
    match_date   text,
    home_team    text,
    away_team    text,
    payload      jsonb  NOT NULL,
    record_hash  text   NOT NULL UNIQUE,
    source_url   text   NOT NULL,
    landing_file text,
    load_id      bigint NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at    timestamptz NOT NULL DEFAULT now()
);

-- Календарь предстоящих матчей (football-data.co.uk, fixtures.csv)
CREATE TABLE IF NOT EXISTS raw.fd_fixtures (
    id           bigserial PRIMARY KEY,
    match_date   text,
    home_team    text,
    away_team    text,
    payload      jsonb  NOT NULL,
    record_hash  text   NOT NULL UNIQUE,
    source_url   text   NOT NULL,
    landing_file text,
    load_id      bigint NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at    timestamptz NOT NULL DEFAULT now()
);

-- Погода по координатам стадиона (Open-Meteo, JSON API): архив и прогноз
CREATE TABLE IF NOT EXISTS raw.weather_daily (
    id             bigserial PRIMARY KEY,
    location_key   text    NOT NULL,          -- 'lat,lon' стадиона
    obs_date       date    NOT NULL,
    kind           text    NOT NULL CHECK (kind IN ('archive', 'forecast')),
    issued_on      date,                      -- дата выпуска прогноза (для kind = forecast)
    payload        jsonb   NOT NULL,
    record_hash    text    NOT NULL UNIQUE,
    load_id        bigint  NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_weather_loc_date ON raw.weather_daily (location_key, obs_date);

-- Банковские праздники Великобритании (gov.uk, JSON)
CREATE TABLE IF NOT EXISTS raw.bank_holidays (
    id            bigserial PRIMARY KEY,
    division      text NOT NULL,
    holiday_date  text NOT NULL,
    title         text,
    payload       jsonb NOT NULL,
    record_hash   text NOT NULL UNIQUE,
    load_id       bigint NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at     timestamptz NOT NULL DEFAULT now()
);

-- Справочник стадионов (ручной ввод, config/stadiums.csv)
CREATE TABLE IF NOT EXISTS raw.stadiums (
    id           bigserial PRIMARY KEY,
    payload      jsonb NOT NULL,
    record_hash  text  NOT NULL UNIQUE,
    load_id      bigint NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at    timestamptz NOT NULL DEFAULT now()
);

-- Продажи билетов (ежедневные CSV-выгрузки билетной системы). Все поля — текст,
-- приведение типов и очистка выполняются на следующих слоях.
CREATE TABLE IF NOT EXISTS raw.ticket_sales (
    id              bigserial PRIMARY KEY,
    file_sha256     text   NOT NULL,
    line_no         integer NOT NULL,
    sale_id         text,
    export_date     text,
    match_ref       text,
    match_datetime  text,
    home_club       text,
    away_club       text,
    sector          text,
    price_category  text,
    channel         text,
    tickets         text,
    unit_price      text,
    currency        text,
    file_name       text   NOT NULL,
    load_id         bigint NOT NULL REFERENCES meta.load_log (load_id),
    loaded_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (file_sha256, line_no)
);
