terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }

  # 状態はこのリポジトリに置き、gitで管理する。環境はworkspace（dev、prd）で分け、
  # terraform.tfstate.d/<workspace>/terraform.tfstate に書かれる。
  # workspaceとenvs/<env>.tfvarsの組み合わせは、main.tfのpreconditionで確かめる
  backend "local" {}
}

provider "google" {
  project = var.project_id
}
