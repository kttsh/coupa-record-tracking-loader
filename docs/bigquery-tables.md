# Record Tracking SatelliteのBigQueryのテーブル 仕様

v0.2 2026-12-16

設計書（`docs/grand-design.md`）の3章で作るBigQueryのオブジェクト（テーブル4つ、判定関数1つ、ビュー2つ）を、Terraformで作るための仕様である。
10章に、LLMにTerraformを書かせるときのプロンプトを置く。
列の定義の正本は、procurement-managementのTerraformのスキーマのファイル（`schemas/*.json`）とする（1章の3）。
Terraformができるまでは、`docs/record-tracking-ddl.sql`（v0.2）が唯一の定義である。この文書の列の表は、そのDDLから機械的に写した。

## 1. 決めたこと（2026-12-16）

| # | 項目 | 決定 | 理由 |
| --- | --- | --- | --- |
| 1 | Terraformを置くリポジトリ | procurement-management | 設計書14章の未決2で、データセットとテーブルの作成はprocurement-managementが受け持つと決まっている |
| 2 | 作る範囲 | 7つすべて。照合の4つは変数`enable_reconciliation`で切り替える | 本番では7つとも要る。検証用のデータセットにはBronzeのparsedテーブルが無く、照合のビューを作れない |
| 3 | 列の定義の正本 | Terraformのスキーマのファイル。`docs/record-tracking-ddl.sql`は「参考」と明記して残す | 正本が2つあると、いずれ定義がずれる。ずれるとローダーのload jobが失敗する（7章） |
| 4 | 本番の既存のテーブル | 無い。すべて新規に作る | `import`ブロックは要らない |
| 5 | IAM | 含めない | 権限はGCPの管理者が付ける（計画6章）。8章は、管理者に依頼するときの一覧として使う |

Terraformができたあとに列を変えるときは、procurement-managementのスキーマのファイルを直し、`docs/record-tracking-ddl.sql`とこの文書の4章を参考として合わせる。

## 2. 作るもの

| オブジェクト | 種類 | 書く人 | 読む人 | `enable_reconciliation`がfalseのとき |
| --- | --- | --- | --- | --- |
| `record_tracking_resources` | テーブル | 人（手で管理） | ローダー、照合 | 作る |
| `record_tracking_load_cycles` | テーブル | ローダー（load job） | 照合、人 | 作る |
| `record_tracking_satellite` | テーブル | ローダー（load job） | 照合、`verify` | 作る |
| `record_reconciliation` | テーブル | 照合の更新（MERGE） | 人 | 作らない |
| `record_reconciliation_classify` | SQLの関数 | — | 照合の更新 | 作らない |
| `record_reconciliation_landed_versions` | ビュー | — | 照合の更新 | 作らない |
| `record_reconciliation_refetch_targets` | ビュー | — | 再取得 | 作らない |

置き場所は、本番が`mhi-gcp-general-lake-jp-prd.bronze`である（設計書14章の未決1で決定）。
検証用は、同じプロジェクトか別のプロジェクトに、別の名前のデータセットを置く。

## 3. 共通の決まり

### 3.1 変数

project、datasetを直書きしない。本番と検証用を変数だけで切り替える。

| 変数 | 型 | 既定 | 内容 |
| --- | --- | --- | --- |
| `project_id` | string | なし | 作る先のプロジェクト |
| `dataset_id` | string | なし | 作る先のデータセット。本番は`bronze` |
| `bronze_project_id` | string | `project_id`と同じ | `record_reconciliation_landed_versions`が読むBronzeのparsedテーブルのプロジェクト |
| `bronze_dataset_id` | string | `dataset_id`と同じ | 同じくデータセット |
| `enable_reconciliation` | bool | `true` | 照合の4つを作るか |
| `labels` | map(string) | `{}` | テーブルに付けるラベル |

`bronze_*`は既定で`project_id`、`dataset_id`と同じにする。Terraformの変数の既定値は、ほかの変数を参照できない。`null`を既定にして、`locals`で`coalesce`する。

### 3.2 データセット

