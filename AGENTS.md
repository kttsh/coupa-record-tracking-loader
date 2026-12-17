# AGENTS.md

このリポジトリで作業するエージェント（Claude Code、Cursor、Codexなど）向けの指示。人向けの説明は`README.md`にある。

## このリポジトリ

CoupaからBigQueryのRecord Tracking Satellite（RTS）へ、idの範囲ごとに初期ロードとリフレッシュを行うCLI（`record-tracking`）。
実行は担当者のWindows PCで、開発はmacOSで行う。初期ロードは逐次で48〜80時間かかり、途中で止まるのは前提である。
**再開したときに漏れも二重もないこと**が、このローダーで一番大事な品質である。

## 最初に読むもの

| 資料 | 内容 | 読むとき |
| --- | --- | --- |
| `docs/plan.md` | 開発計画。冒頭に開発の状態と、これからやること（タスクT0〜T9とプロンプト）。実環境で確かめる仮定（4章）、構想への指摘（8章）、終わったフェーズの仕様（9章の開発ログ） | 作業を始める前に必ず |
| `docs/concept.md` | 構想。処理の流れ、Coupa APIの制約、二重書き込みの防止、技術の選定 | 設計の理由を知りたいとき |
| `docs/grand-design.md` | 設計書（構想と計画が「設計書」と呼ぶもの）。RTSと照合の全体の設計 | テーブルの意味を知りたいとき |
| `docs/record-tracking-ddl.sql` | 設計書付録のDDL（列の定義は参考。正本は`terraform/schemas/*.json`）と`record_tracking_resources`の初期値 | テーブルの列やリソースの設定を扱うとき |
| `docs/bigquery-tables.md` | BigQueryのデータセット`bronze_tracking`とテーブルの仕様。Terraform（`terraform/`）はこれに従う | テーブルを作る、変えるとき |
| `terraform/README.md` | Terraformの使い方（開発`mhi-gcp-general-lake-jp-dev`、本番`mhi-gcp-general-lake-jp-prd`） | `terraform plan`、`apply`を流すとき |

構想と計画が食い違うときは、計画（新しい決定）を優先する。計画8章に、構想v0.4で直す点がまとめてある。

## 進み具合

フェーズ0〜6（M1: 偽のCoupaとSQLiteで`plan`→`run`→`show`が通る）まで、macOSで済んでいる（2026-12-02）。
フェーズ7・9のコード（`BigQuerySink`、`RESOURCES_FROM=bigquery`、`scripts/probe.py`、`verify`）も書いたが、本物のCoupaとBigQueryではまだ動かしていない（BigQueryのクライアントの偽物で試しただけ）。
残りは、M1のWindowsでの確認、フェーズ7の実環境での確認と計測、フェーズ8（構想v0.4）、フェーズ9の実環境での実行、フェーズ10（初期ロードの実施）である。
2026-12-17に、BigQueryのTerraform（`terraform/`、データセット`bronze_tracking`）と、SQLiteからBigQueryへの書き出し（`export --target dev|prd`）を足した。どちらも本物のGCPではまだ動かしていない。
残りの作業は、`docs/plan.md`の「これからやること」にタスク（T0〜T9）として並べてある。タスクを終えたら、その表の状態と9章の開発ログ、この節、`README.md`のコマンドの表を直す。

## コマンド

```sh
uv sync                     # 依存を入れる
uv run pytest               # テスト（数秒で終わる。ネットワークに出ない）
uv run ruff check           # lint
uv run ruff format          # 整形（確認だけなら --check）
uv run pyright              # 型検査（strict）
uv run record-tracking --help
terraform -chdir=terraform fmt -check -recursive   # Terraformの整形の確認
terraform -chdir=terraform init && terraform -chdir=terraform validate
```

変更のあとは、上の4つの検査（pytest、ruff check、ruff format --check、pyright）をすべて通す。`terraform/`を変えたら、`fmt -check`と`validate`も通す。
`pyright: ignore`は、外から来る`Any`（JSONなど）を扱う箇所に限り、ルール名を付けて書く。

