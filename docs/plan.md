# Coupa Record Tracking Satelliteローダー 開発計画

- 版: v0.3（2026-12-02）
- 前提資料: 「Coupa Record Tracking Satelliteローダー 構想 v0.3」（`docs/concept.md`、以下、構想）、「CoupaのRecord Tracking Satelliteと照合の設計 v0.2」（以下、設計書）
- 想定読者: ローダーを実装し、動かす担当者

## 1. 方針

1. 先に作りきる。CoupaとBigQueryには接続せず、偽のCoupaとSQLiteを相手に、`plan`から結果の閲覧までを手元で最後まで動かせる状態を最初の到達点にする（以下、M1）。実環境への接続はM1のあとに行う。
2. 外との境目は2か所だけにする。Coupaへの呼び出しは`httpx`のtransportで、書き込み先は`Sink`という小さなインターフェースで差し替える。M1では偽のCoupaとSQLiteを使い、あとで本物のCoupaと`BigQuerySink`に替える。取得、検査、再開の処理は、どちらの組み合わせでも同じコードが動く。
3. SQLiteの書き込みにも、BigQueryと同じ「job IDで二重を防ぐ」振る舞いを持たせる。こうすると、再開と二重書き込みの防止をM1の段階で試せる。
4. 障害の試験は、偽のCoupaに障害を起こさせて`pytest`で自動にする。初期ロードは逐次で48〜80時間かかり、途中で止まることはほぼ確実に起きる。再開したときに漏れも二重もないことが、このローダーで一番大事な品質である。
5. 開発はmacOSで行い、実行はWindowsで行う。M1の終わりに、担当者のWindows PCで同じ試験を通す。
6. 実環境に接続していない間は、Coupa APIの振る舞いを仮定して作る。その仮定は5章にまとめ、実環境に接続したら最初に確かめる。

## 2. フェーズの一覧

| フェーズ | 内容 | 主な成果物 | 目安 |
| --- | --- | --- | --- |
| 0 | 土台 | `pyproject.toml`、テストと検査の入口 | 0.5日 |
| 1 | 偽のCoupa | データの生成、障害の注入 | 1〜1.5日 |
| 2 | 取得の部品 | `settings`・`auth`・`http`・`paginate` | 1.5〜2日 |
| 3 | 計画と書き込み | `planner`・`plan_file`・`Sink`・`SqliteSink`、`plan`と`upload` | 2日 |
| 4 | 取得の本体 | `run`、`status`、ログ | 2日 |
| 5 | 結果の閲覧 | `show`、SQLiteのビュー | 1日 |
| 6 | 障害の試験 | 自動の試験、Windowsでの確認 | 1日 |
| **M1** | **作りきり** | **手元で`plan`→`run`→`show`が通る** | **計9〜10日** |
| 7 | 実環境への接続 | `BigQuerySink`、`record_tracking_resources`の読み込み、`scripts/probe.py`と計測結果 | 3〜4日 |
| 8 | 判断と構想の改訂 | 構想v0.4、見積もりの更新 | 0.5日 |
| 9 | 件数の確認 | `verify`、`sql/verify_counts.sql` | 1日 |
| 10 | 初期ロードの実施 | 全14リソースのロード、`verify`の結果 | 実行に3〜5日 |

目安は1人で進めた場合で、外部の待ち（11章）を含まない。フェーズ7以降に要るOAuthクライアントとサービスアカウントのキーは待ちが長くなりやすいので、M1を作っている間に依頼しておく。

## 3. M1までの構成

### 3.1 外との境目

```
           ┌────────────── 同じコード ──────────────┐
  Coupa ── │ auth / http / paginate → run → Sink    │ ── 書き込み先
           └────────────────────────────────────────┘
  M1:  偽のCoupa（httpx.MockTransport）          SqliteSink
  M1後: 本物のCoupa（httpx.HTTPTransport）       BigQuerySink
```

切り替えは`.env`で行う。

