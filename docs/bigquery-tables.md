# Record Tracking SatelliteのBigQueryのテーブル 仕様

v0.4 2026-12-17

設計書（`docs/grand-design.md`）の3章で作るBigQueryのオブジェクト（データセット1つ、テーブル4つ、判定関数1つ、ビュー2つ）を、Terraformで作るための仕様である。
Terraformは、このリポジトリの`terraform/`にある（1章の1）。使い方は`terraform/README.md`にある。
列の定義の正本は、`terraform/schemas/*.json`である（1章の3）。この文書の列の表と`docs/record-tracking-ddl.sql`は参考である。

## 1. 決めたこと

| # | 項目 | 決定 | 理由 |
| --- | --- | --- | --- |
| 1 | Terraformを置くリポジトリ | このリポジトリ（`terraform/`）。2026-12-17に、procurement-managementから変えた | テーブルの列はローダーと一緒に変わる。同じリポジトリに置けば、列とローダーのずれをテストで見つけられる |
| 2 | 作る範囲 | データセットと7つすべて。照合の4つは変数`enable_reconciliation`で切り替える | 本番では7つとも要る。Bronzeのparsedテーブルが無い環境では照合のビューを作れない |
| 3 | 列の定義の正本 | `terraform/schemas/*.json`。`docs/record-tracking-ddl.sql`は「参考」と明記して残す | 正本が2つあると、いずれ定義がずれる。ずれるとローダーのload jobが失敗する（7章） |
| 4 | 本番の既存のテーブル | 無い。すべて新規に作る | `import`ブロックは要らない |
| 5 | IAM | 含めない | 権限はGCPの管理者が付ける（計画6章）。8章は、管理者に依頼するときの一覧として使う |
| 6 | 置き場所 | 専用のデータセット`bronze_tracking`。開発は`mhi-gcp-general-lake-jp-dev`、本番は`mhi-gcp-general-lake-jp-prd`（2026-12-17） | Bronzeのparsedテーブルがある`bronze`と分ければ、データセットごとTerraformで管理しても、ほかのテーブルの権限や設定を上書きしない |
| 7 | 環境の切り替えと状態 | 1つのルートモジュールを、workspace（`dev`、`prd`）と`envs/<dev\|prd>.tfvars`で切り替える。状態はGCSに置かず、このリポジトリ（`terraform/terraform.tfstate.d/`）に置いてgitで管理する（2026-12-17） | 開発と本番で同じ定義を使う。状態を置くバケットを別に用意しなくてよい |

列を変えるときは、`terraform/schemas/*.json`を直し、`docs/record-tracking-ddl.sql`とこの文書の4章を参考として合わせる。

## 2. 作るもの

| オブジェクト | 種類 | 書く人 | 読む人 | `enable_reconciliation`がfalseのとき |
| --- | --- | --- | --- | --- |
| `bronze_tracking` | データセット | — | — | 作る |
| `record_tracking_resources` | テーブル | 人（手で管理） | ローダー、照合 | 作る |
| `record_tracking_load_cycles` | テーブル | ローダー（load job） | 照合、人 | 作る |
| `record_tracking_satellite` | テーブル | ローダー（load job） | 照合、`verify` | 作る |
| `record_reconciliation` | テーブル | 照合の更新（MERGE） | 人 | 作らない |
| `record_reconciliation_classify` | SQLの関数 | — | 照合の更新 | 作らない |
| `record_reconciliation_landed_versions` | ビュー | — | 照合の更新 | 作らない |
| `record_reconciliation_refetch_targets` | ビュー | — | 再取得 | 作らない |

置き場所は、開発が`mhi-gcp-general-lake-jp-dev.bronze_tracking`、本番が`mhi-gcp-general-lake-jp-prd.bronze_tracking`である（1章の6）。
設計書14章の未決1の決定（`bronze`に置く）を、2026-12-17に変えた。照合のビューは、同じプロジェクトの`bronze`にあるBronzeのparsedテーブルを読む。

## 3. 共通の決まり

### 3.1 変数

project、datasetを直書きしない。開発と本番を変数だけで切り替える。