## 構成と境目

```
src/coupa_record_tracking_loader/
  cli.py          コマンドの入口（argparse）
  settings.py     環境変数 → frozenなdataclass。足りない変数はまとめてSettingsErrorにする
  clock.py        時刻と待ち（Clock、SystemClock、FakeClock）、UTCのISO 8601
  code_version.py ロードの記録のcode_version（gitの短いSHA。未コミットの変更があれば-dirty）
  source.py       取得元の組み立て。SOURCE=fake / coupa の切り替えはここだけ
  auth.py         トークン（取得後5秒待つ、20時間で取り直す）
  http.py         レート制限、応答の分類（match文）、再試行、401での1回の取り直し
  paginate.py     keyset paginationとページの検査
  resources.py    対象リソースの設定（resources.json / BigQuery）とAPIのキー（config/api_keys.json）
  planner.py      最小id・最大idの取得と範囲の分割（plan）
  plan_file.py    計画ファイル（範囲、試行、状態の移り変わり）
  rows.py         RTSの行、ロードの記録の行、NDJSON
  runner.py       runとuploadの本体（取得 → NDJSON → RTS → ロードの記録）
  sink.py         Sinkのインターフェースとload_once（409のあとget_jobで確かめ、_r1で投入し直す）
  sqlite_sink.py  SQLiteへの書き込み。スキーマとビューはsql/sqlite_schema.sql
  bq_writer.py    BigQuerySinkとrecord_tracking_resourcesの読み込み
  bq_export.py    SQLiteからBigQuery（dev / prd）への書き出し（export）。SQLiteは読み取り専用で開く
  stop.py         Ctrl+C（1回目はフラグ、2回目はKeyboardInterrupt）
  status.py       statusの集計（範囲の状態と残りの時間）
  table.py        ターミナルに出す表の整形（全角は幅2）
  show.py         showと整合の検査（run_checks。障害の試験の判定にも使う）
  verify.py       件数の確認（sql/verify_counts.sql）
  tf_guard.py     Terraformのplanの検査と適用（scripts/terraform_guard.pyから呼ぶ）
  probe.py        実環境の計測（scripts/probe.pyから呼ぶ）
  logging_setup.py  ログ（logs/にJSON Lines、コンソールには進捗と警告）
  files.py        一時ファイル + os.replace（WindowsのPermissionErrorでやり直す）
  fake/           偽のCoupa（scenario.py、data.py、coupa.py）
```

外との境目は2か所だけにする（計画1章）。

- Coupa: `httpx`のtransport。M1では`fake.coupa.FakeCoupa`の`MockTransport`
- 書き込み先: `Sink`（`sink.py`）。`SINK=sqlite`なら`SqliteSink`、`SINK=bigquery`なら`BigQuerySink`

取得、検査、再開の処理は、どちらの組み合わせでも同じコードで動くようにする。偽物かどうかで分岐するのは`source.py`と、書き込み先の組み立て（`sink.open_sink`）だけにする。
`fake/`は本体のモジュールを使わない（`clock.py`だけは使ってよい）。本体から`fake/`を使ってよいのは`source.py`と`settings.py`（`FAKE_BASE_URL`）だけである。

## 守ること

### 漏れと二重を防ぐ仕組みを崩さない

- `load_cycle_id`（UUIDv7）は、その試行のロードの記録を書き終えるまで変えない。job ID（`rts_sat_{id}`、`rts_cyc_{id}`）が`load_cycle_id`から決まるためである
- 書き込みの順序はRTSが先、ロードの記録が後。ロードの記録がある範囲は、RTSの行がすべて入っている状態を保つ
- 1つのNDJSONは全部書くか何も書かないかにする（SQLiteは1トランザクション、BigQueryは1つのload job）
- job IDがすでにある（BigQueryの409）ときは、すぐに書き込み済みとはみなさない。`get_job`で結果を見て、失敗していれば`_r1`のように番号を付けて投入し直す（計画8章の指摘1）
- 計画ファイルは一時ファイルに書いて`os.replace`で置き換える
- `export`はSQLiteに書かない（読み取り専用で開く）。バッチは、job IDを決める前に書き出し中のファイル（`data/export/*.pending.json`）に書き、止まったら同じjob IDで書き直す。RTSを先に、ロードの記録を後に書く
- ページの検査（昇順、`id[gt]`より大きい、`id_to`以下、50件以下）を緩めない。テストを通すために検査を外さない

