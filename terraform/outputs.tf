output "dataset" {
  description = "RTSのデータセット（project.dataset）。ローダーのBQ_*_PROJECTとBQ_*_DATASETに合わせる"
  value       = local.rts
}

output "location" {
  description = "データセットのロケーション。ローダーのBQ_*_LOCATIONに合わせる"
  value       = google_bigquery_dataset.tracking.location
}

output "tables" {
  description = "作ったテーブルとビュー"
  value = concat(
    [
      google_bigquery_table.resources.table_id,
      google_bigquery_table.load_cycles.table_id,
      google_bigquery_table.satellite.table_id,
    ],
    google_bigquery_table.reconciliation[*].table_id,
    google_bigquery_table.landed_versions[*].table_id,
    google_bigquery_table.refetch_targets[*].table_id,
  )
}
