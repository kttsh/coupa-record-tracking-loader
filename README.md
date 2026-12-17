# coupa-record-tracking-loader

CoupaからRecord Tracking Satellite（RTS）へ、idの範囲ごとに初期ロードとリフレッシュを行うローダー。
考え方は`docs/concept.md`、作る順番は`docs/plan.md`にある。

## 準備

Python 3.14と`uv`を使う。

```sh
uv sync
cp .env.example .env   # 値を入れる。既定は偽のCoupaとSQLite
```

既定（`SOURCE=fake`、`SINK=sqlite`）では、Coupaの資格情報もBigQueryも要らない。
実環境では、envファイルを用途ごとに分ける（`.env.coupa-sqlite`、`.env.coupa-bq-verify`など。`docs/plan.md`のT0）。`.env.*`は`.env.example`を除いてgitの対象外である。
偽のCoupaは`examples/fake_scenario.json`のデータを返す。

## 使い方

```sh
uv run --env-file .env record-tracking plan                                  # 対象の全リソース
uv run --env-file .env record-tracking plan --resources purchase_orders,invoices
uv run --env-file .env record-tracking plan --resources invoices --id-from 30001 --id-to 40000  # リフレッシュ
uv run --env-file .env record-tracking run --plan plans/<計画ID>.json
uv run --env-file .env record-tracking status --plan plans/<計画ID>.json
uv run --env-file .env record-tracking show                                  # リソースごとの概要
uv run --env-file .env record-tracking show cycles --status failed
uv run --env-file .env record-tracking show id --resource invoices --id 30005
uv run --env-file .env record-tracking show check --plan plans/<計画ID>.json
uv run --env-file .env record-tracking export --target dev --dry-run         # 書き出すものを数えるだけ
uv run --env-file .env record-tracking export --target dev                   # SQLite → mhi-gcp-general-lake-jp-dev.bronze_tracking
uv run --env-file .env record-tracking export --target prd --sqlite data/coupa.sqlite3  # 本番。プロジェクト名の入力を求める
```

| コマンド | 内容 |
| --- | --- |
| `plan` | 最小idと最大idを取得し、idの範囲に分けた計画ファイル（`plans/<計画ID>.json`）を作る |
| `run` | 計画ファイルの範囲を順に取得し、RTS、ロードの記録の順に書き込む。もう一度実行すると続きから進める |
| `upload` | 取得済みで書き込みが終わっていない範囲（NDJSONが`data/`に残っているもの）を書き込む |
| `status` | 計画ファイルの範囲を状態別に数え、残りの時間の目安を出す |
| `show` | SQLiteに書き込んだ結果を表で出す（`cycles`、`id`、`check`） |
| `verify` | RTSとBronzeのidの数を比べる（BigQuery。Bronzeは全件ロードで取得したidの範囲だけを数える。dry runの読み取り量を確かめてから実行する。`--yes`で確認を省く） |
| `export` | SQLiteに入ったRTSとロードの記録を、BigQuery（`--target dev`か`prd`）に書き出す。書き出し済みのロードは飛ばす。もう一度実行すると続きから書き出す |

止めるときはCtrl+Cを押す。ページの区切りで止まり、それまでの行と`status = stopped`のロードの記録を書き込む。
次の`run`で`last_id + 1`から続ける。すぐに止めるにはもう一度Ctrl+Cを押す。この場合と、`taskkill /F`やPCの再起動で止まった場合は、取得中だった範囲を次の`run`で最初から取得し直す。

続けて3つの範囲が失敗すると`run`は止まる（`MAX_CONSECUTIVE_FAILURES`で変えられる）。ログで理由を確かめてから、もう一度`run`を実行する。

### 作られるもの

