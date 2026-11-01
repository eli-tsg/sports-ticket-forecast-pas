
CREATE TABLE meta.fixture_snapshot (
    record_hash text PRIMARY KEY REFERENCES raw.fd_fixtures(record_hash)
);

CREATE TABLE mart.publication (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    as_of date NOT NULL,
    run_id uuid NOT NULL REFERENCES meta.pipeline_run
);