### bronze_tracking以外のデータセットに触れない

BigQueryで作る、変える、書き込むのは`bronze_tracking`だけである。`bronze`などほかのデータセットは、読むだけにする（照合のビューと`verify`）。
次の4か所で止めている。どれも外さない、緩めない。

- Terraform: `dataset_id`は`bronze_tracking`しか受け付けない（`variables.tf`の`validation`）。`data`ブロック、IAM、job、provisionerを書かない（`tests/test_terraform_guard.py`が確かめる）
- planの検査: 適用は`scripts/terraform_guard.py apply <env>`で行う。`bronze_tracking`の外への変更、データを持つものの削除と作り直しがあれば止める（`tf_guard.py`）
- ローダー: `BigQuerySink`は`bronze_tracking`以外では作れない。`SINK=bigquery`の`BQ_DATASET`と、`export`の`BQ_*_DATASET`も、`bronze_tracking`以外は設定の誤りにする（`settings.WRITABLE_DATASET`）
- エージェント: `bq`の変更系のコマンド（`bq query`を含む）、`terraform apply`、`destroy`、`state`などは`.claude/settings.json`で禁止している。BigQueryへの書き込みは`record-tracking`のコマンドだけで行う
  - 例外として、Devinは`docs/plan.md`のタスク（T5、T6、T8、T9）の中でだけ、`bq query`で読み取りのクエリを実行してよい。`.claude/settings.json`はDevinに効かないので、次を自分で守る
    - `SELECT`だけを実行する。DML（`INSERT`、`UPDATE`、`DELETE`、`MERGE`）、DDL（`CREATE`、`ALTER`、`DROP`、`TRUNCATE`）、スクリプト、`--destination_table`、`--replace`、`--append_table`を使わない
    - 先に`--dry_run`で読み取り量を出す。タスクに読み取り量の決まり（人の承認、1 GiBなど）があれば、それに従う
    - 結果を報告に書くときは、件数、id、キーの名前、型、時間、バイト数に限る（計画の「共通の指示」、この文書の「秘密情報」）
  - Claude Codeでは、`bq query`は引き続き禁止である。読み取りのクエリが要るときは、SQLを示して人に実行してもらう

### 外に出ない

- 本物のCoupaとBigQueryに接続するのは、`docs/plan.md`の「これからやること」のタスクの中だけにする。テストはネットワークに出ない
- BigQueryに書き込むのは開発（`mhi-gcp-general-lake-jp-dev.bronze_tracking`、`export --target dev`）だけにする。本番（`mhi-gcp-general-lake-jp-prd`、`--target prd`）への書き込みと、本番での`terraform apply`は、人が指示するまで行わない
- 本物のCoupaへの秒間の呼び出しは`RATE_LIMIT_RPS`の既定（5）を超えない。テナントの上限はDataSpiderなどと共有している
- Coupaには書き込まない。使うのは一覧のGETとトークンのPOSTだけ。`exported`フラグも読み書きしない

### 秘密情報

- `.env`と`.env.*`（`.env.example`を除く）、サービスアカウントのキーは読まない。設定の項目は`.env.example`で確かめる
- 応答の実データ（取引先名、人名、金額、メールアドレスなど）を、コード、テストのデータ、docs、報告に書かない
- トークン、`Authorization`、`client_secret`をログ、例外のメッセージ、`repr`に出さない（`field(repr=False)`）
- ログに応答の本文を出すときは`http._snippet`のように短く切る

### 依存を増やさない