| 場所 | 中身 |
| --- | --- |
| `plans/<計画ID>.json` | 計画ファイル。範囲ごとの試行と状態。手で書き換えない |
| `data/<load_cycle_id>.ndjson` | RTSの行。書き込んだあとも残す |
| `data/<load_cycle_id>.cycle.ndjson` | ロードの記録の1行 |
| `data/export/` | `export`の書き出し中のバッチ（`<project>.<dataset>.pending.json`）、ロック、NDJSON。書き終えたら消える |
| `data/local.sqlite3` | `SINK=sqlite`の書き込み先。DB Browser for SQLiteなどで開ける（ビュー`v_resource_summary`、`v_cycles`、`v_check`） |
| `logs/<開始日時>_<コマンド>.log` | JSON Linesのログ。ページごとの件数、時間、再試行の回数 |

### 設定

`.env.example`に一覧がある。主なものは次のとおり。

| 変数 | 内容 |
| --- | --- |
| `SOURCE` | `fake`（既定）か`coupa` |
| `SINK` | `sqlite`（既定）か`bigquery` |
| `RESOURCES_FROM` | `file`（既定、`examples/resources.json`）か`bigquery`（`record_tracking_resources`） |
| `MAX_CONSECUTIVE_FAILURES` | 続けて失敗したら`run`を止める範囲の数（既定は3） |

CoupaのAPIのキーの名前（`updated-at`、発注明細の`order-header-id`）は`config/api_keys.json`に書く。
`record_tracking_resources`にはこれを書く列が無いので、`RESOURCES_FROM=bigquery`でもこのファイルを重ねて使う。

### SQLiteからBigQueryへの書き出し（export）

取り込み（`run`）はSQLiteに書き、`export`でBigQueryに書き出す。取り込みと書き出しは別のPCで行ってよい。
書き出し先は`--target`で選ぶ。データセットとテーブルは`terraform/`で先に作っておく（`terraform/README.md`）。

| `--target` | 書き出し先（既定） | 変数 |
| --- | --- | --- |
| `dev` | `mhi-gcp-general-lake-jp-dev.bronze_tracking` | `BQ_DEV_PROJECT`、`BQ_DEV_DATASET`、`BQ_DEV_LOCATION`、`BQ_DEV_JOB_PROJECT`、`BQ_DEV_CREDENTIALS` |
| `prd` | `mhi-gcp-general-lake-jp-prd.bronze_tracking` | `BQ_PRD_PROJECT`ほか同じ |

- SQLiteは読み取り専用で開く。`run`の実行中でも書き出せる
- 単位はロードの記録である。ロードの記録がまだ無いRTSの行（`run`の途中で止まった範囲）は書き出さず、数だけ出す。`run`か`upload`を終えたあとの`export`で書き出される
- 書き出し先の`record_tracking_load_cycles`にすでにあるロードは書き出さない。何度実行しても二重にならない
- ロードをまとめたバッチ（RTSの行が20万行まで。`--batch-rows`で変えられる）ごとに、RTS、ロードの記録の順にload jobで書く。Ctrl+Cや異常終了で止まったら、もう一度実行すると同じバッチを同じjob IDで書き直す
- `prd`では、書き込む前にプロジェクト名の入力を求める（`--yes`で省く）
- 書き込めるのは`bronze_tracking`だけである。`BQ_*_DATASET`にほかのデータセットを指定すると、設定の誤りとして止まる
- 別のPCのSQLiteを持ってくるときは、`run`を止めてから`data/*.sqlite3`を`-wal`、`-shm`のファイルごと写す

### 実環境の計測（フェーズ7）

```sh
uv run --env-file .env python scripts/probe.py --pages 20
```

14リソースについて、keyset paginationが通るか、`fields`の効き（バイト数）、`updated-at`の形、1ページの時間（中央値と95パーセンタイル）、発注ヘッダに埋め込んだ発注明細の欠けを測り、`docs/probe-results.md`に書く。
応答の中身（名前、金額など）は書かない。`SOURCE=fake`でも動くので、先に手元で試せる。

## Windowsでの確認（M1）

担当者のWindows PCで、次を1回ずつ行う。どれも最後に`show check`が「すべてOK」になればよい。

