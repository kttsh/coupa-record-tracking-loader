-- =====================================================================
-- 件数の確認（verify）: リソースごとに、RTSのidの数とBronzeのidの数を比べる
--
-- verifyコマンドが、次の2つの置き場所を埋めてから実行する（Pythonのstring.Template。
-- このコメントの中のドル記号は、置き換えられないように2つ重ねている）。
-- 先にdry runで読み取り量を表示する。
--   $$rts_table       RTSのテーブル（`project.dataset.record_tracking_satellite`）
--   $$bronze_ids      リソースごとのBronzeのid（下の1ブロックをリソースの数だけUNION ALLでつなぐ）
--       SELECT '<resource>' AS resource, id FROM `project.dataset.<bronze_table>`
--       WHERE source_instance_id = @source_instance_id
-- パラメーター
--   @source_instance_id  テナントの識別子
--   @resources           対象のリソースの配列
--
-- only_in_rtsは、RTSにあってBronzeに無いid（Bronzeへの取り込み漏れの候補）。
-- only_in_bronzeは、Bronzeにあって全件ロードに出てこなかったid（一覧に出ないレコード、
-- 削除の候補。設計書14章の未決6）。
-- =====================================================================
WITH rts AS (
  SELECT DISTINCT resource, id
  FROM `$rts_table`
  WHERE source_instance_id = @source_instance_id
    AND load_type = 'full_load'
    AND http_status = 200
    AND resource IN UNNEST(@resources)
),
bronze AS (
  SELECT DISTINCT resource, id
  FROM (
$bronze_ids
  )
),
joined AS (
  SELECT COALESCE(r.resource, b.resource) AS resource,
         r.id IS NOT NULL AS in_rts,
         b.id IS NOT NULL AS in_bronze
  FROM rts AS r
  FULL OUTER JOIN bronze AS b
    ON r.resource = b.resource AND r.id = b.id
)
SELECT resource,
       COUNTIF(in_rts)                    AS rts_ids,
       COUNTIF(in_bronze)                 AS bronze_ids,
       COUNTIF(in_rts AND in_bronze)      AS both_ids,
       COUNTIF(in_rts AND NOT in_bronze)  AS only_in_rts,
       COUNTIF(in_bronze AND NOT in_rts)  AS only_in_bronze
FROM joined
GROUP BY resource
ORDER BY resource
