-- =====================================================================
-- 件数の確認（verify）: リソースごとに、RTSのidの数とBronzeのidの数を比べる
--
-- verifyコマンドが、次の置き場所を埋めてから実行する（Pythonのstring.Template。
-- このコメントの中のドル記号は、置き換えられないように2つ重ねている）。
-- 先にdry runで読み取り量を表示する。
--   $$rts_table       RTSのテーブル（`project.dataset.record_tracking_satellite`）
--   $$cycles_table    ロードの記録のテーブル（`project.dataset.record_tracking_load_cycles`）
--   $$bronze_ids      リソースごとのBronzeのid（下の1ブロックをリソースの数だけUNION ALLでつなぐ）
--       SELECT '<resource>' AS resource, id FROM `project.dataset.<bronze_table>`
--       WHERE source_instance_id = @source_instance_id
-- パラメーター
--   @source_instance_id  テナントの識別子
--   @resources           対象のリソースの配列
--
-- Bronzeは、全件ロードで取得したidの範囲に入るものだけを数える。一部の範囲だけを
-- ロードしたときに、まだ取得していない範囲のidがonly_in_bronzeに出ないようにするためである。
-- 取得した範囲は、show check --planの覆いと同じに決める。succeededのロードはid_from〜id_to、
-- failedとstoppedのロードはid_from〜last_id（続きの試行はlast_id + 1から始まる）を覆う。
-- 最上位の範囲のid_toはロード開始時の最大idなので、そのあとに作られたレコードも数えない。
--
-- only_in_rtsは、RTSにあってBronzeに無いid（Bronzeへの取り込み漏れの候補）。
-- only_in_bronzeは、取得した範囲の中でBronzeにあって全件ロードに出てこなかったid
-- （一覧に出ないレコード、削除の候補。設計書14章の未決6）。
-- =====================================================================
WITH cycles AS (
  SELECT resource,
         id_from,
         IF(status = 'succeeded', id_to, last_id) AS id_to
  FROM `$cycles_table`
  WHERE source_instance_id = @source_instance_id
    AND load_type = 'full_load'
    AND resource IN UNNEST(@resources)
    AND id_from IS NOT NULL
    AND (status = 'succeeded' OR last_id IS NOT NULL)
),
-- 重なる範囲と隣り合う範囲を1つにまとめる。Bronzeのidとの範囲の結合を、
-- ロードの数ではなく、まとめた範囲の数（ふつうはリソースごとに数個）で済ませるためである
marked AS (
  SELECT resource, id_from, id_to,
         IF(id_from <= MAX(id_to) OVER (
              PARTITION BY resource ORDER BY id_from, id_to
              ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) + 1,
            0, 1) AS starts_range
  FROM cycles
),
grouped AS (
  SELECT resource, id_from, id_to,
         SUM(starts_range) OVER (
           PARTITION BY resource ORDER BY id_from, id_to
           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS range_no
  FROM marked
),
covered AS (
  SELECT resource, MIN(id_from) AS id_from, MAX(id_to) AS id_to
  FROM grouped
  GROUP BY resource, range_no
),
coverage AS (
  SELECT resource,
         MIN(id_from) AS covered_from,
         MAX(id_to)   AS covered_to,
         COUNT(*)     AS covered_ranges
  FROM covered
  GROUP BY resource
),
rts AS (
  SELECT DISTINCT resource, id
  FROM `$rts_table`
  WHERE source_instance_id = @source_instance_id
    AND load_type = 'full_load'
    AND http_status = 200
    AND resource IN UNNEST(@resources)
),
bronze AS (
  SELECT DISTINCT b.resource, b.id
  FROM (
$bronze_ids
  ) AS b
  JOIN covered AS c
    ON b.resource = c.resource
   AND b.id BETWEEN c.id_from AND c.id_to
),
joined AS (
  SELECT COALESCE(r.resource, b.resource) AS resource,
         r.id IS NOT NULL AS in_rts,
         b.id IS NOT NULL AS in_bronze
  FROM rts AS r
  FULL OUTER JOIN bronze AS b
    ON r.resource = b.resource AND r.id = b.id
),
counts AS (
  SELECT resource,
         COUNTIF(in_rts)                    AS rts_ids,
         COUNTIF(in_bronze)                 AS bronze_ids,
         COUNTIF(in_rts AND in_bronze)      AS both_ids,
         COUNTIF(in_rts AND NOT in_bronze)  AS only_in_rts,
         COUNTIF(in_bronze AND NOT in_rts)  AS only_in_bronze
  FROM joined
  GROUP BY resource
)
SELECT n.resource,
       v.covered_from,
       v.covered_to,
       v.covered_ranges,
       n.rts_ids,
       n.bronze_ids,
       n.both_ids,
       n.only_in_rts,
       n.only_in_bronze
FROM counts AS n
LEFT JOIN coverage AS v
  USING (resource)
ORDER BY n.resource
