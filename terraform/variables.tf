variable "environment" {
  description = "環境（dev、prd）。terraform workspaceと同じ名前にする"
  type        = string

  validation {
    condition     = contains(["dev", "prd"], var.environment)
    error_message = "environmentはdevかprdにしてください。"
  }
}

variable "project_id" {
  description = "作る先のプロジェクト。開発はmhi-gcp-general-lake-jp-dev、本番はmhi-gcp-general-lake-jp-prd"
  type        = string
}

variable "dataset_id" {
  description = "RTSのデータセット。このTerraformが作り、変えてよいのはbronze_trackingだけ"
  type        = string
  default     = "bronze_tracking"

  # ほかのデータセット（bronzeなど）を、変数の書き間違いで管理下に入れない
  validation {
    condition     = var.dataset_id == "bronze_tracking"
    error_message = "dataset_idはbronze_trackingにしてください。このTerraformはほかのデータセットを扱いません。"
  }
}

variable "location" {
  description = "データセットのロケーション。照合のビューが読むBronzeのデータセットと同じにする"
  type        = string
}

variable "bronze_project_id" {
  description = "照合のビューが読むBronzeのparsedテーブルのプロジェクト。nullならproject_idと同じ"
  type        = string
  default     = null
}

variable "bronze_dataset_id" {
  description = "照合のビューが読むBronzeのparsedテーブルのデータセット。読むだけで、変えない"
  type        = string
  default     = "bronze"
}

variable "enable_reconciliation" {
  description = "照合の4つ（record_reconciliation、判定関数、2つのビュー）を作るか。Bronzeのparsedテーブルが無い環境ではfalseにする"
  type        = bool
  default     = true
}

variable "labels" {
  description = "データセットとテーブルに付けるラベル"
  type        = map(string)
  default     = {}
}
