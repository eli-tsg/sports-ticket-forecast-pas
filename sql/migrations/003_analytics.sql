
CREATE SCHEMA core;
CREATE SCHEMA mart;

CREATE FUNCTION core.iso_date(value text) RETURNS date LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                     AND pg_input_is_valid(value, 'date') THEN value::date END
$$;

CREATE FUNCTION core.football_date(value text) RETURNS date LANGUAGE sql STABLE AS $$
    SELECT core.iso_date(
        CASE WHEN value ~ '^[0-9]{2}/[0-9]{2}/[0-9]{2}([0-9]{2})?$'
             THEN (CASE WHEN length(value) = 8 THEN '20' ELSE '' END || split_part(value, '/', 3)) || '-' ||
                  split_part(value, '/', 2) || '-' || split_part(value, '/', 1) END
        )
$$;

CREATE TABLE core.stadium_history (
    team text NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    stadium text NOT NULL,
    capacity int NOT NULL CHECK (capacity > 0),
    city text,
    location_key text NOT NULL,
    raw_id bigint NOT NULL REFERENCES raw.stadiums(id),
    PRIMARY KEY (team, valid_from)
);

CREATE TABLE core.matches (
    match_id text PRIMARY KEY,
    season text NOT NULL,
    match_date date NOT NULL,
    kickoff time,
    home text NOT NULL,
    away text NOT NULL,
    played boolean NOT NULL,
    stadium_valid_from date,
    raw_result_id bigint REFERENCES raw.fd_results(id),
    raw_fixture_id bigint REFERENCES raw.fd_fixtures(id),
    FOREIGN KEY (home, stadium_valid_from) REFERENCES core.stadium_history(team, valid_from)
);
CREATE INDEX ON core.matches (match_date, home, away);

CREATE TABLE core.ticket_sale (
    sale_id uuid PRIMARY KEY,
    raw_id bigint NOT NULL UNIQUE REFERENCES raw.ticket_sales(id),
    match_id text NOT NULL REFERENCES core.matches,
    sale_date date NOT NULL,
    sector text NOT NULL,
    channel text NOT NULL,
    tickets int NOT NULL CHECK (tickets > 0),
    unit_price numeric(10,2) NOT NULL CHECK (unit_price > 0),
    currency text NOT NULL CHECK (currency = 'GBP')
);
CREATE INDEX ON core.ticket_sale (match_id, sale_date);

CREATE TABLE core.ticket_reject (
    raw_id bigint PRIMARY KEY REFERENCES raw.ticket_sales(id),
    rule text NOT NULL
);

CREATE TABLE meta.quality_result (
    run_id uuid NOT NULL REFERENCES meta.pipeline_run,
    rule text NOT NULL,
    checked bigint NOT NULL,
    issues bigint NOT NULL,
    detail text,
    PRIMARY KEY (run_id, rule)
);

CREATE TABLE mart.match_sales (
    match_id text PRIMARY KEY REFERENCES core.matches,
    season text NOT NULL,
    match_date date NOT NULL,
    home text NOT NULL,
    away text NOT NULL,
    played boolean NOT NULL,
    stadium text NOT NULL,
    capacity int NOT NULL,
    tickets bigint NOT NULL,
    sales_rows bigint NOT NULL,
    tickets_d7 bigint NOT NULL,
    rows_d7 bigint NOT NULL,
    revenue_gbp numeric NOT NULL,
    is_holiday boolean NOT NULL,
    rain_mm double precision,
    weather_kind text,
    weather_raw_id bigint REFERENCES raw.weather_daily(id)
);

CREATE TABLE mart.model_metrics (
    model text PRIMARY KEY,
    training_size int NOT NULL,
    test_size int NOT NULL,
    test_start date NOT NULL,
    test_end date NOT NULL,
    mae double precision NOT NULL,
    rmse double precision NOT NULL,
    wape double precision NOT NULL
);

CREATE TABLE mart.prediction (
    match_id text NOT NULL REFERENCES mart.match_sales,
    model text NOT NULL REFERENCES mart.model_metrics,
    evaluation text NOT NULL CHECK (evaluation IN ('backtest','upcoming')),
    cutoff date NOT NULL,
    as_of date NOT NULL,
    predicted int NOT NULL CHECK (predicted >= 0),
    actual int,
    PRIMARY KEY (match_id, model, evaluation)
);

CREATE VIEW mart.ticket_lineage AS
SELECT s.match_id, s.sale_id, s.sale_date, s.tickets, r.file_name, r.line_no,
       r.file_sha256, r.load_id, l.run_id
FROM core.ticket_sale s
JOIN raw.ticket_sales r ON r.id = s.raw_id
JOIN meta.load_log l ON l.load_id = r.load_id;