| 変数 | 値 | 内容 |
| --- | --- | --- |
| `SOURCE` | `fake`（既定）、`coupa` | 取得元 |
| `FAKE_SCENARIO` | ファイルの場所 | 偽のCoupaのデータと障害の定義。既定は`examples/fake_scenario.json` |
| `SINK` | `sqlite`（既定）、`bigquery` | 書き込み先 |
| `SQLITE_PATH` | ファイルの場所 | 既定は`data/local.sqlite3` |
| `RESOURCES_FROM` | `file`（既定）、`bigquery` | 対象リソースの設定の読み先。`file`のときは`examples/resources.json` |

`SOURCE=fake`のときは、Coupaの資格情報が無くても起動できる。

### 3.2 リポジトリの構成（構想8章への追加）

```
src/coupa_record_tracking_loader/
  ...（構想8章のとおり）
  sink.py                 # Sinkのインターフェースと、job IDで1回だけ書き込むload_once
  sqlite_sink.py          # SQLiteへの書き込み
  bq_writer.py            # BigQuerySinkと、record_tracking_resourcesの読み込み（フェーズ7）
  resources.py            # 対象リソースの設定（ファイル、BigQuery）とAPIのキーの名前
  rows.py                 # RTSの行、ロードの記録の行、NDJSON
  runner.py               # runとuploadの本体（構想のbq_writer.pyのうち書き込みの順序の部分）
  stop.py                 # Ctrl+Cでの停止
  status.py               # statusの集計
  show.py                 # 結果の閲覧
  verify.py               # 件数の確認（フェーズ9）
  probe.py                # 実環境の計測（フェーズ7。scripts/probe.pyから呼ぶ）
  fake/
    coupa.py              # 偽のCoupa（MockTransportのhandler）
    data.py               # データの生成
sql/
  sqlite_schema.sql       # SQLiteのテーブルとビュー
  verify_counts.sql       # フェーズ9
config/
  api_keys.json           # CoupaのAPIのキーの名前（updated-at、order-header-id）
examples/
  resources.json          # record_tracking_resourcesの写し（20行。ロードの対象は14リソース）
  fake_scenario.json      # 偽のCoupaのシナリオ
scripts/
  probe.py                # 実環境の計測（フェーズ7）
```

## 4. フェーズ0〜6: M1まで

### 4.1 フェーズ0: 土台

- `pyproject.toml`を作る。`requires-python = ">=3.14"`、依存は`httpx`と`google-cloud-bigquery`の2つ、`[project.scripts]`に`record-tracking = "coupa_record_tracking_loader.cli:main"`を書く。SQLiteは標準ライブラリの`sqlite3`を使うので、依存は増えない
- 開発用の依存（`[dependency-groups] dev`）に`pytest`、`ruff`、`pyright`を入れる
- `.python-version`（3.14）、`.gitignore`（`.env`、キー、`logs/`、`data/`、`plans/`、`.venv/`）、`.gitattributes`（`* text=auto eol=lf`）、`.env.example`、`README.md`の骨組みを置く
- `cli.py`に`argparse`の骨組みを作る。サブコマンドは`plan`、`run`、`upload`、`status`、`show`、`verify`の6つにする（`show`は構想に無い。12章の指摘9）

完了の条件: `uv run pytest`、`uv run ruff check`、`uv run ruff format --check`、`uv run pyright`が通り、`uv run record-tracking --help`が表示される。

### 4.2 フェーズ1: 偽のCoupa

`httpx.MockTransport`に渡すhandlerとして作る。外部のライブラリは使わない。

#### 返すもの

| エンドポイント | 振る舞い |
| --- | --- |
| `POST /oauth2/token` | トークンと`expires_in: 86399`を返す |
| `GET /api/{resource}` | `id[gt]`、`id[lt_or_eq]`、`id[in]`、`order_by=id`、`dir`、`limit`（50が上限）、`fields`を解釈して返す |

発注明細のシナリオに`parent.embedded_as`（`order-lines`）を書くと、発注ヘッダの各行に発注明細を埋め込んで返す。フェーズ7の計測（発注ヘッダに含めた発注明細の欠け）を手元で試すためである。

#### データ

シナリオのファイルで、リソースごとに件数、idの範囲、欠番の割合、乱数の種を決める。生成するデータは、本物に近い形にする。

