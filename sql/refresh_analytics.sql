
DELETE FROM mart.prediction;
DELETE FROM mart.model_metrics;
DELETE FROM mart.match_sales;
DELETE FROM core.ticket_reject;
DELETE FROM core.ticket_sale;
DELETE FROM core.matches;
DELETE FROM core.stadium_history;

WITH typed AS (
    SELECT id, payload, core.iso_date(payload->>'valid_from') AS valid_from
    FROM raw.stadiums
    WHERE pg_input_is_valid(payload->>'capacity', 'integer')
), latest AS (
    SELECT DISTINCT ON (payload->>'team', valid_from)
           id, payload, valid_from
    FROM typed
    WHERE valid_from IS NOT NULL AND nullif(payload->>'team', '') IS NOT NULL
      AND (payload->>'capacity')::int > 0
    ORDER BY payload->>'team', valid_from, id DESC
)
INSERT INTO core.stadium_history
SELECT payload->>'team', valid_from,
       lead(valid_from) OVER (PARTITION BY payload->>'team' ORDER BY valid_from),
       payload->>'stadium', (payload->>'capacity')::int, payload->>'city',
       (payload->>'latitude') || ',' || (payload->>'longitude'), id
FROM latest;

WITH sources AS (
    SELECT id, season, core.football_date(match_date) AS d, home_team AS home,
           away_team AS away, payload, true AS played
    FROM raw.fd_results
    WHERE pg_input_is_valid(payload->>'FTHG', 'integer')
      AND pg_input_is_valid(payload->>'FTAG', 'integer')
    UNION ALL
    SELECT id, NULL, core.football_date(match_date), home_team, away_team, payload, false
    FROM raw.fd_fixtures f
    WHERE (NOT EXISTS (
               SELECT FROM meta.ingest_state WHERE source = 'football_data' AND state_key = 'fixtures:current'
           ) OR EXISTS (SELECT FROM meta.fixture_snapshot s WHERE s.record_hash = f.record_hash))
), identified AS (
    SELECT *, coalesce(season, to_char(d - interval '6 months', 'YY')
                            || to_char(d + interval '6 months', 'YY')) AS season_key
    FROM sources
    WHERE d IS NOT NULL AND nullif(home, '') IS NOT NULL AND nullif(away, '') IS NOT NULL
      AND home <> away
), latest AS (
    SELECT DISTINCT ON (season_key, home, away) *
    FROM identified
    ORDER BY season_key, home, away, played DESC, id DESC
)
INSERT INTO core.matches
SELECT concat_ws('|', m.season_key, m.home, m.away), m.season_key, m.d,
       CASE WHEN m.payload->>'Time' ~ '^[0-9]{2}:[0-9]{2}$'
                 AND pg_input_is_valid(m.payload->>'Time', 'time')
            THEN (m.payload->>'Time')::time END,
       m.home, m.away, m.played, s.valid_from,
       CASE WHEN m.played THEN m.id END, CASE WHEN NOT m.played THEN m.id END
FROM latest m
LEFT JOIN core.stadium_history s ON s.team = m.home AND m.d >= s.valid_from
                               AND (m.d < s.valid_to OR s.valid_to IS NULL);

ANALYZE core.matches;
ANALYZE club_alias;