データセットはTerraformで作らない。参照もしない（`data`ソースも置かない）。
本番の`bronze`は、`ingested_files_log`やBronzeのparsedテーブルと共有している。Terraformの管理に入れると、ほかのテーブルの権限やデータセットの設定を上書きするおそれがある。
ロケーションはデータセットのものを引き継ぐ。ローダーの`BQ_LOCATION`は、データセットのロケーションと同じ値にする。

### 3.3 消さない、期限を付けない

- 4つのテーブルは、`deletion_protection = true`と`lifecycle { prevent_destroy = true }`を付ける。RTSとロードの記録は追記だけで、消えると初期ロード（逐次で48〜80時間）からやり直しになる
- ビューと関数は、データを持たないので作り直してよい。`deletion_protection = false`でよい
- テーブルの有効期限（`expiration_time`）と、パーティションの有効期限（`expiration_ms`、`partition_expiration_ms`）を付けない。設計書14章の未決3で「保持期限は設けない」と決まっている
- `require_partition_filter`を付けない（falseのままにする）。`verify`（`sql/verify_counts.sql`）は`record_tracking_satellite`をパーティションで絞らずに読む

### 3.4 スキーマの書き方

- スキーマは、テーブルごとにJSONのファイル（`schemas/<テーブル名>.json`）に書き、`file()`で読む。`bq show --schema --format=prettyjson`の出力とそのまま比べられるようにするためである
- `type`は、APIが返す名前で書く。`INT64`は`INTEGER`、`BOOL`は`BOOLEAN`と書く。DDLの名前で書くと、providerの版によってはplanのたびに差分が出る
- `NOT NULL`は`"mode": "REQUIRED"`、`ARRAY<...>`は`"mode": "REPEATED"`、それ以外は`"mode": "NULLABLE"`と、3つとも明示する
- 列の`description`とテーブルの`description`は、DDLの`OPTIONS (description = ...)`を一字も変えずに写す。英訳しない
- 列の順序はDDLと同じにする

## 4. テーブル

### 4.1 record_tracking_resources

| 項目 | 値 |
| --- | --- |
| パーティション | なし |
| クラスタ | なし |
| 制約 | なし |
| テーブルの説明 | `Record Tracking Satellite: 対象リソースとロードの設定。1行=1リソース` |

行はTerraformで入れない（6章）。

| 列 | DDLの型 | schemaのtype | mode | 説明（description） |
| --- | --- | --- | --- | --- |
| `resource` | `STRING` | STRING | REQUIRED | リソース名。Bronze parsedテーブル名と同じ（例はpurchase_orders） |
| `bronze_table` | `STRING` | STRING | REQUIRED | Bronze側の版を読むBronze parsedテーブル |
| `api_path` | `STRING` | STRING | NULLABLE | 一覧APIのパス（例は/api/purchase_orders）。NULLは独立にロードしない子リソース |
| `parent_resource` | `STRING` | STRING | NULLABLE | 親リソース。トップレベルはNULL |
| `parent_id_column` | `STRING` | STRING | NULLABLE | Bronze上の親IDの列（例はorder_header_id） |
| `status_field` | `STRING` | STRING | NULLABLE | 一覧でupdated-atと一緒に取得する状態の項目（例はstatus）。無いリソースはNULL |
| `lookback_lags_hours` | `ARRAY<INT64>` | INTEGER | REPEATED | lookbackで取得し直すupdated_atの範囲の遅れ（時間）。空ならlookbackしない |
| `full_load_cycle_days` | `INT64` | INTEGER | NULLABLE | 全件ロードで一周する日数。NULLなら全件ロードしない |
| `full_load_chunk_ids` | `INT64` | INTEGER | NULLABLE | 全件ロードの1単位のidの幅 |
| `refetch_grace_minutes` | `INT64` | INTEGER | NULLABLE | 差分が出てから再取得するまで待つ時間（分） |
| `refetch_max_per_run` | `INT64` | INTEGER | NULLABLE | 1回の再取得の上限件数。超えたら再取得せず警告する |
| `active` | `BOOL` | BOOLEAN | REQUIRED | ロードと照合の対象か |
| `note` | `STRING` | STRING | NULLABLE | メモ |