- idは1から始めず、欠番を含める
- `updated-at`は`+09:00`付きの文字列にする
- `status_field`の値を持たせる。持たないリソースも作る
- 発注明細には`order-header-id`を持たせる
- `fields`で指定していないキーも、全項目のときは返す

#### 障害の注入

シナリオのファイルで、リソース、ページ番号、回数を指定して起こす。

| 障害 | 内容 |
| --- | --- |
| `429` | Retry-Afterあり・なしの両方 |
| `5xx` | 500、502、503、504 |
| `401` | トークンの失効 |
| `connect_error`、`read_timeout` | 例外を投げる |
| `unsorted` | 順序の崩れたページを返す |
| `out_of_range` | `id_to`を超えるidを含める |
| `ignore_fields` | `fields`を無視して全項目を返す |
| `ignore_order_by` | `order_by`を無視する |

完了の条件: 偽のCoupa自体のテストが通る。14リソースを数千件ずつ作るシナリオで、全件を取り出すのに数秒しかかからない。

### 4.3 フェーズ2: 取得の部品

| モジュール | 作るもの |
| --- | --- |
| `settings.py` | 環境変数を読み、`frozen`のdataclassにする。足りない変数はまとめて表示して止める。秘密情報の項目は`field(repr=False)`にする。`SOURCE=fake`のときはCoupaの資格情報を求めない |
| `auth.py` | client credentialsでトークンを取得する。取得後に5秒待つ。20時間で取り直す。401が返ったら1回だけ取り直す |
| `http.py` | `httpx.Client`を1つ使い回す。`Accept: application/json`、タイムアウトの明示、プロセス全体で1つのレート制限器、`match`文での応答の分類、指数バックオフとゆらぎ、Retry-After。`ConnectError`、`ReadTimeout`、`RemoteProtocolError`も再試行する |
| `paginate.py` | keyset paginationでページを順に返す。ページの検査（構想5.3）と、件数が50未満で終わる判定を持つ |

時刻と待ちは、`clock`と`sleep`を引数で受け取る形にする。テストでは偽の時計を渡し、5秒の待ち、バックオフ、20時間でのトークンの更新を、実際には待たずに試す。

完了の条件: 偽のCoupaに対して、フェーズ1の障害のそれぞれで期待どおりに再試行、取り直し、失敗をする。

### 4.4 フェーズ3: 計画と書き込み

#### `resources.py`

対象リソースの設定（エンドポイント、`status_field`、親のidの列、`full_load_chunk_ids`など）を読む。M1では`examples/resources.json`から読む。列の名前は、設計書付録の`record_tracking_resources`のDDLに合わせる。

DDLには、CoupaのAPIのキーの名前（`updated-at`、発注明細の`order-header-id`）を書く列が無い。`parent_id_column`はBronze側の列（`order_header_id`）で、APIのキーとは違う。APIのキーの名前は、ローダー専用の`config/api_keys.json`に書き、`RESOURCES_FROM`が`file`でも`bigquery`でも同じファイルを重ねる。`record_tracking_resources`の列は増やさない（2026-12-02決定）。

```json
{
  "default": {"updated_at_key": "updated-at"},
  "resources": {"purchase_order_lines": {"parent_id_key": "order-header-id"}}
}
```

親を持つロードの対象（発注明細）に`parent_id_key`が無ければ、設定の誤りとして止める。

#### `planner.py`と`plan`コマンド

- 最大idと最小idを取得し、最小idから`full_load_chunk_ids`の幅で範囲を分ける。最後の範囲の`id_to`は最大idにする。最小idから始めるのは、idが1から始まらないリソースで空の範囲を作らないためである
- 最大idと最小idを取得したあと、`id[gt]=最大id`と`id[lt]=最小id`が空であることを確かめる。`order_by`が無視されると、最大でないidを最大idとみなし、それより大きいidがどの範囲にも入らないためである。1リソースにつき4回の呼び出しになる
- `--resources`に加え、リフレッシュのために`--id-from`と`--id-to`を受け付け、指定した範囲だけの計画を作れるようにする。`--id-from`と`--id-to`は`--resources`と一緒にだけ使える（idの範囲はリソースごとに違うため）。範囲は最小idと最大idの内側に狭める
- 計画ファイルには`source_instance_id`も書き、`run`と`upload`で`.env`の値と違えば止める
- 計画IDはUUIDv7とし、計画ファイルは`plans/<計画ID>.json`に置く。リソースの設定は計画ファイルに写す

