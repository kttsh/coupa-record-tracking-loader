locals {
  bronze_project_id = coalesce(var.bronze_project_id, var.project_id)
  rts               = "${var.project_id}.${google_bigquery_dataset.tracking.dataset_id}"
  bronze            = "${local.bronze_project_id}.${var.bronze_dataset_id}"
}

# RTSとロードの記録の専用のデータセット。
# Bronzeのparsedテーブル（bronze）とは分け、このTerraformだけが管理する。
resource "google_bigquery_dataset" "tracking" {
  project     = var.project_id
  dataset_id  = var.dataset_id
  location    = var.location
  description = "Record Tracking Satellite: CoupaのRTS、ロードの記録、対象リソースの設定、照合の結果"
  labels      = var.labels

  # テーブルの有効期限を付けない（設計書14章の未決3: 保持期限は設けない）
  delete_contents_on_destroy = false

  lifecycle {
    prevent_destroy = true

    # 開発の状態のまま本番の変数でplanする（またはその逆）と、作り直しの計画になる。先に止める
    precondition {
      condition     = terraform.workspace == var.environment
      error_message = "workspace（${terraform.workspace}）とenvironment（${var.environment}）が違います。terraform workspace select ${var.environment} を実行してください。"
    }
  }
}

# --- テーブル（追記のみ。消えると初期ロードからやり直しになるので、消せないようにする） ---

resource "google_bigquery_table" "resources" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_tracking_resources"
  description         = "Record Tracking Satellite: 対象リソースとロードの設定。1行=1リソース"
  schema              = file("${path.module}/schemas/record_tracking_resources.json")
  labels              = var.labels
  deletion_protection = true

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_bigquery_table" "load_cycles" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_tracking_load_cycles"
  description         = "Record Tracking Satellite: ロードの記録。1行=ロード1回（updated_atの範囲1つ、またはidの範囲1つ）。追記のみ"
  schema              = file("${path.module}/schemas/record_tracking_load_cycles.json")
  labels              = var.labels
  deletion_protection = true

  time_partitioning {
    type  = "DAY"
    field = "started_at"
  }
  clustering = ["resource", "load_type"]

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_bigquery_table" "satellite" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_tracking_satellite"
  description         = "Record Tracking Satellite: Coupaからid・updated-at・statusだけを取得した記録。追記のみ。保持期限は設けない（設計書14章の未決3で決定）"
  schema              = file("${path.module}/schemas/record_tracking_satellite.json")
  labels              = var.labels
  deletion_protection = true

  time_partitioning {
    type  = "DAY"
    field = "load_datetime"
  }
  clustering = ["resource", "id"]

  lifecycle {
    prevent_destroy = true
  }
}