### 4.2 record_tracking_load_cycles

| 項目 | 値 |
| --- | --- |
| パーティション | `time_partitioning { type = "DAY", field = "started_at" }` |
| クラスタ | `["resource", "load_type"]`（この順） |
| 制約 | なし |
| テーブルの説明 | `Record Tracking Satellite: ロードの記録。1行=ロード1回（updated_atの範囲1つ、またはidの範囲1つ）。追記のみ` |

| 列 | DDLの型 | schemaのtype | mode | 説明（description） |
| --- | --- | --- | --- | --- |
| `load_cycle_id` | `STRING` | STRING | REQUIRED | ロードの識別子（UUID） |
| `source_instance_id` | `STRING` | STRING | REQUIRED | Coupaテナントの識別子（Bronzeと同じ値） |
| `resource` | `STRING` | STRING | REQUIRED | 対象リソース |
| `load_type` | `STRING` | STRING | REQUIRED | lookback / full_load / get_by_id |
| `window_start` | `TIMESTAMP` | TIMESTAMP | NULLABLE | lookbackでのupdated_atの下限（含む） |
| `window_end` | `TIMESTAMP` | TIMESTAMP | NULLABLE | lookbackでのupdated_atの上限（含まない） |
| `id_from` | `INT64` | INTEGER | NULLABLE | 全件ロードでのidの下限（含む） |
| `id_to` | `INT64` | INTEGER | NULLABLE | 全件ロードでのidの上限（含む）。最上位の範囲はロード開始時の最大id |
| `request_template` | `STRING` | STRING | NULLABLE | 実際に送ったクエリの雛形（fields・order_byを含む） |
| `started_at` | `TIMESTAMP` | TIMESTAMP | REQUIRED | 開始時刻 |
| `finished_at` | `TIMESTAMP` | TIMESTAMP | REQUIRED | 終了時刻 |
| `status` | `STRING` | STRING | REQUIRED | succeeded / failed / stopped |
| `completed` | `BOOL` | BOOLEAN | REQUIRED | 件数がlimit未満のページまで取得し終えたか。削除の推定はTRUEの全件ロードだけで行う |
| `pages` | `INT64` | INTEGER | NULLABLE | 取得したページ数 |
| `records` | `INT64` | INTEGER | NULLABLE | 取得したレコード数 |
| `api_calls` | `INT64` | INTEGER | NULLABLE | APIの呼び出し回数（再試行を含む） |
| `http_errors` | `INT64` | INTEGER | NULLABLE | HTTPエラーの数 |
| `last_id` | `INT64` | INTEGER | NULLABLE | 最後に取得したid。失敗したときの再開点 |
| `error_message` | `STRING` | STRING | NULLABLE | 失敗の内容 |
| `code_version` | `STRING` | STRING | NULLABLE | ロードのプログラムの版（gitのSHA） |

### 4.3 record_tracking_satellite

| 項目 | 値 |
| --- | --- |
| パーティション | `time_partitioning { type = "DAY", field = "load_datetime" }` |
| クラスタ | `["resource", "id"]`（この順） |
| 制約 | なし |
| テーブルの説明 | `Record Tracking Satellite: Coupaからid・updated-at・statusだけを取得した記録。追記のみ。保持期限は設けない（設計書14章の未決3で決定）` |

1年で約60GB増える見込みである（設計書6章）。