#### `plan_file.py`

計画ファイルは、範囲ごとに試行（attempt）の一覧を持つ。`failed`や`stopped`で終わった範囲の続きは、同じ範囲の新しい試行として記録する。

```json
{
  "format_version": 1,
  "plan_id": "019...",
  "created_at": "2026-12-01T12:00:00Z",
  "code_version": "a1b2c3d",
  "resources": { "purchase_orders": { "status_field": "status", "...": "..." } },
  "ranges": [
    {
      "resource": "purchase_orders",
      "id_from": 1,
      "id_to": 50000,
      "attempts": [
        {
          "load_cycle_id": "019...",
          "id_from": 1,
          "state": "done",
          "status": "stopped",
          "last_id": 23456,
          "rts_job_id": "rts_sat_019...",
          "cycle_job_id": "rts_cyc_019..."
        }
      ]
    }
  ]
}
```

試行の状態は次のように移る。

```
pending → fetching → fetched → rts_loaded → done
```

| 状態 | 意味 | `run`を再実行したときの扱い |
| --- | --- | --- |
| `pending` | 未着手 | 取得を始める |
| `fetching` | 取得中にプロセスが止まった | 同じ`load_cycle_id`で、試行の`id_from`から取得し直す |
| `fetched` | NDJSONを書いたが、RTSへの書き込みが終わっていない | 取得し直さず、NDJSONを書き込む |
| `rts_loaded` | RTSに書いたが、ロードの記録が終わっていない | ロードの記録だけを書き込む |
| `done` | ロードの記録まで書いた | `status`が`failed`か`stopped`なら、`last_id + 1`から新しい試行を作る。`succeeded`なら何もしない |

`load_cycle_id`は、その試行のロードの記録を書き終えるまで変えない。job IDが`load_cycle_id`から決まるので、変えると二重書き込みの防止が効かなくなるためである。

書き換えは一時ファイルに書いてから`os.replace`で置き換える。Windowsでは、ウイルス対策ソフトやエディターがファイルを開いていると`PermissionError`になることがあるので、短い間隔で数回やり直す。

#### `Sink`と`SqliteSink`

`Sink`は次の2つだけを持つ。

```python
class Sink(Protocol):
    def load(self, *, table: str, ndjson_path: Path, job_id: str) -> LoadResult: ...
    def get_job(self, job_id: str) -> JobState | None: ...
```

`LoadResult`は、書き込んだ行数と、job IDがすでにあったか（BigQueryの409に当たる）を返す。`run`と`upload`は`Sink`だけを見て、書き込み先がSQLiteかBigQueryかを知らない。

`SqliteSink`は次のように作る。

- テーブルは`sql/sqlite_schema.sql`で作る。`record_tracking_satellite`と`record_tracking_load_cycles`は、設計書付録のDDLと同じ列にする。日時はUTCのISO 8601の文字列で持つ
- `load_jobs`表（`job_id`が主キー、テーブル名、行数、状態、時刻）を持つ。行の追加と`load_jobs`への1行の追加を1つのトランザクションで行う。job IDがすでにあれば何も書かず、「すでにある」と返す。BigQueryの409と同じ振る舞いになる
- 1つのNDJSONは1つのトランザクションで書く。途中で失敗したら何も残らない（BigQueryのload jobと同じく、全部か何もないか）
- `PRAGMA journal_mode = WAL`にし、`run`の実行中でも別のターミナルから`show`で読めるようにする

#### NDJSONと`upload`コマンド

- NDJSONはUTF-8、改行はLFで、`data/<load_cycle_id>.ndjson`に書く。日時はUTCのISO 8601（`2026-12-01T03:00:00.000000Z`）で書く
- ロードの記録の1行も、取得し終えたときに`data/<load_cycle_id>.cycle.ndjson`に書く。`upload`は2つのファイルを書き込むだけで済み、取得したときの値（`started_at`、`api_calls`など）を失わない
- NDJSONは書き込んだあとも消さない。中身を確かめるためと、書き込み先を作り直すときのためである
- `upload`は、計画ファイルの`fetched`と`rts_loaded`の試行を探し、残りを書き込む
- `code_version`は、`git rev-parse --short HEAD`と`git status --porcelain`で作る。`git`が無い環境では`unknown`とする