実行時の依存は`httpx`と`google-cloud-bigquery`の2つだけにする（構想1章）。標準ライブラリで書けるものは標準ライブラリで書く。依存を足す必要があるときは、足す前にユーザーに相談する。

### Windowsで動かす

- パスは`pathlib.Path`で扱い、ファイルは`encoding="utf-8"`を明示して開く。改行はLF（`.gitattributes`）
- POSIXにしかないもの（`fcntl`、`signal.SIGKILL`、`os.fork`など）を使わない
- Windowsでは、ほかのプロセスが開いているファイルの`os.replace`が`PermissionError`になることがある。短い間隔で数回やり直す

## コードの書き方

- Python 3.14の機能を使う（構想7.3節）。`dataclass(slots=True, frozen=True, kw_only=True)`、`StrEnum`、`match`文、`uuid.uuid7()`、`datetime.fromisoformat`と`datetime.UTC`、括弧なしの`except A, B:`、`type`文、型引数の構文（`def f[T](...)`）。`from __future__ import annotations`は書かない
- 時刻と待ちは`Clock`を引数で受け取る。`time.sleep`、`time.monotonic`、`datetime.now`を直接呼んでよいのは`clock.py`だけである
- 日時はUTCで持ち、UTCのISO 8601で書き出す。Coupaの`updated-at`（`+09:00`付き）は読んだらすぐUTCに直す
- Coupaのキーの名前（`updated-at`か`updated_at`か）はコードに書かず、リソースの設定から読む（計画4章）
- ログは`logging.getLogger(__name__)`で書き、`extra={"event": ...}`で種類を付ける。メッセージは日本語
- 利用者に見せるメッセージ、docstring、コメントは日本語で書く。コメントには「なぜそうするか」を書く

## テスト

- 偽のCoupaと`FakeClock`で試す。共通のfixtureは`tests/conftest.py`にある（`clock`、`make_scenario`、`make_client`）
- 計画、取得、書き込みを通す試験は`harness`（`conftest.Harness`）を使う。`harness.plan()`で計画を作り、`harness.loader(plan_file, fake)`で`run`する。再起動は、計画ファイルを読み直し、偽のCoupaを作り直すことで再現する（`loader`は既定で読み直す）
- BigQueryは`tests/fake_bigquery.py`の偽物で試す。本物のクライアントをテストで作らない
- 実際に待つテストを書かない。待ちは`clock.sleeps`で確かめる
- 障害は、シナリオの`faults`で起こす。`page`は、そのリソースの一覧で200を返した回数に1を足した数で数える。最大id・最小idの問い合わせ（`limit=1`）も数に入る。`times: null`なら起こし続ける
- 新しい障害や偽のCoupaの振る舞いを足すときは`fake-coupa`のskill（`.claude/skills/fake-coupa/SKILL.md`）に従う
- 計画9.7節の障害の試験は、どれも最後に`show check`と同じ整合の検査がOKになることを確かめる

## 仮定

偽のCoupaは、計画4章の仮定（`id[gt]`と`id[lt_or_eq]`の同時指定、`fields`の書き方、50件の上限など）の上に作っている。
新しい仮定を置いたら計画4章の表に足し、仮定に頼るコードは`paginate.py`、`planner.py`、リソースの設定に寄せる。

## ドキュメント

- `docs/concept.md`と`docs/plan.md`は版を持つ。内容を変えたら冒頭の版と日付を上げ、末尾の改訂履歴に1行足す
- である調で書く。一文に一つのことを書き、結論を先に書く。「〜することができる」「重要です」のような空句を書かない
- 計画から外れた実装をしたときは、黙って進めずに、計画を直すか、ユーザーに伝える

## git

- コミットとpushは、ユーザーに頼まれたときだけ行う
- コミットメッセージは`<type>: 日本語の件名`（`~/.githooks/commit-msg`が検査する）。scopeを付けるときは`.cursorrules`の形に従う
- hookに弾かれたらメッセージを直す。`--no-verify`は使わない
- ブランチはmainだけを使う