| 列 | DDLの型 | schemaのtype | mode | 説明（description） |
| --- | --- | --- | --- | --- |
| `source_instance_id` | `STRING` | STRING | REQUIRED | Coupaテナントの識別子 |
| `resource` | `STRING` | STRING | REQUIRED | リソース。source_instance_idと合わせて、Data Vaultのレコードソースにあたる |
| `id` | `INT64` | INTEGER | REQUIRED | Coupaのid。Data Vaultのハッシュキーの代わりに使う |
| `src_updated_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | Coupaのupdated-at。404のときNULL |
| `src_status` | `STRING` | STRING | NULLABLE | status_fieldの値 |
| `src_parent_id` | `INT64` | INTEGER | NULLABLE | 親のid（発注明細ならorder-header-id） |
| `http_status` | `INT64` | INTEGER | REQUIRED | 一覧で取得できた行は200。ID指定のGETで存在しなかったとき404。Data Vaultの出現の有無にあたる |
| `load_datetime` | `TIMESTAMP` | TIMESTAMP | REQUIRED | そのページを取得した時刻 |
| `load_cycle_id` | `STRING` | STRING | REQUIRED | record_tracking_load_cyclesのロード |
| `load_type` | `STRING` | STRING | REQUIRED | ロードの種類（絞り込み用の複写） |
| `page_no` | `INT64` | INTEGER | NULLABLE | 何ページ目で確認したか |

### 4.4 record_reconciliation

`enable_reconciliation`がtrueのときだけ作る。

| 項目 | 値 |
| --- | --- |
| パーティション | なし |
| クラスタ | `["resource", "id"]`（この順） |
| 制約 | 主キー`(source_instance_id, resource, id)`、NOT ENFORCED。`table_constraints { primary_key { columns = [...] } }`で書く |
| テーブルの説明 | `照合の結果。Coupaで最後に確認した版とBronzeに取り込まれた版をレコード単位で並べ、差分を判定する` |

`lnd_by_origin`は`"type": "RECORD"`、`"mode": "REPEATED"`で、`fields`に次の3列を入れ子で持つ。3列とも`NULLABLE`で、説明は無い。

| 入れ子の列 | schemaのtype |
| --- | --- |
| `source_origin` | STRING |
| `updated_at` | TIMESTAMP |
| `ingested_at` | TIMESTAMP |

| 列 | DDLの型 | schemaのtype | mode | 説明（description） |
| --- | --- | --- | --- | --- |
| `source_instance_id` | `STRING` | STRING | REQUIRED | Coupaテナントの識別子 |
| `resource` | `STRING` | STRING | REQUIRED | リソース |
| `id` | `INT64` | INTEGER | REQUIRED | Coupaのid |
| `parent_resource` | `STRING` | STRING | NULLABLE | 親リソース |
| `parent_id` | `INT64` | INTEGER | NULLABLE | 親のid |
| `src_updated_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | RTSにある最新のupdated-at |
| `src_status` | `STRING` | STRING | NULLABLE | RTSにある最新のstatus |
| `src_load_datetime` | `TIMESTAMP` | TIMESTAMP | NULLABLE | src_*をRTSにロードした時刻 |
| `src_load_cycle_id` | `STRING` | STRING | NULLABLE | そのロード |
| `src_last_full_load_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | 最後まで取得し終えた全件ロードで、最後に存在を確かめた時刻 |
| `src_absent_since` | `TIMESTAMP` | TIMESTAMP | NULLABLE | 最後まで取得し終えた全件ロードに出てこなかった最初の時刻。再び出たらNULL |
| `src_deleted_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | ID指定のGETで404を確かめた時刻 |
| `lnd_updated_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | Bronzeにある最大のupdated_at（全取得経路） |
| `lnd_status` | `STRING` | STRING | NULLABLE | その版のstatus |
| `lnd_source_origin` | `STRING` | STRING | NULLABLE | その版を運んだ取得経路 |
| `lnd_ingested_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | その版を取り込んだ時刻 |
| `lnd_source_uri` | `STRING` | STRING | NULLABLE | その版の出所のGCSファイル |
| `lnd_payload_fp` | `INT64` | INTEGER | NULLABLE | その版を含むpayloadのフィンガープリント。FARM_FINGERPRINT(source_uri\|source_generation\|source_record_index) |
| `lnd_by_origin` | `ARRAY<STRUCT<source_origin STRING, updated_at TIMESTAMP, ingested_at TIMESTAMP>>` | RECORD | REPEATED | 取得経路ごとの最新の版。発注明細のapi経路と埋め込み経路の差を見る |
| `lnd_in_parent_latest` | `BOOL` | BOOLEAN | NULLABLE | 独立にロードしない子だけが持つ。親の最新payloadに含まれているか |
| `reconciliation_status` | `STRING` | STRING | REQUIRED | record_reconciliation_classifyの結果（設計書8章） |
| `status_since` | `TIMESTAMP` | TIMESTAMP | REQUIRED | 今のreconciliation_statusになった時刻 |
| `refetch_requested_at` | `TIMESTAMP` | TIMESTAMP | NULLABLE | 最後に再取得を依頼した時刻 |
| `refetch_attempts` | `INT64` | INTEGER | NULLABLE | 再取得した回数 |
| `last_refetch_load_cycle_id` | `STRING` | STRING | NULLABLE | 最後の再取得のロード |
| `row_updated_at` | `TIMESTAMP` | TIMESTAMP | REQUIRED | この行を最後に更新した時刻 |

