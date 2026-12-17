environment = "dev"
project_id  = "mhi-gcp-general-lake-jp-dev"
dataset_id  = "bronze_tracking"
# Bronzeのデータセット（bronze_dataset_id）と同じロケーションにする。違うと照合のビューを作れない
location = "asia-northeast1"

# 照合のビューはmhi-gcp-general-lake-jp-dev.bronzeのparsedテーブルを読む
enable_reconciliation = true
bronze_dataset_id     = "bronze"

labels = {
  env    = "dev"
  system = "record-tracking"
}