CREATE TEMP TABLE checked_sales ON COMMIT DROP AS
WITH typed AS MATERIALIZED (
    SELECT r.*, core.iso_date(export_date) AS sale_date,
           core.iso_date(left(match_datetime, 10)) AS match_date,
           coalesce(h.canonical, home_club) AS home,
           coalesce(a.canonical, away_club) AS away,
           CASE WHEN coalesce(sale_id, '') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                THEN sale_id::uuid END AS sale_key,
           CASE WHEN pg_input_is_valid(tickets, 'integer') THEN tickets::int END AS qty,
           CASE WHEN unit_price ~ '^-?[0-9]{1,8}(\.[0-9]{1,2})?$' THEN unit_price::numeric END AS price
    FROM raw.ticket_sales r
    LEFT JOIN club_alias h ON h.alias = lower(trim(r.home_club))
    LEFT JOIN club_alias a ON a.alias = lower(trim(r.away_club))
), classified AS (
    SELECT t.*, m.match_id,
           CASE
             WHEN coalesce(t.sale_id, '') = '' OR coalesce(t.export_date, '') = ''
               OR coalesce(t.match_datetime, '') = '' OR coalesce(t.sector, '') = ''
               OR coalesce(t.home_club, '') = '' OR coalesce(t.away_club, '') = '' THEN 'completeness'
             WHEN t.sale_key IS NULL OR t.sale_date IS NULL OR t.match_date IS NULL
               OR t.qty IS NULL OR t.price IS NULL THEN 'type'
             WHEN t.sector NOT IN ('Main Stand','Home End','Family','Away') OR
                  coalesce(t.channel, '') NOT IN ('online','box_office') OR
                  coalesce(t.currency, '') <> 'GBP' THEN 'domain'
             WHEN t.qty NOT BETWEEN 1 AND 100000 OR t.price NOT BETWEEN 1 AND 500 OR
                  t.sale_date NOT BETWEEN t.match_date - (SELECT window_days FROM analytics_settings)
                                      AND t.match_date THEN 'range'
             WHEN m.match_id IS NULL OR m.stadium_valid_from IS NULL THEN 'reference'
           END AS problem
    FROM typed t
    LEFT JOIN core.matches m ON (m.match_date, m.home, m.away) = (t.match_date, t.home, t.away)
)
SELECT *, CASE WHEN problem IS NULL AND row_number() OVER (
                     PARTITION BY sale_key ORDER BY (problem IS NOT NULL), id) > 1
                THEN 'uniqueness' ELSE problem END AS rule
FROM classified;

INSERT INTO core.ticket_sale
SELECT sale_key, id, match_id, sale_date, sector, channel, qty, price, currency
FROM checked_sales WHERE rule IS NULL;

INSERT INTO core.ticket_reject
SELECT id, rule FROM checked_sales WHERE rule IS NOT NULL;

WITH sales AS (
    SELECT s.match_id, sum(s.tickets) AS tickets, count(*) AS sales_rows,
           sum(s.tickets) FILTER (WHERE s.sale_date <= m.match_date - 7) AS tickets_d7,
           count(*) FILTER (WHERE s.sale_date <= m.match_date - 7) AS rows_d7,
           sum(s.tickets * s.unit_price) AS revenue
    FROM core.ticket_sale s JOIN core.matches m USING (match_id)
    WHERE s.sale_date < (SELECT as_of FROM analytics_settings)
    GROUP BY s.match_id
)
INSERT INTO mart.match_sales
SELECT m.match_id, m.season, m.match_date, m.home, m.away, m.played,
       h.stadium, h.capacity, coalesce(s.tickets, 0), coalesce(s.sales_rows, 0),
       coalesce(s.tickets_d7, 0), coalesce(s.rows_d7, 0), coalesce(s.revenue, 0),
       EXISTS (SELECT 1 FROM raw.bank_holidays b WHERE b.holiday_date = m.match_date::text),
       CASE WHEN pg_input_is_valid(w.payload->>'precipitation_sum', 'double precision')
            THEN (w.payload->>'precipitation_sum')::double precision END, w.kind, w.id
FROM core.matches m
JOIN core.stadium_history h ON (m.home, m.stadium_valid_from) = (h.team, h.valid_from)
LEFT JOIN sales s ON s.match_id = m.match_id
LEFT JOIN LATERAL (
    SELECT w.id, w.kind, w.payload
    FROM raw.weather_daily w
    WHERE (w.location_key, w.obs_date) = (h.location_key, m.match_date)
      AND ((m.played AND w.kind = 'archive') OR
           (w.kind = 'forecast' AND w.issued_on <= (SELECT as_of FROM analytics_settings)))
    ORDER BY w.kind, w.issued_on DESC NULLS LAST, w.id DESC
    LIMIT 1
) w ON true;