説明の`FARM_FINGERPRINT(source_uri|source_generation|source_record_index)`の`\|`は、Markdownの表のためのエスケープである。description には`|`で書く。

## 5. 関数とビュー

どれも`enable_reconciliation`がtrueのときだけ作る。本体のSQLは`docs/record-tracking-ddl.sql`の5〜7節から写し、テーブルの参照だけを変数に置き換える。

### 5.1 record_reconciliation_classify

`google_bigquery_routine`で作る。

| 項目 | 値 |
| --- | --- |
| `routine_type` | `SCALAR_FUNCTION` |
| `language` | `SQL` |
| `definition_body` | DDLの`AS ( ... )`の中身（`CASE`から`END`まで）。括弧は含めない |
| `return_type` | `jsonencode({ typeKind = "STRING" })` |
| `description` | `照合状態（reconciliation_status）を判定する（設計書8章）` |

引数は次の8つで、この順に並べる。`data_type`は`jsonencode({ typeKind = "..." })`で書く。文字列で直に書くと、APIが整形し直した値との差分がplanのたびに出る。

| 引数 | typeKind |
| --- | --- |
| `is_listed` | `BOOL` |
| `src_updated_at` | `TIMESTAMP` |
| `src_status` | `STRING` |
| `src_absent_since` | `TIMESTAMP` |
| `src_deleted_at` | `TIMESTAMP` |
| `lnd_updated_at` | `TIMESTAMP` |
| `lnd_status` | `STRING` |
| `lnd_in_parent_latest` | `BOOL` |

### 5.2 record_reconciliation_landed_versions

`google_bigquery_table`の`view { query = ..., use_legacy_sql = false }`で作る。`use_legacy_sql`の既定はtrueなので、必ず書く。

- 20のBronzeのparsedテーブル（`purchase_orders`から`uoms`まで）を`UNION ALL`でつなぐ。参照先は`bronze_project_id`、`bronze_dataset_id`にする
- 20のテーブルがその場所に無いと、ビューを作れない。検証用のデータセットでは`enable_reconciliation = false`にする
- 説明は`照合: Bronze parsedテーブルの版を縦に並べたもの（型付き列のみ）`

### 5.3 record_reconciliation_refetch_targets

5.2と同じ書き方のビューである。

- `record_reconciliation`と`record_tracking_resources`を参照する。この2つへの`depends_on`を書く。クエリの文字列の中の参照は、Terraformには依存として見えない
- 説明は`照合: 再取得（ID指定のGET）の対象`

## 6. Terraformで扱わないもの

| もの | 扱い |
| --- | --- |
| データセット | 作らない、参照しない（3.2） |
| `record_tracking_resources`の行 | `docs/record-tracking-ddl.sql`の8節のINSERTを、人がテーブルの作成後に1回だけ流す。`google_bigquery_job`で入れると、applyのたびに行が増える |
| Bronzeのparsedテーブル | 既存の取り込みが作る |
| IAM | 扱わない。GCPの管理者が付ける（1章の5、8章） |
| 照合の更新（MERGE）と再取得の処理 | 設計書9章の処理の側で作る |

## 7. ローダーとの約束