| 変数 | 型 | 既定 | 内容 |
| --- | --- | --- | --- |
| `project_id` | string | なし | 作る先のプロジェクト。開発は`mhi-gcp-general-lake-jp-dev`、本番は`mhi-gcp-general-lake-jp-prd` |
| `dataset_id` | string | `bronze_tracking` | 作る先のデータセット |
| `location` | string | なし | データセットのロケーション。`bronze`と同じにする |
| `bronze_project_id` | string | `project_id`と同じ | `record_reconciliation_landed_versions`が読むBronzeのparsedテーブルのプロジェクト |
| `bronze_dataset_id` | string | `bronze` | 同じくデータセット |
| `environment` | string | なし | `dev`か`prd`。terraform workspaceと同じにする（違えば`plan`で止まる） |
| `enable_reconciliation` | bool | `true` | 照合の4つを作るか。開発も本番も`true` |
| `labels` | map(string) | `{}` | データセットとテーブルに付けるラベル |

`bronze_project_id`は既定で`project_id`と同じにする。Terraformの変数の既定値は、ほかの変数を参照できない。`null`を既定にして、`locals`で`coalesce`する。

### 3.2 データセット

データセット`bronze_tracking`はTerraformで作る（1章の6）。RTSと照合のオブジェクトだけを置き、ほかのものを置かない。
`bronze`データセットはTerraformで作らない。参照もしない（`data`ソースも置かない）。`ingested_files_log`やBronzeのparsedテーブルと共有しているためである。
ロケーションは`bronze`と同じにする。違うと、照合のビューが`bronze`のテーブルを読めない。ローダーの`BQ_LOCATION`、`BQ_DEV_LOCATION`、`BQ_PRD_LOCATION`も同じ値にする。
データセットには`prevent_destroy`を付け、`delete_contents_on_destroy`を`false`にする。既定のテーブルの有効期限（`default_table_expiration_ms`）を付けない。

`bronze_tracking`以外のデータセットは、Terraformでもローダーでも変えない。次のガードレールで止める（詳しくは`terraform/README.md`）。

- 変数`dataset_id`は`bronze_tracking`しか受け付けない
- `data`ブロック、IAM、job、provisionerを書かない。テストで確かめる
- 適用は`scripts/terraform_guard.py apply <env>`で行い、planに`bronze_tracking`の外への変更や、データを持つものの削除があれば止める
- ローダーは`bronze_tracking`以外に書き込まない（`settings.WRITABLE_DATASET`、`BigQuerySink`）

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
- 20のテーブルがその場所に無いと、ビューを作れない。そろっていない環境では`enable_reconciliation = false`にする（開発と本番はどちらもそろっているので`true`）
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

ローダーは、`record_tracking_satellite`と`record_tracking_load_cycles`に、load jobでNDJSONを書く。書くのは、`SINK=bigquery`の`run`と`upload`、SQLiteからの書き出し（`export --target dev|prd`、`bq_export.py`）である。load jobの設定は次のとおりである（`bq_writer.load_job_config`）。

| 設定 | 値 | テーブルの側に求めること |
| --- | --- | --- |
| `create_disposition` | `CREATE_NEVER` | テーブルが先にあること。ローダーはテーブルを作らない |
| `write_disposition` | `WRITE_APPEND` | — |
| `ignore_unknown_values` | `False` | NDJSONのキーがすべて列としてあること。列の名前を変えると、load jobが失敗する |
| `max_bad_records` | `0` | 1行でも型が合わなければ、そのNDJSONは何も書かれない |

`export`は、SQLiteのテーブルの列をそのままNDJSONのキーにする。`tests/test_bq_export.py`が、そのキーと順序が`terraform/schemas/*.json`と同じであることを確かめている。

NDJSONは、4.2と4.3の列をすべてキーに持つ（値がNULLの列も書く）。このため、テーブルの側では次を守る。

- 列の名前と型を、ローダーと合わせずに変えない
- 列を足すときは`NULLABLE`にする。`REQUIRED`の列を足すと、ローダーを直すまでload jobがすべて失敗する
- `REQUIRED`の列を`NULLABLE`に緩めるのは構わない

`record_tracking_resources`は、ローダーが`SELECT *`で読み、要る列だけを名前で取り出す。列を足してもローダーは壊れない。ローダーがロードの対象にするのは、`active`がtrue、`api_path`と`full_load_chunk_ids`がNULLでない行である。

## 8. 権限

Terraformには含めない（1章の5）。GCPの管理者に依頼するときの一覧である（計画6章）。

