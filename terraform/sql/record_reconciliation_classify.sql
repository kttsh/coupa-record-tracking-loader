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