完了の条件: 同じ範囲の`upload`を2回実行しても行が増えない。

### 4.5 フェーズ4: 取得の本体

- `run`: 計画ファイルの範囲を順に処理する。ページごとに行を`RtsRow`にしてメモリに集め、範囲を取得し終えたらNDJSONを書き、RTS、ロードの記録の順に書き込む
- 構想5.5の失敗と停止を実装する。Ctrl+Cは`signal`でフラグを立て、ページの区切りで止める。2回目のCtrl+Cでは、待たずに止める
- 行が1件も無い範囲は、RTSへの書き込みをせず、ロードの記録だけを書く
- 続けて決まった数の範囲が`failed`になったら、`run`を止める。トークンの失効やネットワークの断で、残りの範囲をすべて失敗させないためである。数は`MAX_CONSECUTIVE_FAILURES`（既定は3）で決める。書き込みの失敗も数に入れる。書き込み先の資格情報が切れたまま数十時間取得を続けないためである
- 書き込みに失敗したときは、NDJSONを残して次の範囲に進む（構想5.4）
- `logging_setup.py`: `logs/<開始日時>_<コマンド>.log`にJSON Linesで書く。`httpx`と`google`のロガーは`WARNING`以上にし、トークンや秘密情報がログに出ないようにする。コンソールには範囲ごとの進捗と、警告以上（再試行、書き込みの失敗など）だけを出す
- `status`: 計画ファイルを読み、リソースごとの範囲の数を状態別に数え、平均のページ時間から残りの時間を出す

完了の条件: `SOURCE=fake`、`SINK=sqlite`で、14リソースの`plan`、`run`、`status`が最後まで通る。

### 4.6 フェーズ5: 結果の閲覧

`show`は、SQLiteに入った結果をターミナルに表で出す。表の整形は標準ライブラリで書き、依存は増やさない。

| コマンド | 出すもの |
| --- | --- |
| `show` | リソースごとの概要。行数、idの数、最小と最大のid、ロードの回数（`succeeded`、`failed`、`stopped`の別）、最後にロードした時刻 |
| `show cycles [--resource X] [--status failed]` | ロードの記録の一覧。`load_cycle_id`、範囲、`last_id`、`completed`、行数、時刻 |
| `show id --resource X --id N` | 1つのidについて、RTSに入っているすべての版（`src_updated_at`、`src_status`、`load_cycle_id`） |
| `show check` | 整合の検査。結果を「OK」「NG」と件数で出す |

`show check`で確かめるのは次のとおりである。フェーズ6の試験の判定にも、実環境でのSQLの確認にも、同じ内容を使う。

1. `(resource, id, load_cycle_id)`の重複が0件である
2. 同じ`load_cycle_id`のロードの記録が2行以上ない
3. RTSにあってロードの記録が無い`load_cycle_id`が0件である
4. ロードの記録の各行について、`load_cycle_id`が同じRTSの行が、`id_from`から`last_id`の間に収まっている
5. ロードの記録の`records`と、`load_cycle_id`が同じRTSの行数が一致する（一部だけ書けたロードを見つける）
6. 計画ファイルの範囲が、ロードで覆われている（`--plan`を付けたとき）。`succeeded`のロードは`id_from`〜`id_to`を、`failed`と`stopped`のロードは`id_from`〜`last_id`を覆うとみなす。続きの試行は`last_id + 1`から始まるので、試行を合わせて範囲を覆えばよい

同じ集計を`sql/sqlite_schema.sql`のビュー（`v_resource_summary`、`v_cycles`、`v_check`）としても置く。`show`はビューを読むだけにし、DB Browser for SQLiteなどの道具で開いたときにも同じ表を見られるようにする。

完了の条件: フェーズ4のロードのあと、`show`の各コマンドで結果を確かめられ、`show check`がすべてOKになる。

### 4.7 フェーズ6: 障害の試験

