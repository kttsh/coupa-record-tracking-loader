# 照合の4つ。enable_reconciliationがtrueのときだけ作る。
# landed_versionsのビューはBronzeのparsedテーブル（20個）を読むので、それが無い環境では作れない。

resource "google_bigquery_table" "reconciliation" {
  count = var.enable_reconciliation ? 1 : 0

  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_reconciliation"
  description         = "照合の結果。Coupaで最後に確認した版とBronzeに取り込まれた版をレコード単位で並べ、差分を判定する"
  schema              = file("${path.module}/schemas/record_reconciliation.json")
  labels              = var.labels
  deletion_protection = true

  clustering = ["resource", "id"]

  table_constraints {
    primary_key {
      columns = ["source_instance_id", "resource", "id"]
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_bigquery_routine" "classify" {
  count = var.enable_reconciliation ? 1 : 0

  project         = var.project_id
  dataset_id      = google_bigquery_dataset.tracking.dataset_id
  routine_id      = "record_reconciliation_classify"
  routine_type    = "SCALAR_FUNCTION"
  language        = "SQL"
  description     = "照合状態（reconciliation_status）を判定する（設計書8章）"
  definition_body = file("${path.module}/sql/record_reconciliation_classify.sql")
  return_type     = jsonencode({ typeKind = "STRING" })

  dynamic "arguments" {
    for_each = [
      ["is_listed", "BOOL"],
      ["src_updated_at", "TIMESTAMP"],
      ["src_status", "STRING"],
      ["src_absent_since", "TIMESTAMP"],
      ["src_deleted_at", "TIMESTAMP"],
      ["lnd_updated_at", "TIMESTAMP"],
      ["lnd_status", "STRING"],
      ["lnd_in_parent_latest", "BOOL"],
    ]
    content {
      name      = arguments.value[0]
      data_type = jsonencode({ typeKind = arguments.value[1] })
    }
  }
}

# ビューと関数はデータを持たないので、作り直してよい（deletion_protection = false）
resource "google_bigquery_table" "landed_versions" {
  count = var.enable_reconciliation ? 1 : 0

  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_reconciliation_landed_versions"
  description         = "照合: Bronze parsedテーブルの版を縦に並べたもの（型付き列のみ）"
  labels              = var.labels
  deletion_protection = false

  view {
    query          = templatefile("${path.module}/sql/record_reconciliation_landed_versions.sql.tftpl", { bronze = local.bronze })
    use_legacy_sql = false
  }
}

resource "google_bigquery_table" "refetch_targets" {
  count = var.enable_reconciliation ? 1 : 0

  project             = var.project_id
  dataset_id          = google_bigquery_dataset.tracking.dataset_id
  table_id            = "record_reconciliation_refetch_targets"
  description         = "照合: 再取得（ID指定のGET）の対象"
  labels              = var.labels
  deletion_protection = false

  view {
    query          = templatefile("${path.module}/sql/record_reconciliation_refetch_targets.sql.tftpl", { rts = local.rts })
    use_legacy_sql = false
  }

  # クエリの文字列の中の参照は、Terraformには依存として見えない
  depends_on = [
    google_bigquery_table.reconciliation,
    google_bigquery_table.resources,
  ]
}
