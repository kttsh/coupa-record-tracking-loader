# terraform（bronze_tracking）

RTSとロードの記録を置くBigQueryのデータセット`bronze_tracking`と、その中のテーブル、関数、ビューを作る。
仕様は`docs/bigquery-tables.md`にある。列の定義の正本は`schemas/*.json`である。

| 環境 | workspace | プロジェクト | データセット | 変数 | 状態 |
| --- | --- | --- | --- | --- | --- |
| 開発 | `dev` | `mhi-gcp-general-lake-jp-dev` | `bronze_tracking` | `envs/dev.tfvars` | `terraform.tfstate.d/dev/terraform.tfstate` |
| 本番 | `prd` | `mhi-gcp-general-lake-jp-prd` | `bronze_tracking` | `envs/prd.tfvars` | `terraform.tfstate.d/prd/terraform.tfstate` |

## 作るもの

| オブジェクト | 種類 | ファイル | 開発 | 本番 |
| --- | --- | --- | --- | --- |
| `bronze_tracking` | データセット | `main.tf` | 作る | 作る |
| `record_tracking_resources` | テーブル | `main.tf` | 作る | 作る |
| `record_tracking_load_cycles` | テーブル | `main.tf` | 作る | 作る |
| `record_tracking_satellite` | テーブル | `main.tf` | 作る | 作る |
| `record_reconciliation` | テーブル | `reconciliation.tf` | 作る | 作る |
| `record_reconciliation_classify` | SQLの関数 | `reconciliation.tf` | 作る | 作る |
| `record_reconciliation_landed_versions` | ビュー | `reconciliation.tf` | 作る | 作る |
| `record_reconciliation_refetch_targets` | ビュー | `reconciliation.tf` | 作る | 作る |

照合の4つは`enable_reconciliation`で切り替える（開発も本番も`true`）。`landed_versions`のビューは同じプロジェクトの`bronze`データセットのparsedテーブル（20個）を読むので、1つでも欠けているとビューを作れない。

データセットとテーブル（4つ）には`prevent_destroy`を付けてある。テーブルには`deletion_protection = true`も付けてある。RTSとロードの記録は追記だけで、消えると初期ロード（48〜80時間）からやり直しになる。

## 使い方

前提は、Terraform 1.9以上と、gcloudの既定の資格情報（`gcloud auth application-default login`）である。

状態（tfstate）はこのリポジトリに置き、gitで管理する。環境はworkspaceで分ける。
workspaceと`envs/<env>.tfvars`の`environment`が違うと、`plan`はpreconditionで止まる。開発の状態のまま本番の変数で`plan`して、作り直しの計画になるのを防ぐためである。

適用は`scripts/terraform_guard.py`で行う。workspaceを選び、planを作り、planを検査してから、環境名の入力で確かめて適用する。

```sh
git pull                                                   # ほかの人がapplyした状態を取り込む
uv run python scripts/terraform_guard.py plan dev          # planを作って検査するだけ
uv run python scripts/terraform_guard.py apply dev         # 検査に通ったら、devと入力して適用する
uv run python scripts/terraform_guard.py apply prd
```

`apply`のあとは、すぐに`terraform.tfstate.d/`をコミットしてpushする。
状態のロックが無いので、2人が同時に`apply`しない。`apply`の前に`git pull`し、手元の状態が最新であることを確かめる。
状態には列の定義とビューのクエリが入るだけで、秘密情報は入らない。

## ガードレール（bronze_tracking以外に触れない）

このTerraformが作り、変えてよいのは`bronze_tracking`の中だけである。`bronze`は照合のビューが読むだけで、変えない。

| 層 | 止めるもの | 場所 |
| --- | --- | --- |
| 変数 | `dataset_id`が`bronze_tracking`以外 | `variables.tf`の`validation` |
| 定義 | `data`ブロック、IAM、job、provisioner、`bronze_tracking`を指さない`dataset_id` | `tests/test_terraform_guard.py`（`uv run pytest`） |
| plan | `bronze_tracking`か環境のプロジェクトの外への変更、扱わない種類のリソース、データソース、データセットとテーブルの削除と作り直し（ビューと関数の作り直しはよい） | `scripts/terraform_guard.py`（`src/coupa_record_tracking_loader/tf_guard.py`） |
| workspace | workspaceと`envs/<env>.tfvars`の`environment`の食い違い | `main.tf`の`precondition` |
| 権限 | サービスアカウントが`bronze`に書けること | GCPの管理者が付けるIAM（`docs/bigquery-tables.md`の8章） |

`terraform apply`を直に実行すると、planの検査を通らない。適用は必ず`scripts/terraform_guard.py apply`で行う。
いちばん確かな歯止めは権限である。ローダーのサービスアカウントには、`bronze_tracking`への書き込みと、`bronze`の読み取りだけを付ける。

## テーブルを作ったあと

`record_tracking_resources`の行は、Terraformでは入れない。`apply`のたびに行が増えるためである。作ったあとに1回だけ、`docs/record-tracking-ddl.sql`の8節のINSERTを、書き込み先を替えて流す。

```sh
sed -n '/^-- 8\./,$p' ../docs/record-tracking-ddl.sql \
  | sed 's/mhi-gcp-general-lake-jp-prd\.bronze\./mhi-gcp-general-lake-jp-dev.bronze_tracking./' \
  | bq query --project_id=mhi-gcp-general-lake-jp-dev --use_legacy_sql=false
```

本番では`mhi-gcp-general-lake-jp-dev`を`mhi-gcp-general-lake-jp-prd`に替える。

## 確かめ方

1. `terraform plan`に、`bronze`データセットとそのテーブルが出てこない
2. `apply`のあと、4つのテーブルについて、`bq show --schema --format=prettyjson <project>:bronze_tracking.<table>`の出力が`schemas/<table>.json`と一致する
3. `bq show --format=prettyjson <project>:bronze_tracking.<table>`で、パーティション、クラスタ、説明が`docs/bigquery-tables.md`の4章と一致し、`expirationTime`と`requirePartitionFilter`が無い
4. 続けて`terraform plan`を流し、差分が0件である
5. ローダーで`uv run --env-file .env record-tracking export --target dev --dry-run`が通る

1〜4のうち1と4は、`scripts/terraform_guard.py plan <env>`の出力で確かめられる。

## スキーマを変えるとき

- `schemas/<table>.json`を直し、`docs/record-tracking-ddl.sql`と`docs/bigquery-tables.md`の4章を参考として合わせる
- 列を足すときは`NULLABLE`にする。`REQUIRED`の列を足すと、ローダーを直すまでload jobがすべて失敗する（`docs/bigquery-tables.md`の7章）
- 列の名前と型を、ローダーと合わせずに変えない。`tests/test_bq_export.py`が、SQLiteのテーブルの列と`schemas/*.json`の列が同じであることを確かめている
- `apply`の前に`plan`の出力を読む。`must be replaced`や`forces replacement`が出たら`apply`しない

## 権限

IAMはこのTerraformに含めない。GCPの管理者に依頼する。一覧は`docs/bigquery-tables.md`の8章にある。

`terraform apply`を実行する人は、プロジェクトでデータセットを作れること（`roles/bigquery.dataOwner`か`roles/bigquery.admin`）が要る。
`export`で使うサービスアカウントは、プロジェクトでの`roles/bigquery.jobUser`と、`record_tracking_satellite`、`record_tracking_load_cycles`への`roles/bigquery.dataEditor`が要る。