偽のCoupaの障害と、`Sink`の偽物で、次を`pytest`の試験にする。どれも最後に`show check`がOKになることを確かめる。

| 試験 | 起こし方 | 期待する結果 |
| --- | --- | --- |
| Ctrl+Cで止める | 決まったページの取得後に停止のフラグを立てる | `status = stopped`の行が入り、再実行で`last_id + 1`から続く |
| プロセスの異常終了 | 決まったページで例外を投げて抜ける | 何も書かれず、再実行でその範囲を最初から取得する |
| 書き込みの失敗 | `Sink`の偽物で失敗させる | NDJSONが残り、次の範囲に進む。あとの`upload`で書き込める |
| 書き込みと計画の更新の間での停止 | RTSへの書き込みの直後に例外を投げて抜ける | 再実行で「すでにある」となり、行が二重に入らない |
| 前のjobが失敗していた | `load_jobs`に失敗のjobを置いておく | 別のjob ID（`_r1`）で書き込む |
| 再試行の上限 | 503を上限より多く返す | `failed`と`last_id`が入る |
| 続けての失敗 | `connect_error`を返し続ける | 決まった数の範囲で`run`が止まる |
| トークンの失効 | 401を返す | 取り直して続く |
| ページの検査の失敗 | `unsorted`、`out_of_range`、`ignore_order_by` | `failed`と理由が入る |
| `fields`が効かない | `ignore_fields` | 警告がログに出て、取得は続く |

加えて、担当者のWindows PCで、本物のCtrl+Cと`taskkill /F`を1回ずつ試す。

完了の条件（M1）: 上の試験がmacOSとWindowsで通り、Windowsで`plan`→`run`→`show`を手で通せる。

## 5. M1で置く仮定

偽のCoupaは、次の仮定で作る。フェーズ7で最初に確かめ、違っていたら偽のCoupaと本体の両方を直す。

| 仮定 | 違っていたときに直す場所 |
| --- | --- |
| `id[gt]`と`id[lt_or_eq]`を同時に指定でき、`order_by=id&dir=asc`で昇順に返る | `paginate.py`。取り方を変える必要がある |
| `dir=desc&limit=1`で最大のidが取れる | `planner.py` |
| `fields`はJSONの配列で指定し、キーはハイフン（`updated-at`）で書く | `config/api_keys.json`のキーの名前 |
| `id[lt]`が使える（最小idの確かめ） | `planner.py` |
| `id[in]`にカンマ区切りでidを並べられる（計測だけで使う） | `probe.py` |
| 発注ヘッダに埋め込む発注明細のキーは`order-lines` | `scripts/probe.py`の`--embedded-key` |
| `updated-at`はタイムゾーン付きのISO 8601で返る | `RtsRow`への変換 |
| 1ページの上限は50件 | `paginate.py`の終わりの判定 |
| トークンの応答は`access_token`と`expires_in`を持つ | `auth.py` |

キーの書き方は、公式の例（`invoice_number`）がアンダースコアで、構想11章の例（`updated-at`）がハイフンである。どちらでも動くように、キーの名前はコードに書かず、`config/api_keys.json`から読む。

## 6. フェーズ7〜10: M1のあと

### 6.1 フェーズ7: 実環境への接続

| 作業 | 内容 |
| --- | --- |
| `BigQuerySink` | load jobで書く。`NEWLINE_DELIMITED_JSON`、`WRITE_APPEND`、`CREATE_NEVER`、`max_bad_records = 0`。jobが終わったら`output_rows`がNDJSONの行数と一致することを確かめる。409のあとは`get_job`で結果を見る（12章の指摘1） |
| `resources.py` | `RESOURCES_FROM=bigquery`で`record_tracking_resources`から読む |
| `scripts/probe.py` | 14リソースについて、5章の仮定、スコープ、`fields`の効き（バイト数）、1ページあたりの時間（中央値と95パーセンタイル）、発注ヘッダに含めた発注明細の欠けを測り、`docs/probe-results.md`にまとめる |
| 接続の確認 | 担当者のWindows PCから、プロキシとサービスアカウントのキーでBigQueryに書けること。`CERTIFICATE_VERIFY_FAILED`が出ないこと |
| 検証用のデータセットでの試験 | フェーズ6の試験のうち、Ctrl+C、`taskkill /F`、書き込みの失敗を、`SINK=bigquery`で手で行う。`show check`と同じ内容をSQLで確かめる |

