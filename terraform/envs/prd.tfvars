environment = "prd"
project_id  = "mhi-gcp-general-lake-jp-prd"
dataset_id  = "bronze_tracking"
# Bronzeのデータセット（bronze_dataset_id）と同じロケーションにする。違うと照合のビューを作れない
location = "asia-northeast1"

# 照合のビューはmhi-gcp-general-lake-jp-prd.bronzeのparsedテーブルを読む
enable_reconciliation = true
bronze_dataset_id     = "bronze"

labels = {
  env    = "prd"
  system = "record-tracking"
}