| 主体 | 対象 | ロール | 用途 |
| --- | --- | --- | --- |
| ローダーのサービスアカウント | `BQ_JOB_PROJECT`（`export`では`BQ_DEV_JOB_PROJECT`、`BQ_PRD_JOB_PROJECT`） | `roles/bigquery.jobUser` | load jobとクエリの実行 |
| 同上 | `record_tracking_satellite`、`record_tracking_load_cycles` | `roles/bigquery.dataEditor` | load jobでの追記、`get_job`のあとの確かめ、`export`が書き出し済みのロードを調べるクエリ |
| `terraform apply`を実行する人 | `mhi-gcp-general-lake-jp-dev`、`mhi-gcp-general-lake-jp-prd` | `roles/bigquery.dataOwner`か`roles/bigquery.admin` | データセット、テーブル、関数、ビューの作成 |
| 同上 | `record_tracking_resources` | `roles/bigquery.dataViewer` | リソースの設定の読み込み |
| 同上 | Bronzeのparsedテーブル | `roles/bigquery.dataViewer` | `verify` |

`bronze_tracking`にはRTSと照合のオブジェクトしか置かないので、ローダーへの`dataEditor`はデータセット単位でもよい。`bronze`への権限は、`verify`のための`dataViewer`だけにする。
ガードレール（3.2節）はコードの側の歯止めである。`bronze`に書けない権限にしておくことが、いちばん確かな歯止めになる。

## 9. 確かめ方

`terraform/README.md`の「確かめ方」に従う。開発（`mhi-gcp-general-lake-jp-dev`）で確かめてから本番に作る。

1. `terraform plan`に、`bronze`データセットとそのテーブルが出てこない
2. `terraform apply`のあと、4つのテーブルについて`bq show --schema --format=prettyjson <project>:bronze_tracking.<table>`の出力が、`terraform/schemas/<table>.json`と一致する
3. 同じく`bq show --format=prettyjson`で、パーティション、クラスタ、説明が4章と一致し、`expirationTime`と`requirePartitionFilter`が無い
4. 続けて`terraform plan`を流し、差分が0件である
5. `docs/record-tracking-ddl.sql`の8節のINSERTを流したあと、`RESOURCES_FROM=bigquery`で`record-tracking plan`が通る
6. `record-tracking export --target dev`が、このテーブルに書き出せる。計画のT5（BigQueryへの書き込み）も通る

スキーマを変えるときは、applyの前にplanの出力を読む。`must be replaced`や`forces replacement`が出たら、applyしない。`prevent_destroy`でapplyは止まるが、止まったら作り直しになる変更を入れようとしている合図である。

## 10. Terraformの構成

| ファイル | 中身 |
| --- | --- |
| `terraform/versions.tf` | Terraformとproviderの版（`hashicorp/google ~> 8.12`）、localのbackend |
| `terraform/variables.tf` | 3.1の変数 |
| `terraform/main.tf` | データセットと、テーブル3つ（`record_tracking_resources`、`record_tracking_load_cycles`、`record_tracking_satellite`） |
| `terraform/reconciliation.tf` | 照合の4つ（`enable_reconciliation`で切り替える） |
| `terraform/outputs.tf` | データセット、ロケーション、作ったテーブルの一覧 |
| `terraform/schemas/*.json` | 4つのテーブルの列。列の定義の正本 |
| `terraform/sql/` | 関数の本体と、2つのビューのクエリ。DDLの5〜7節を写し、参照先だけを`templatefile`の変数にした |
| `terraform/envs/` | 環境ごとの変数（`dev.tfvars`、`prd.tfvars`） |
| `terraform/terraform.tfstate.d/` | workspaceごとの状態。`apply`のあとにコミットする |

v0.2までの10章（procurement-managementでLLMにTerraformを書かせるプロンプト）は、Terraformをこのリポジトリに置くことにしたので消した。

## 改訂履歴

| 版 | 日付 | 内容 |
| --- | --- | --- |
| v0.1 | 2026-12-16 | 初版。`docs/record-tracking-ddl.sql` v0.2から作成 |
| v0.4 | 2026-12-17 | `bronze_tracking`以外のデータセットに触れないガードレールを足した（3.2節、8章） |
| v0.3 | 2026-12-17 | Terraformをこのリポジトリ（`terraform/`）に置くことにした。状態もGCSに置かず、このリポジトリに置く。開発でも照合の4つを作る。置き場所を専用のデータセット`bronze_tracking`（開発`mhi-gcp-general-lake-jp-dev`、本番`mhi-gcp-general-lake-jp-prd`）に変え、データセットもTerraformで作ることにした。1章、2章、3.1節、3.2節、7〜9章を直し、10章をTerraformの構成に替えた |
| v0.2 | 2026-12-16 | プロンプトに、渡していない資料を探さないことを足した。1章の5つを決めた（procurement-managementに置く、7つすべて、Terraformを正本にする、既存のテーブルは無い、IAMは含めない）。プロンプトに反映した |