SQLiteは、M1のあとも`SINK=sqlite`で使える状態に残す。本番の前の小さな試し取りや、BigQueryに入れる前の中身の確認に使う。

### 6.2 フェーズ8: 判断と構想の改訂

| 決めること | 判断の材料 |
| --- | --- |
| 発注明細の取り方（構想12章の未決1） | 発注明細の一覧で`fields`が効くか。発注ヘッダに含めたときに明細が欠けないか。ヘッダに含める場合は設計書9章の手順2が変わるので、設計書の担当と合意する |
| `fields`が効かないリソースの扱い | 全項目のまま取得し、時間の見積もりに反映する |
| keyset paginationが通らないリソースの扱い | 対象から外すか、別の取り方を考える |
| 全体の実行時間 | 1ページあたりの時間 × コール数で見積もりを更新し、並列にするか（構想12章の未決3）を決める材料にする |

決めた内容と12章の指摘を反映し、構想をv0.4に改訂する。

### 6.3 フェーズ9: 件数の確認

- `sql/verify_counts.sql`を書く。リソースごとに、RTSのidの数とBronzeのidの数を比べる
- `verify`は、先にdry runで読み取り量を表示し、確認してから実行する。`--yes`で確認を省き、`--resources`で対象を絞る
- 結果は、リソースごとにRTSのidの数、Bronzeのidの数、両方にあるidの数、片方にだけあるidの数を出す。Bronzeにだけあるidは、一覧に出ないレコードか削除の候補である（設計書14章の未決6）

### 6.4 フェーズ10: 初期ロードの実施

始める前に、次をそろえる。

- 設計書14章の未決7の合意（秒間の上限と並列数）を得て、Coupaの管理者とDataSpiderの担当に実行の期間を伝える
- Windows PCの電源の設定で、スリープと自動の再起動を止める（`powercfg`、Windows Updateの再起動の時間帯）
- `data/`と`logs/`のディスクの空きを確かめる

進め方は次のとおりである。

1. 件数の少ないリソースから始め、本番のテーブルで1リソースを最後まで通す。ここで本番の1ページあたりの時間を測り、残りの見積もりを直す
2. 残りの小さいリソースを流す
3. 主な4リソースを流す。毎日`status`とログを見て、`failed`の範囲があれば理由を確かめる
4. すべて終わったら、`upload`で残りが無いことを確かめ、`verify`を実行する
5. 結果を設計書の担当に伝え、設計書10章と14章の未決2の担当の記述を直す（構想12章の未決5）

## 7. 前提として必要なもの

| もの | 用途 | 誰に頼むか | 要るフェーズ |
| --- | --- | --- | --- |
| 設計書付録のDDL | SQLiteのテーブルと`examples/resources.json`の形 | 手元の設計書 | 3 |
| OAuthクライアント（client credentials、14リソースの読み取りのスコープ） | Coupaの呼び出し | Coupaの管理者 | 7 |
| サービスアカウントのキーと権限（`BQ_JOB_PROJECT`での`bigquery.jobUser`、書き込み先のテーブルへの追記、`record_tracking_resources`とBronzeのテーブルの読み取り） | BigQuery | GCPの管理者 | 7、9 |
| 検証用のデータセット（本番と同じDDLのテーブル） | フェーズ7の試験 | procurement-management、または自分で作る | 7 |
| 本番のテーブルと`record_tracking_resources`の中身 | 本番のロード | procurement-management | 7、10 |
| リソースとBronzeのテーブルの対応 | `verify` | Bronzeの担当 | 9 |
| 利用量の合意（設計書14章の未決7） | 本番のロード | Coupaの管理者、DataSpiderの担当 | 10 |
| リポジトリの置き場所 | このリポジトリにはまだoriginが無い。社内のコードをどこに置くかを決める | 担当者 | 0 |

M1に要るのは設計書付録のDDLだけである。フェーズ7以降に要るものは、M1を作っている間に依頼しておく。

## 8. リスク