ローダー（このリポジトリ）は、`record_tracking_satellite`と`record_tracking_load_cycles`に、load jobでNDJSONを書く。load jobの設定は次のとおりである（`bq_writer.load_job_config`）。

| 設定 | 値 | テーブルの側に求めること |
| --- | --- | --- |
| `create_disposition` | `CREATE_NEVER` | テーブルが先にあること。ローダーはテーブルを作らない |
| `write_disposition` | `WRITE_APPEND` | — |
| `ignore_unknown_values` | `False` | NDJSONのキーがすべて列としてあること。列の名前を変えると、load jobが失敗する |
| `max_bad_records` | `0` | 1行でも型が合わなければ、そのNDJSONは何も書かれない |

NDJSONは、4.2と4.3の列をすべてキーに持つ（値がNULLの列も書く）。このため、テーブルの側では次を守る。

- 列の名前と型を、ローダーと合わせずに変えない
- 列を足すときは`NULLABLE`にする。`REQUIRED`の列を足すと、ローダーを直すまでload jobがすべて失敗する
- `REQUIRED`の列を`NULLABLE`に緩めるのは構わない

`record_tracking_resources`は、ローダーが`SELECT *`で読み、要る列だけを名前で取り出す。列を足してもローダーは壊れない。ローダーがロードの対象にするのは、`active`がtrue、`api_path`と`full_load_chunk_ids`がNULLでない行である。

## 8. 権限

Terraformには含めない（1章の5）。GCPの管理者に依頼するときの一覧である（計画6章）。

| 主体 | 対象 | ロール | 用途 |
| --- | --- | --- | --- |
| ローダーのサービスアカウント | `BQ_JOB_PROJECT` | `roles/bigquery.jobUser` | load jobとクエリの実行 |
| 同上 | `record_tracking_satellite`、`record_tracking_load_cycles` | `roles/bigquery.dataEditor` | load jobでの追記、`get_job`のあとの確かめ |
| 同上 | `record_tracking_resources` | `roles/bigquery.dataViewer` | リソースの設定の読み込み |
| 同上 | Bronzeのparsedテーブル | `roles/bigquery.dataViewer` | `verify` |

データセット単位ではなく、テーブル単位で付けるよう依頼する。データセット単位で付けると、ほかのBronzeのテーブルにも書けてしまう。

## 9. 確かめ方

Terraformができたら、検証用のデータセットで次を確かめる。

1. `terraform plan`に、`bronze`データセットそのものと、本番のテーブルが出てこない
2. `terraform apply`のあと、4つのテーブルについて`bq show --schema --format=prettyjson <project>:<dataset>.<table>`の出力が、`schemas/<table>.json`と一致する
3. 同じく`bq show --format=prettyjson`で、パーティション、クラスタ、説明が4章と一致し、`expirationTime`と`requirePartitionFilter`が無い
4. 続けて`terraform plan`を流し、差分が0件である
5. `docs/record-tracking-ddl.sql`の8節のINSERTを流したあと、`uv run --env-file .env.coupa-bq-verify record-tracking plan`が通る（`RESOURCES_FROM=bigquery`の読み込み）
6. 計画のT5（BigQueryへの書き込み）が、このテーブルに対して通る

スキーマを変えるときは、applyの前にplanの出力を読む。`must be replaced`や`forces replacement`が出たら、applyしない。`prevent_destroy`でapplyは止まるが、止まったら作り直しになる変更を入れようとしている合図である。

## 10. LLMへのプロンプト

1章で決めたことは、プロンプトに入れてある。
残る`{{...}}`（ディレクトリ、版、backend）は、procurement-managementの決まりに合わせて埋めてから渡す。
この文書と`docs/record-tracking-ddl.sql`を一緒に渡す。

