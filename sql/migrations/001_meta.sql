-- 001: служебный слой meta — журнал запусков и загрузок, состояние инкрементальной загрузки,
-- реестр загруженных файлов.

CREATE SCHEMA IF NOT EXISTS meta;

-- Запуск конвейера целиком (одна команда CLI = один run)
CREATE TABLE IF NOT EXISTS meta.pipeline_run (
    run_id        uuid PRIMARY KEY,
    command       text        NOT NULL,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text        NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'success', 'partial', 'failed')),
    triggered_by  text        NOT NULL DEFAULT 'manual',
    message       text
);

-- Журнал загрузок: одна запись на загрузку одного источника в рамках запуска
CREATE TABLE IF NOT EXISTS meta.load_log (
    load_id        bigserial PRIMARY KEY,
    run_id         uuid        NOT NULL REFERENCES meta.pipeline_run (run_id),
    source         text        NOT NULL,
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    status         text        NOT NULL DEFAULT 'running'
                   CHECK (status IN ('running', 'success', 'partial', 'failed', 'skipped')),
    rows_fetched   integer     NOT NULL DEFAULT 0,   -- получено из источника
    rows_inserted  integer     NOT NULL DEFAULT 0,   -- реально новых записей
    rows_skipped   integer     NOT NULL DEFAULT 0,   -- уже были загружены ранее
    requests       integer     NOT NULL DEFAULT 0,   -- HTTP-запросов / прочитанных файлов
    retries        integer     NOT NULL DEFAULT 0,   -- повторных попыток после сбоев
    params         jsonb       NOT NULL DEFAULT '{}'::jsonb,  -- параметры загрузки (окно дат, сезоны)
    message        text                               -- текст ошибки / предупреждения
);
CREATE INDEX IF NOT EXISTS ix_load_log_source_started ON meta.load_log (source, started_at DESC);

-- Водяные знаки (watermarks) инкрементальной загрузки
CREATE TABLE IF NOT EXISTS meta.ingest_state (
    source       text NOT NULL,
    state_key    text NOT NULL,
    state_value  text NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, state_key)
);

-- Реестр файлов: защищает от повторной загрузки одного и того же файла
CREATE TABLE IF NOT EXISTS meta.file_registry (
    source         text   NOT NULL,
    sha256         text   NOT NULL,
    file_name      text   NOT NULL,
    size_bytes     bigint NOT NULL,
    rows_in_file   integer,
    load_id        bigint REFERENCES meta.load_log (load_id),
    registered_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, sha256)
);