1. `uv sync`のあと、`uv run pytest`がすべて通ることを確かめる
2. `.env`を作らずに（既定の`SOURCE=fake`、`SINK=sqlite`で）`plan`、`run --plan ...`、`show`、`show check --plan ...`を実行する
3. Ctrl+Cの確認: `SOURCE=fake`のまま`RATE_LIMIT_RPS=2`を付けて（PowerShellなら`$env:RATE_LIMIT_RPS = "2"`）新しい`plan`と`run`を始め、範囲の取得中にCtrl+Cを1回押す。「止めます」と出て`stopped`で終わることを確かめ、もう一度`run`して最後まで通す
4. `taskkill /F`の確認: 同じく`RATE_LIMIT_RPS=2`で`run`を始め、別のコンソールで`taskkill /F /IM python.exe`（ほかのPythonを止めないよう、`tasklist`でPIDを確かめて`/PID`で指定してもよい）を実行する。もう一度`run`すると「前の取得が途中で止まっていました」と出て、同じ範囲を最初から取得し直すことを確かめる
5. 3と4のあとに`show check --plan ...`が「すべてOK」になることを確かめる

## 開発

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
uv run pyright
```

テストはCoupaにもBigQueryにも接続しない。偽のCoupa（`src/coupa_record_tracking_loader/fake/`）に障害を起こさせ、
時計（`clock.FakeClock`）を差し替えて、待ちを実際には待たずに試す。

## 構成

```
src/coupa_record_tracking_loader/
  cli.py          # コマンドの入口
  settings.py     # 環境変数を読む
  clock.py        # 時刻と待ち（テストで差し替える）
  code_version.py # ロードの記録に書くgitのSHA
  source.py       # 取得元の組み立て（SOURCE=fake / coupa）
  auth.py         # トークンの取得と更新
  http.py         # レート制限、応答の分類、再試行
  paginate.py     # keyset paginationとページの検査
  resources.py    # 対象リソースの設定
  planner.py      # 範囲の分割（plan）
  plan_file.py    # 計画ファイル
  rows.py         # RTSの行、ロードの記録の行、NDJSON
  runner.py       # runとuploadの本体
  sink.py         # 書き込み先のインターフェース（SINK=sqlite / bigquery）
  sqlite_sink.py  # SQLiteへの書き込み
  bq_writer.py    # BigQueryへの書き込み
  bq_export.py    # SQLiteからBigQueryへの書き出し（export）
  stop.py         # Ctrl+C
  status.py       # status
  table.py        # 表の整形
  show.py         # showと整合の検査
  verify.py       # 件数の確認
  tf_guard.py     # Terraformのplanの検査（bronze_trackingの外を変えない）
  probe.py        # 実環境の計測
  logging_setup.py
  files.py        # 一時ファイルからの置き換え
  fake/
    scenario.py   # 偽のCoupaのシナリオ（データと障害の定義）
    data.py       # データの生成
    coupa.py      # 偽のCoupa（MockTransportのhandler）
terraform/          # BigQueryのデータセットbronze_trackingとテーブル（terraform/README.md）
  schemas/        # テーブルの列（列の定義の正本）
  envs/           # dev.tfvars、prd.tfvars と状態の置き場所
sql/
  sqlite_schema.sql  # SQLiteのテーブルとビュー
  verify_counts.sql  # verifyのクエリ
config/
  api_keys.json   # CoupaのAPIのキーの名前
examples/
  resources.json  # record_tracking_resourcesの写し
  fake_scenario.json
scripts/
  probe.py        # 実環境の計測
  terraform_guard.py  # planを検査してからTerraformを適用する
docs/
  concept.md      # 構想
  plan.md         # 開発計画
  grand-design.md # 設計書（RTSと照合）
  bigquery-tables.md     # BigQueryのテーブルの仕様（terraform/が従う）
  record-tracking-ddl.sql  # 設計書付録のDDL（参考）とrecord_tracking_resourcesの初期値
AGENTS.md         # エージェント（Claude Code、Cursorなど）向けの指示。CLAUDE.mdはこれを読み込むだけ
.claude/skills/   # Claude Code向けの手順（implement-phase、fake-coupa）
```