```text
BigQueryのテーブル、関数、ビューを作るTerraformを書いてほしい。
仕様は添付の docs/bigquery-tables.md（以下「仕様」）で、列の定義の元は docs/record-tracking-ddl.sql（以下「DDL」）である。
仕様とDDLが食い違うときは仕様に従う。仕様に書いていないことを自分で決めたときは、最後の報告に必ず挙げる。
仕様が参照している設計書、計画、ローダー（record-tracking）のコードとSQLは、別のリポジトリにあり、渡していない。背景の説明として読み、探さない。仕様9章の5と6はローダーの側で行うので、ここでは行わない。

## 前提
- 置き場所: procurement-management の {{ディレクトリ。例: terraform/record_tracking/}}。リポジトリにすでにTerraformがあれば、その書き方（ディレクトリの構成、命名、providerの版、backend）に合わせる
- Terraform と hashicorp/google provider の版: {{リポジトリの決まり。無ければ「作業の時点の最新の安定版を ~> で固定する」}}
- backend: {{リポジトリの決まり。無ければ「書かない。TODOのコメントだけ置く」}}
- 作る範囲: 仕様2章の7つすべて。照合の4つ（record_reconciliation、record_reconciliation_classify、2つのビュー）は enable_reconciliation で切り替え、既定は true にする
- 本番に既存のテーブルは無い。すべて新規に作る。import ブロックは書かない
- IAM は含めない。google_*_iam_* のリソースを書かない
- 列の定義の正本は、今後このTerraformの schemas/*.json になる。DDLは参考として残る

## 作るもの
- versions.tf、variables.tf、main.tf（またはオブジェクトの種類ごとのファイル）、outputs.tf
- schemas/<テーブル名>.json（4テーブル分）。仕様4章の表のとおりの列、順序、type、mode、description にする
- envs/verify.tfvars.example と envs/prod.tfvars.example。値は仮のものにし、prod は project_id = "mhi-gcp-general-lake-jp-prd"、dataset_id = "bronze" にする
- README.md（使い方、変数、9章の確かめ方、スキーマを変えるときの注意、列の定義の正本が schemas/*.json であること）

## 必ず守ること
- project と dataset を直書きしない。仕様3.1の変数で切り替える。bronze_project_id と bronze_dataset_id は null を既定にし、locals で coalesce する
- google_bigquery_dataset を作らない。data ソースでも参照しない
- 4つのテーブルに deletion_protection = true と lifecycle { prevent_destroy = true } を付ける
- expiration_time、パーティションの expiration_ms、require_partition_filter を書かない
- schema の type は INTEGER、BOOLEAN、STRING、TIMESTAMP、RECORD を使う。INT64、BOOL と書かない
- mode は REQUIRED、NULLABLE、REPEATED のどれかを全列に明示する
- description は仕様の表の文字列をそのまま写す。英訳、要約、句読点の変更をしない（表の中の \| は | に戻す）
- パーティションの field とクラスタの列の順序は仕様4章のとおりにする
- record_reconciliation の主キーは table_constraints で書く。使う provider の版で書けない場合は、書かずに報告する
- 関数は google_bigquery_routine で作り、引数と戻り値の型は jsonencode({ typeKind = "..." }) で書く
- ビューは view { use_legacy_sql = false } を明示する。クエリはDDLの本文を写し、テーブルの参照だけを変数に置き換える。それ以外のSQLを書き換えない
- record_reconciliation_refetch_targets には、参照する2つのテーブルへの depends_on を書く
- record_tracking_resources の行を入れる処理（google_bigquery_job など）を書かない
- 列の追加、削除、名前の変更、型の変更をしない。仕様とDDLに無い列を足さない

## 終わったら
次を報告する。
1. 作ったファイルの一覧
2. 仕様9章の1〜4を確かめるためのコマンド（実行はしなくてよい）
3. terraform validate と terraform fmt -check の結果
4. 仕様に書いていないことで自分で決めたこと
5. 仕様どおりに書けなかったこと（provider の制約など）とその理由
```

## 改訂履歴

| 版 | 日付 | 内容 |
| --- | --- | --- |
| v0.1 | 2026-12-16 | 初版。`docs/record-tracking-ddl.sql` v0.2から作成 |
| v0.2 | 2026-12-16 | プロンプトに、渡していない資料を探さないことを足した。1章の5つを決めた（procurement-managementに置く、7つすべて、Terraformを正本にする、既存のテーブルは無い、IAMは含めない）。プロンプトに反映した |