| リスク | 起きたときの影響 | 対応 |
| --- | --- | --- |
| 5章の仮定が外れる | M1で作った取得の処理を直す | 外との境目を`paginate.py`とリソースの設定に寄せておき、直す場所を限る。フェーズ7の最初に確かめる |
| 偽のCoupaが本物と違う振る舞いをする | M1の試験が通っても、本番で失敗する | フェーズ7の計測で得た応答の例を、偽のCoupaのテストのデータに取り込む |
| 一部のリソースで`order_by=id`や`id`の範囲指定が効かない | そのリソースはkeyset paginationで取れない | フェーズ8で扱いを決める。実行時はページの検査で止まる |
| `fields`が効かないリソースが多い | 1ページの時間が延び、全体が80時間を超える | フェーズ8で見積もりを直し、並列にするかを未決7の合意に含める |
| 社内のプロキシがTLSを検査している | CoupaにもBigQueryにも接続できない | フェーズ7で確かめる。起きたら証明書の扱いを構想に足す |
| 数日にわたる実行の途中で、PCの再起動やスリープが起きる | 取得中の範囲1つ分を失う | 電源の設定で防ぐ。起きても再実行で続きから取れることを、フェーズ6で確かめておく |
| 一覧に出ないレコードがある（設計書14章の未決6） | RTSの件数がBronzeより少なくなる | フェーズ10の`verify`で差を出し、設計書の担当と扱いを決める |

## 9. 構想への指摘

構想v0.4で、次を決める。

1. 409を「書き込み済み」とみなす扱い（構想6.2）。409は「そのjob IDのjobがすでにある」という意味で、そのjobが成功したとは限らない。前のjobが失敗していた場合に書き込み済みとすると、その範囲のRTSの行が抜ける。`get_job`で結果を見てから判断し、失敗していれば`_r1`のように番号を付けたjob IDで投入し直す
2. 計画ファイルの状態（構想6.1）。「未着手、取得中、完了」の3つでは、NDJSONを書いたがBigQueryに書き込めていない範囲と、RTSだけ書けた範囲を表せない。`fetched`と`rts_loaded`を足し、範囲ごとに試行の一覧を持つ（4.4）
3. 行が0件の範囲の扱い。RTSには書かず、ロードの記録だけを書く
4. `fields`のキーの書き方。ハイフンとアンダースコアのどちらで効くかを、フェーズ7で確かめる
5. 範囲の始まり。1からではなく、最小のidから始める
6. `status`コマンドの中身。構想にはコマンドの名前しかない。4.5の内容にする
7. 続けて失敗したときの打ち切り。構想5.5では範囲ごとに失敗を書いて次へ進むので、ネットワークが切れたままだと全範囲が`failed`になる
8. 失敗の理由を書く場所。構想5.5の「理由を書く」に当たる列が、`record_tracking_load_cycles`のDDLにあるかを確かめる。無ければログにだけ書く
9. SQLiteと`show`の追加。構想7.2では、途中経過をSQLiteに持つ案を採らなかった。今回のSQLiteは途中経過ではなく書き込み先の1つで、どこから続けるかは引き続き計画ファイルで決める。構想の7.1、7.2、8章、9章に、`Sink`、`SqliteSink`、`show`、`SOURCE`、`SINK`を足す

## 改訂履歴

- v0.3（2026-12-02）: フェーズ3〜6（M1）と、フェーズ7・9のコードを作った結果を反映した。APIのキーの名前を`config/api_keys.json`に置いた。最大id・最小idの確かめの問い合わせ、ロードの記録のNDJSON、`show check`の検査の番号と覆いの定義、連続の失敗に書き込みの失敗を含めること、`MAX_CONSECUTIVE_FAILURES`、`verify`の引数、5章の仮定（`id[lt]`、`id[in]`、`order-lines`）を足した

- v0.2（2026-12-01）: 実環境への接続を後に回し、偽のCoupaとSQLiteで手元で作りきる順番に入れ替えた。M1（作りきり）を置いた。`Sink`、`SqliteSink`、結果の閲覧（`show`）、偽のCoupaのフェーズを足した。障害の試験を`pytest`で自動にした。疎通と計測はフェーズ7に移した
- v0.1（2026-12-01）: 初版
