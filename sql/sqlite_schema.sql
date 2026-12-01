-- =====================================================================
-- SQLiteの書き込み先（SINK=sqlite）のテーブルとビュー
--
-- record_tracking_satelliteとrecord_tracking_load_cyclesは、設計書付録のDDLと同じ列にする。
-- 日時はUTCのISO 8601の文字列（例: 2026-12-01T03:00:00.000000Z）で持つ。
-- 真偽値は0と1で持つ。
-- load_jobsは、BigQueryのload jobの代わり。job IDで二重の書き込みを防ぐ。
--
-- `show`はビューを読むだけにする。DB Browser for SQLiteなどで開いても同じ表を見られる。
-- ビューは開くたびに作り直すので、ここを直せば次の実行から反映される。
-- =====================================================================

CREATE TABLE IF NOT EXISTS record_tracking_satellite (
  source_instance_id  TEXT    NOT NULL,
  resource            TEXT    NOT NULL,
  id                  INTEGER NOT NULL,
  src_updated_at      TEXT,
  src_status          TEXT,
  src_parent_id       INTEGER,
  http_status         INTEGER NOT NULL,
  load_datetime       TEXT    NOT NULL,
  load_cycle_id       TEXT    NOT NULL,
  load_type           TEXT    NOT NULL,
  page_no             INTEGER
) STRICT;

CREATE INDEX IF NOT EXISTS record_tracking_satellite_resource_id
  ON record_tracking_satellite (resource, id);
CREATE INDEX IF NOT EXISTS record_tracking_satellite_load_cycle_id
  ON record_tracking_satellite (load_cycle_id);

CREATE TABLE IF NOT EXISTS record_tracking_load_cycles (
  load_cycle_id       TEXT    NOT NULL,
  source_instance_id  TEXT    NOT NULL,
  resource            TEXT    NOT NULL,
  load_type           TEXT    NOT NULL,
  window_start        TEXT,
  window_end          TEXT,
  id_from             INTEGER,
  id_to               INTEGER,
  request_template    TEXT,
  started_at          TEXT    NOT NULL,
  finished_at         TEXT    NOT NULL,
  status              TEXT    NOT NULL,
  completed           INTEGER NOT NULL,
  pages               INTEGER,
  records             INTEGER,
  api_calls           INTEGER,
  http_errors         INTEGER,
  last_id             INTEGER,
  error_message       TEXT,
  code_version        TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS record_tracking_load_cycles_load_cycle_id
  ON record_tracking_load_cycles (load_cycle_id);

CREATE TABLE IF NOT EXISTS load_jobs (
  job_id         TEXT    NOT NULL PRIMARY KEY,
  table_name     TEXT    NOT NULL,
  rows           INTEGER NOT NULL,
  state          TEXT    NOT NULL,  -- succeeded / failed
  error_message  TEXT,
  created_at     TEXT    NOT NULL
) STRICT;


-- ---------------------------------------------------------------------
-- v_resource_summary: リソースごとの概要（show）
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_resource_summary;
CREATE VIEW v_resource_summary AS
WITH resources AS (
  SELECT resource FROM record_tracking_satellite
  UNION
  SELECT resource FROM record_tracking_load_cycles
),
rts AS (
  SELECT resource,
         COUNT(*)           AS rts_rows,
         COUNT(DISTINCT id) AS ids,
         MIN(id)            AS min_id,
         MAX(id)            AS max_id
  FROM record_tracking_satellite
  GROUP BY resource
),
cycles AS (
  SELECT resource,
         SUM(status = 'succeeded') AS succeeded,
         SUM(status = 'failed')    AS failed,
         SUM(status = 'stopped')   AS stopped,
         MAX(finished_at)          AS last_finished_at
  FROM record_tracking_load_cycles
  GROUP BY resource
)
SELECT r.resource,
       COALESCE(rts.rts_rows, 0)     AS rts_rows,
       COALESCE(rts.ids, 0)          AS ids,
       rts.min_id,
       rts.max_id,
       COALESCE(cycles.succeeded, 0) AS succeeded,
       COALESCE(cycles.failed, 0)    AS failed,
       COALESCE(cycles.stopped, 0)   AS stopped,
       cycles.last_finished_at
FROM resources AS r
LEFT JOIN rts USING (resource)
LEFT JOIN cycles USING (resource)
ORDER BY r.resource;


-- ---------------------------------------------------------------------
-- v_cycles: ロードの記録の一覧（show cycles）。rts_rowsはRTSに入っている行数
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_cycles;
CREATE VIEW v_cycles AS
SELECT c.load_cycle_id,
       c.resource,
       c.id_from,
       c.id_to,
       c.last_id,
       c.status,
       c.completed,
       c.pages,
       c.records,
       (SELECT COUNT(*) FROM record_tracking_satellite AS s
         WHERE s.load_cycle_id = c.load_cycle_id) AS rts_rows,
       c.api_calls,
       c.http_errors,
       c.started_at,
       c.finished_at,
       c.error_message
FROM record_tracking_load_cycles AS c;


-- ---------------------------------------------------------------------
-- v_check: 整合の検査（show check）。ngがすべて0ならOK
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_check;
CREATE VIEW v_check AS
SELECT 1 AS check_no,
       '(resource, id, load_cycle_id)の重複' AS description,
       COUNT(*) AS ng
FROM (
  SELECT 1 FROM record_tracking_satellite
  GROUP BY resource, id, load_cycle_id
  HAVING COUNT(*) > 1
)
UNION ALL
SELECT 2,
       '同じload_cycle_idのロードの記録が2行以上ある',
       COUNT(*)
FROM (
  SELECT 1 FROM record_tracking_load_cycles
  GROUP BY load_cycle_id
  HAVING COUNT(*) > 1
)
UNION ALL
SELECT 3,
       'ロードの記録が無いRTSのload_cycle_id',
       COUNT(DISTINCT s.load_cycle_id)
FROM record_tracking_satellite AS s
WHERE NOT EXISTS (
  SELECT 1 FROM record_tracking_load_cycles AS c WHERE c.load_cycle_id = s.load_cycle_id
)
UNION ALL
SELECT 4,
       'ロードの記録の範囲（id_from〜last_id）の外にあるRTSの行',
       COUNT(*)
FROM record_tracking_satellite AS s
JOIN record_tracking_load_cycles AS c USING (load_cycle_id)
WHERE s.resource <> c.resource
   OR s.id < c.id_from
   OR c.last_id IS NULL
   OR s.id > c.last_id
UNION ALL
SELECT 5,
       'RTSの行数がrecordsと合わないロードの記録',
       COUNT(*)
FROM record_tracking_load_cycles AS c
WHERE c.records IS NOT (
  SELECT COUNT(*) FROM record_tracking_satellite AS s WHERE s.load_cycle_id = c.load_cycle_id
);
