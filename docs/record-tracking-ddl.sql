-- =====================================================================
-- CoupaのRecord Tracking Satelliteと照合 DDL  v0.2  2026-12-01
--
-- 【参考】このファイルでテーブルを作らない。データセット、テーブル、関数、ビューは
-- このリポジトリのTerraform（terraform/）で作る。列の定義の正本は
-- terraform/schemas/*.json である（docs/bigquery-tables.md 1章）。
--
-- 置き場所は、2026-12-17に専用のデータセットbronze_trackingに変えた
-- （開発はmhi-gcp-general-lake-jp-dev、本番はmhi-gcp-general-lake-jp-prd）。下の
-- `mhi-gcp-general-lake-jp-prd.bronze`は、v0.2の時点の置き場所のまま残してある。
-- Bronzeのparsedテーブル（6節が読むもの）は、引き続き各プロジェクトのbronzeにある。
--
-- 8節の初期値はTerraformで扱わないので、テーブルを作ったあとに、書き込み先を
-- 替えて人が1回だけ流す（手順はterraform/README.md）。
--
-- 構成
--   1. record_tracking_resources              対象リソースとロードの設定（手で管理）
--   2. record_tracking_load_cycles            ロードの記録（追記のみ）
--   3. record_tracking_satellite              Record Tracking Satellite（追記のみ）
--   4. record_reconciliation                  照合の結果（MERGEで更新）
--   5. record_reconciliation_classify         照合状態の判定関数
--   6. record_reconciliation_landed_versions  Bronzeの版の一覧（型付き列だけを読む）
--   7. record_reconciliation_refetch_targets  再取得と削除確認の対象
--   8. record_tracking_resourcesの初期値
-- =====================================================================


-- ---------------------------------------------------------------------
-- 1. 対象リソースとロードの設定
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_resources` (
  resource                 STRING NOT NULL OPTIONS (description = 'リソース名。Bronze parsedテーブル名と同じ（例はpurchase_orders）'),
  bronze_table             STRING NOT NULL OPTIONS (description = 'Bronze側の版を読むBronze parsedテーブル'),
  api_path                 STRING          OPTIONS (description = '一覧APIのパス（例は/api/purchase_orders）。NULLは独立にロードしない子リソース'),
  parent_resource          STRING          OPTIONS (description = '親リソース。トップレベルはNULL'),
  parent_id_column         STRING          OPTIONS (description = 'Bronze上の親IDの列（例はorder_header_id）'),
  status_field             STRING          OPTIONS (description = '一覧でupdated-atと一緒に取得する状態の項目（例はstatus）。無いリソースはNULL'),
  lookback_lags_hours      ARRAY<INT64>    OPTIONS (description = 'lookbackで取得し直すupdated_atの範囲の遅れ（時間）。空ならlookbackしない'),
  full_load_cycle_days     INT64           OPTIONS (description = '全件ロードで一周する日数。NULLなら全件ロードしない'),
  full_load_chunk_ids      INT64           OPTIONS (description = '全件ロードの1単位のidの幅'),
  refetch_grace_minutes    INT64           OPTIONS (description = '差分が出てから再取得するまで待つ時間（分）'),
  refetch_max_per_run      INT64           OPTIONS (description = '1回の再取得の上限件数。超えたら再取得せず警告する'),
  active                   BOOL   NOT NULL OPTIONS (description = 'ロードと照合の対象か'),
  note                     STRING          OPTIONS (description = 'メモ')
)
OPTIONS (description = 'Record Tracking Satellite: 対象リソースとロードの設定。1行=1リソース');


-- ---------------------------------------------------------------------
-- 2. ロードの記録（Data Vault 2.0のload cycle。ロードが終わったときに1行だけ追記する）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_load_cycles` (
  load_cycle_id       STRING    NOT NULL OPTIONS (description = 'ロードの識別子（UUID）'),
  source_instance_id  STRING    NOT NULL OPTIONS (description = 'Coupaテナントの識別子（Bronzeと同じ値）'),
  resource            STRING    NOT NULL OPTIONS (description = '対象リソース'),
  load_type           STRING    NOT NULL OPTIONS (description = 'lookback / full_load / get_by_id'),
  window_start        TIMESTAMP          OPTIONS (description = 'lookbackでのupdated_atの下限（含む）'),
  window_end          TIMESTAMP          OPTIONS (description = 'lookbackでのupdated_atの上限（含まない）'),
  id_from             INT64              OPTIONS (description = '全件ロードでのidの下限（含む）'),
  id_to               INT64              OPTIONS (description = '全件ロードでのidの上限（含む）。最上位の範囲はロード開始時の最大id'),
  request_template    STRING             OPTIONS (description = '実際に送ったクエリの雛形（fields・order_byを含む）'),
  started_at          TIMESTAMP NOT NULL OPTIONS (description = '開始時刻'),
  finished_at         TIMESTAMP NOT NULL OPTIONS (description = '終了時刻'),
  status              STRING    NOT NULL OPTIONS (description = 'succeeded / failed / stopped'),
  completed           BOOL      NOT NULL OPTIONS (description = '件数がlimit未満のページまで取得し終えたか。削除の推定はTRUEの全件ロードだけで行う'),
  pages               INT64              OPTIONS (description = '取得したページ数'),
  records             INT64              OPTIONS (description = '取得したレコード数'),
  api_calls           INT64              OPTIONS (description = 'APIの呼び出し回数（再試行を含む）'),
  http_errors         INT64              OPTIONS (description = 'HTTPエラーの数'),
  last_id             INT64              OPTIONS (description = '最後に取得したid。失敗したときの再開点'),
  error_message       STRING             OPTIONS (description = '失敗の内容'),
  code_version        STRING             OPTIONS (description = 'ロードのプログラムの版（gitのSHA）')
)
PARTITION BY DATE(started_at)
CLUSTER BY resource, load_type
OPTIONS (description = 'Record Tracking Satellite: ロードの記録。1行=ロード1回（updated_atの範囲1つ、またはidの範囲1つ）。追記のみ');


-- ---------------------------------------------------------------------
-- 3. Record Tracking Satellite（追記のみ）
--    Data Vault 2.0のRTSの列（ハッシュキー、ロード日時、レコードソース、出現の有無）に、
--    updated_atとstatusを足した形。
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_satellite` (
  source_instance_id  STRING    NOT NULL OPTIONS (description = 'Coupaテナントの識別子'),
  resource            STRING    NOT NULL OPTIONS (description = 'リソース。source_instance_idと合わせて、Data Vaultのレコードソースにあたる'),
  id                  INT64     NOT NULL OPTIONS (description = 'Coupaのid。Data Vaultのハッシュキーの代わりに使う'),
  src_updated_at      TIMESTAMP          OPTIONS (description = 'Coupaのupdated-at。404のときNULL'),
  src_status          STRING             OPTIONS (description = 'status_fieldの値'),
  src_parent_id       INT64              OPTIONS (description = '親のid（発注明細ならorder-header-id）'),
  http_status         INT64     NOT NULL OPTIONS (description = '一覧で取得できた行は200。ID指定のGETで存在しなかったとき404。Data Vaultの出現の有無にあたる'),
  load_datetime       TIMESTAMP NOT NULL OPTIONS (description = 'そのページを取得した時刻'),
  load_cycle_id       STRING    NOT NULL OPTIONS (description = 'record_tracking_load_cyclesのロード'),
  load_type           STRING    NOT NULL OPTIONS (description = 'ロードの種類（絞り込み用の複写）'),
  page_no             INT64              OPTIONS (description = '何ページ目で確認したか')
)
PARTITION BY DATE(load_datetime)
CLUSTER BY resource, id
OPTIONS (
  description = 'Record Tracking Satellite: Coupaからid・updated-at・statusだけを取得した記録。追記のみ。保持期限は設けない（設計書14章の未決3で決定）'
);


-- ---------------------------------------------------------------------
-- 4. 照合の結果（1行=1レコード。現在の状態だけを持つ）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation` (
  -- キー・親
  source_instance_id          STRING    NOT NULL OPTIONS (description = 'Coupaテナントの識別子'),
  resource                    STRING    NOT NULL OPTIONS (description = 'リソース'),
  id                          INT64     NOT NULL OPTIONS (description = 'Coupaのid'),
  parent_resource             STRING             OPTIONS (description = '親リソース'),
  parent_id                   INT64              OPTIONS (description = '親のid'),

  -- Coupa側（RTSにある最新の値。必ずsrc_load_datetimeと組で読む）
  src_updated_at              TIMESTAMP          OPTIONS (description = 'RTSにある最新のupdated-at'),
  src_status                  STRING             OPTIONS (description = 'RTSにある最新のstatus'),
  src_load_datetime           TIMESTAMP          OPTIONS (description = 'src_*をRTSにロードした時刻'),
  src_load_cycle_id           STRING             OPTIONS (description = 'そのロード'),
  src_last_full_load_at       TIMESTAMP          OPTIONS (description = '最後まで取得し終えた全件ロードで、最後に存在を確かめた時刻'),
  src_absent_since            TIMESTAMP          OPTIONS (description = '最後まで取得し終えた全件ロードに出てこなかった最初の時刻。再び出たらNULL'),
  src_deleted_at              TIMESTAMP          OPTIONS (description = 'ID指定のGETで404を確かめた時刻'),

  -- Bronze側（Bronzeに取り込まれた最新の版）
  lnd_updated_at              TIMESTAMP          OPTIONS (description = 'Bronzeにある最大のupdated_at（全取得経路）'),
  lnd_status                  STRING             OPTIONS (description = 'その版のstatus'),
  lnd_source_origin           STRING             OPTIONS (description = 'その版を運んだ取得経路'),
  lnd_ingested_at             TIMESTAMP          OPTIONS (description = 'その版を取り込んだ時刻'),
  lnd_source_uri              STRING             OPTIONS (description = 'その版の出所のGCSファイル'),
  lnd_payload_fp              INT64              OPTIONS (description = 'その版を含むpayloadのフィンガープリント。FARM_FINGERPRINT(source_uri|source_generation|source_record_index)'),
  lnd_by_origin               ARRAY<STRUCT<source_origin STRING, updated_at TIMESTAMP, ingested_at TIMESTAMP>>
                                                 OPTIONS (description = '取得経路ごとの最新の版。発注明細のapi経路と埋め込み経路の差を見る'),
  lnd_in_parent_latest        BOOL               OPTIONS (description = '独立にロードしない子だけが持つ。親の最新payloadに含まれているか'),

  -- 判定
  reconciliation_status       STRING    NOT NULL OPTIONS (description = 'record_reconciliation_classifyの結果（設計書8章）'),
  status_since                TIMESTAMP NOT NULL OPTIONS (description = '今のreconciliation_statusになった時刻'),

  -- 再取得
  refetch_requested_at        TIMESTAMP          OPTIONS (description = '最後に再取得を依頼した時刻'),
  refetch_attempts            INT64              OPTIONS (description = '再取得した回数'),
  last_refetch_load_cycle_id  STRING             OPTIONS (description = '最後の再取得のロード'),

  -- 管理
  row_updated_at              TIMESTAMP NOT NULL OPTIONS (description = 'この行を最後に更新した時刻'),

  PRIMARY KEY (source_instance_id, resource, id) NOT ENFORCED
)
CLUSTER BY resource, id
OPTIONS (description = '照合の結果。Coupaで最後に確認した版とBronzeに取り込まれた版をレコード単位で並べ、差分を判定する');


-- ---------------------------------------------------------------------
-- 5. 照合状態の判定（設計書8章の表と同じ順。最初に当てはまったものを返す）
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_classify`(
  is_listed             BOOL,       -- 独立にロードするリソースか（api_path IS NOT NULL）
  src_updated_at        TIMESTAMP,
  src_status            STRING,
  src_absent_since      TIMESTAMP,
  src_deleted_at        TIMESTAMP,
  lnd_updated_at        TIMESTAMP,
  lnd_status            STRING,
  lnd_in_parent_latest  BOOL
)
RETURNS STRING
AS (
  CASE
    WHEN src_deleted_at IS NOT NULL THEN 'deleted'
    WHEN src_absent_since IS NOT NULL THEN 'absent_suspect'
    WHEN lnd_in_parent_latest IS FALSE THEN 'removed_from_parent'
    WHEN NOT is_listed THEN IF(lnd_in_parent_latest IS NULL, 'unobserved', 'in_parent_latest')
    WHEN src_updated_at IS NULL THEN 'unobserved'
    WHEN lnd_updated_at IS NULL THEN 'not_landed'
    WHEN TIMESTAMP_TRUNC(lnd_updated_at, SECOND) < TIMESTAMP_TRUNC(src_updated_at, SECOND) THEN 'behind'
    WHEN TIMESTAMP_TRUNC(lnd_updated_at, SECOND) > TIMESTAMP_TRUNC(src_updated_at, SECOND) THEN 'src_stale'
    WHEN src_status IS DISTINCT FROM lnd_status THEN 'status_drift'
    ELSE 'in_sync'
  END
)
OPTIONS (description = '照合状態（reconciliation_status）を判定する（設計書8章）');


-- ---------------------------------------------------------------------
-- 6. Bronzeの版の一覧
--    型付き列だけを読み、JSON列は読まない。照合の更新では、ingest_dateで
--    前回以降のパーティションに絞って使う（設計書9章の手順3）。
--    payload_fp: 子テーブルのsource_record_indexは親オブジェクトの位置なので、
--    同じpayloadから展開された親と子は同じフィンガープリントになる。
--    purchase_order_lines（埋め込み経路）とpurchase_order_line_allocationsの
--    source_record_indexの意味は実データで確かめる。
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_landed_versions`
OPTIONS (description = '照合: Bronze parsedテーブルの版を縦に並べたもの（型付き列のみ）')
AS
SELECT 'purchase_orders' AS resource, source_instance_id, id, CAST(NULL AS INT64) AS parent_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING))) AS payload_fp
FROM `mhi-gcp-general-lake-jp-prd.bronze.purchase_orders`
UNION ALL
SELECT 'purchase_order_lines', source_instance_id, id, order_header_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.purchase_order_lines`
UNION ALL
SELECT 'purchase_order_line_allocations', source_instance_id, id, purchase_order_line_id,
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.purchase_order_line_allocations`
UNION ALL
SELECT 'invoices', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.invoices`
UNION ALL
SELECT 'invoice_lines', source_instance_id, id, invoice_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.invoice_lines`
UNION ALL
SELECT 'invoice_line_allocations', source_instance_id, id, invoice_line_id,
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.invoice_line_allocations`
UNION ALL
SELECT 'requisitions', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.requisitions`
UNION ALL
SELECT 'requisition_lines', source_instance_id, id, requisition_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.requisition_lines`
UNION ALL
SELECT 'requisition_line_allocations', source_instance_id, id, requisition_line_id,
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.requisition_line_allocations`
UNION ALL
SELECT 'receiving_transactions', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.receiving_transactions`
UNION ALL
SELECT 'approvals', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.approvals`
UNION ALL
SELECT 'asn_headers', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.asn_headers`
UNION ALL
SELECT 'asn_lines', source_instance_id, id, asn_header_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.asn_lines`
UNION ALL
SELECT 'suppliers', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.suppliers`
UNION ALL
SELECT 'users', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.users`
UNION ALL
SELECT 'items', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.items`
UNION ALL
SELECT 'accounts', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.accounts`
UNION ALL
SELECT 'account_types', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.account_types`
UNION ALL
SELECT 'addresses', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.addresses`
UNION ALL
SELECT 'uoms', source_instance_id, id, CAST(NULL AS INT64),
       updated_at, CAST(NULL AS STRING), source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.uoms`;


-- ---------------------------------------------------------------------
-- 7. 再取得と削除確認の対象
--    absent_suspectも同じID指定のGETで扱う（200なら版を取り込み、404ならdeleted）。
--    再取得は5回で打ち切り、残りは警告で人が確認する。
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_refetch_targets`
OPTIONS (description = '照合: 再取得（ID指定のGET）の対象')
AS
SELECT
  r.source_instance_id,
  r.resource,
  c.api_path,
  r.id,
  r.reconciliation_status,
  r.status_since,
  r.src_updated_at,
  r.lnd_updated_at,
  COALESCE(r.refetch_attempts, 0) AS refetch_attempts
FROM `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation` AS r
JOIN `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_resources` AS c
  USING (resource)
WHERE c.active
  AND c.api_path IS NOT NULL
  AND r.reconciliation_status IN ('not_landed', 'behind', 'status_drift', 'absent_suspect')
  AND r.status_since < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL c.refetch_grace_minutes MINUTE)
  AND COALESCE(r.refetch_attempts, 0) < 5;


-- ---------------------------------------------------------------------
-- 8. record_tracking_resourcesの初期値（設計書11章）
-- ---------------------------------------------------------------------
INSERT INTO `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_resources`
  (resource, bronze_table, api_path, parent_resource, parent_id_column, status_field,
   lookback_lags_hours, full_load_cycle_days, full_load_chunk_ids,
   refetch_grace_minutes, refetch_max_per_run, active, note)
VALUES
  -- 取引系: lookback（2時間・26時間遅れ）と、14日で一周する全件ロード（周期は実測後に決める）
  ('purchase_orders',        'purchase_orders',        '/api/purchase_orders',        NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, 'T3の対象'),
  ('purchase_order_lines',   'purchase_order_lines',   '/api/purchase_order_lines',   'purchase_orders', 'order_header_id', 'status', [2, 26], 14, 50000, 180, 2000, TRUE, 'api経路と埋め込み経路の2つの取得経路'),
  ('invoices',               'invoices',               '/api/invoices',               NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, NULL),
  ('requisitions',           'requisitions',           '/api/requisitions',           NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, NULL),
  ('receiving_transactions', 'receiving_transactions', '/api/receiving_transactions', NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, '本番の件数は未測定'),
  ('approvals',              'approvals',              '/api/approvals',              NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, '本番の件数は未測定'),
  ('asn_headers',            'asn_headers',            '/api/asn/headers',            NULL, NULL,              'status', [2, 26], 14, 50000, 180, 2000, TRUE, NULL),
  -- マスタ系: lookbackなし、毎日全件ロード
  ('suppliers',              'suppliers',              '/api/suppliers',              NULL, NULL,              'status', ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  ('users',                  'users',                  '/api/users',                  NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  ('items',                  'items',                  '/api/items',                  NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  ('accounts',               'accounts',               '/api/accounts',               NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, '本番の件数を測ってから周期を見直す'),
  ('account_types',          'account_types',          '/api/account_types',          NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  ('addresses',              'addresses',              '/api/addresses',              NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  ('uoms',                   'uoms',                   '/api/uoms',                   NULL, NULL,              NULL,     ARRAY<INT64>[], 1, 50000, 180, 2000, TRUE, NULL),
  -- 子（親のpayloadに埋め込まれて取り込まれる。Coupaからはロードしない）
  ('purchase_order_line_allocations', 'purchase_order_line_allocations', NULL, 'purchase_order_lines', 'purchase_order_line_id', NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, NULL),
  ('invoice_lines',                   'invoice_lines',                   NULL, 'invoices',             'invoice_id',             NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, NULL),
  ('invoice_line_allocations',        'invoice_line_allocations',        NULL, 'invoice_lines',        'invoice_line_id',        NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, NULL),
  ('requisition_lines',               'requisition_lines',               NULL, 'requisitions',         'requisition_id',         NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, NULL),
  ('requisition_line_allocations',    'requisition_line_allocations',    NULL, 'requisition_lines',    'requisition_line_id',    NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, NULL),
  ('asn_lines',                       'asn_lines',                       NULL, 'asn_headers',          'asn_header_id',          NULL, ARRAY<INT64>[], NULL, NULL, NULL, NULL, TRUE, '/api/asn/linesは取り込んでいない');
