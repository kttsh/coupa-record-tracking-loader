# Coupa Record Tracking Satelliteローダー 構想

- 版: v0.3（2026-12-01）
- 前提資料: 「CoupaのRecord Tracking Satelliteと照合の設計 v0.2」（以下、設計書）
- 想定読者: ローダーを実装し、動かす担当者
- リポジトリ: `coupa-record-tracking-loader`（Pythonのパッケージは`coupa_record_tracking_loader`、コマンドは`record-tracking`）

## 1. 結論

設計書のRecord Tracking Satellite（RTS）に初期ロードとリフレッシュを行うプログラムを、独立したリポジトリとして新しく作る。Windowsで動かし、言語はPython 3.14とする。`uv run`で起動する。

Coupaからは、idの範囲1つ（初期値で約1,000コール）をメモリに集め、取得し終えたらBigQueryへload jobで書き込む。途中経過はローカルのデータベースに持たない。どの範囲まで終わったかは、計画ファイルとBigQueryの`record_tracking_load_cycles`でわかる。プロセスが止まって失うのは、取得中だった範囲1つ分だけである。BigQueryには範囲ごとに決めたjob IDで書き込むので、再実行しても同じ範囲が二重に入らない。

秘密情報は`.env`に置き、`uv run --env-file .env`で読み込む。GCPはサービスアカウントのキーで認証する。社内のプロキシは`.env`の`HTTPS_PROXY`で指定する。ログは`logs`フォルダにファイルで書く。

外部の依存は`httpx`と`google-cloud-bigquery`の2つだけにする。日時の解析、UUIDv7、`.env`の読み込みなど、以前は追加のライブラリが必要だった処理を、Python 3.14の標準ライブラリと`uv`で済ませる（7.3節）。

## 2. 位置づけ

設計書10章では、初期ロードとリフレッシュをcoupa-reconに足すと決めていた。これをやめ、独立したリポジトリで作る（2026-12-01決定）。既存のcoupa-reconのコードは使わず、ゼロから作る。設計書10章の分担表と、14章の未決2の担当の記述は、この決定に合わせて直す必要がある。

| 担当 | 内容 |
| --- | --- |
| procurement-management | データセットとテーブルの作成（設計書付録のDDL） |
| 本リポジトリ | 初期ロードとリフレッシュ（`load_type = full_load`） |
| DataSpider | 初期ロード後の定常処理（lookback、全件ロード、ID指定のGET） |
| 未定 | 照合の更新（設計書9章のMERGE） |

### 2.1 本リポジトリが行うこと

- 対象リソースの全件ロードを、idの範囲ごとに行い、`record_tracking_satellite`と`record_tracking_load_cycles`に追記する
- 指定したリソースとidの範囲について、全件ロードをやり直す（リフレッシュ）。実行する条件は未決である（12章の未決4）

### 2.2 本リポジトリが行わないこと

lookbackとID指定のGETは、DataSpiderの担当なので行わない。`record_reconciliation`の更新、再取得した版のGCSへの出力、テーブルの作成も行わない。Coupaへの書き込みは一切せず、読み取りのスコープだけを使う。定期実行の仕組みは持たず、担当者が手で起動する。

## 3. 入力と出力

### 3.1 対象リソース

設計書11章の20リソースのうち、一覧APIを持つ14リソースが対象である。親のpayloadに埋め込まれて取り込まれる6つの子は、Coupaからロードしない。対象と設定の正は、BigQueryの`record_tracking_resources`とする。`plan`のときにこの表を読み、その時点の内容を計画ファイルに写して使う。

初期ロードの量は、設計書12章の見積もりで、主な4リソースが約28.6万コールである。残りの10リソースは本番の件数を測っていない。

### 3.2 RTSに書く値

| 列 | 入れる値 |
| --- | --- |
| `source_instance_id` | `.env`の値（例は`mssa-prd`） |
| `resource` | リソース名 |
| `id` | Coupaのid |
| `src_updated_at` | Coupaの`updated-at`をUTCに直した値 |
| `src_status` | `status_field`の値。`status_field`が無いリソースはNULL |
| `src_parent_id` | 発注明細だけ`order-header-id`。ほかはNULL |
| `http_status` | 200（一覧で取得できた行） |
| `load_datetime` | そのページを取得した時刻（UTC） |
| `load_cycle_id` | そのロードのUUID（UUIDv7） |
| `load_type` | `full_load` |
| `page_no` | ロードの中で何ページ目か（1始まり） |

### 3.3 ロードの記録に書く値

`record_tracking_load_cycles`には、ロード1回につき1行を書く。`id_from`と`id_to`はそのロードの範囲、`request_template`は実際に送ったクエリの雛形である。`status`は`succeeded`、`failed`、`stopped`のどれかで、`completed`は件数が50未満のページまで取得し終えたかを表す。`last_id`には最後に取得したidを書く。`code_version`には、起動時のリポジトリのコミットを記録し、コミットしていない変更があれば`-dirty`を付ける。

## 4. Coupa APIの制約と対応

Coupaの公開資料（compass.coupa.com）で確かめた制約と、ローダーでの扱いは次のとおりである。docs.coupa.comの新しい版は、ブラウザ以外から読めなかったため確かめていない。

| 項目 | 資料の記述 | ローダーでの扱い |
| --- | --- | --- |
| 1ページの件数 | 1回のGETで最大50件 | `limit=50`に固定する |
| 演算子 | `gt`、`lt`、`gt_or_eq`、`lt_or_eq`、`not_eq`、`in`などがある | `id[gt]`と`id[lt_or_eq]`でkeyset paginationを組む |
| 日時の書式 | ISO 8601の一部の形式。URLでは`:`を`%3A`、`+`を`%2B`にする | クエリはHTTPライブラリのparamsで渡し、エンコードをライブラリに任せる。`+09:00`の`+`が空白として送られると、範囲が気づかないうちにずれるため |
| `fields` | JSONで項目を指定する。例は`fields=["id","invoice_number",{"invoice_lines":["id","line_num"]}]` | `id`、`updated-at`、`status_field`、親のidだけを指定する |
| `fields`が使えるリソース | 公式の一覧（2023-11-02改訂）は17種類で、Purchase Orders、Invoices、Requisitions、Approvals、Suppliers、Users、Itemsなどを含む。Purchase Order Lines、受領、Accounts、Addresses、UOMs、ASNは載っていない | 発注明細などで`fields`が効くかを疎通で確かめる（12章の未決1） |
| `return_object` | 将来の版で廃止する予定とされている | 使わない |
| 呼び出しの上限 | 1テナントあたり毎秒25リクエスト、バースト20 | DataSpiderなどと共有するので、プロセス全体で1つのレート制限器を持つ。既定は逐次とする |
| 上限を超えたとき | 公式の資料に、429の扱いとRetry-Afterの記述は見当たらない | 429と5xxは指数バックオフとゆらぎで再試行する。Retry-Afterが返ったときはそれに従う |
| トークン | client credentialsで取得する。有効期限は24時間（`expires_in` 86399秒）で、20時間ごとの更新を勧めている | 20時間で取り直す。401が返ったら1回だけ取り直して再試行する |
| 取得直後のトークン | 取得してから少なくとも5秒待たないと、呼び出しが失敗することがある | 取得後に5秒待つ |
| `exported`フラグ | `exported=false`で、まだ出力していないレコードだけを取る方法を勧めている | 使わない。ほかの連携と共有している状態なので、RTSのロードで読み書きすると干渉する |
| 応答の形式 | 第三者の解説によると、指定しなければXMLで返る | `Accept: application/json`を必ず付ける |

## 5. 処理の流れ

コマンドは`plan`、`run`、`upload`、`verify`、`status`の5つである。

```
uv run --env-file .env record-tracking plan --resources purchase_orders,invoices
uv run --env-file .env record-tracking run --plan plans/<計画ID>.json
```

### 5.1 計画（`plan`）

リソースごとに`order_by=id&dir=desc&limit=1`で、開始時点の最大idを取得する。次に、`full_load_chunk_ids`（初期値は50,000）の幅でidの範囲を分け、範囲の一覧を計画ファイル（`plans/<計画ID>.json`）に書く。最後の範囲の`id_to`は、この最大idにする。ロード中に作られた新しいidを、不在と誤って判定しないためである（設計書10章）。

### 5.2 取得（`run`）

計画ファイルの範囲を順に取得する。範囲ごとに`load_cycle_id`をUUIDv7で振り、計画ファイルに書いてから取得を始める。ページは次のクエリで順に取得する。

```
GET /api/{resource}?id[gt]={前ページの最大id}&id[lt_or_eq]={id_to}
    &order_by=id&dir=asc&limit=50&fields=[...]
```

最初のページの`id[gt]`は`id_from - 1`とする。行はメモリに集める。1つの範囲は最大で約5万行なので、メモリには十分収まる。件数が50未満のページを取得したら、その範囲を取得し終えたとみなす。最後のページがちょうど50件のときは、次の空のページを取得して完了とする。

### 5.3 ページの検査

ページごとに次を確かめ、当てはまらなければその範囲を`failed`で終える。

- idが昇順に並んでいる
- どのidも前ページの最大idより大きく、`id_to`以下である

`order_by=id`がそのリソースで無視されていると、keyset paginationの前提が崩れ、取得漏れが起きる。この検査はそれを防ぐためのものである。`fields`で指定していないキーが返ってきたときは、`fields`が効いていない疑いとして警告をログに書く。

### 5.4 書き込み（`upload`）

範囲を取得し終えたら、RTSの行を`data/<load_cycle_id>.ndjson`に書き出し、BigQueryへload jobで追記する。続けて、`record_tracking_load_cycles`の1行を同じ方法で追記する。順序はRTSが先である。設計書5章の「ロードが終わったときに1行だけ追記する」に合わせ、ロードの記録がある範囲は、RTSの行がすべて入っている状態を保つ。書き込みが終わったら、計画ファイルのその範囲を完了にする。

BigQueryへの書き込みに失敗したときは、NDJSONを残したまま次の範囲の取得に進む。残ったファイルは、あとで`upload`を単独で実行して書き込む。

### 5.5 失敗と停止

設計書5章と10章の扱いに合わせる。

| 状況 | 扱い |
| --- | --- |
| HTTPエラーが再試行の上限を超えた | それまでに取得した行を書き込み、`status = failed`、`completed = FALSE`、`last_id`を書く |
| Ctrl+Cで止めた | ページの区切りで止め、それまでの行を書き込み、`status = stopped`を書く |
| ページの検査に通らなかった | それまでの行を書き込み、`status = failed`と理由を書く |
| プロセスが異常終了した | BigQueryには何も書かれない。次の`run`で、その範囲を最初から取得し直す |

`run`をもう一度実行すると、計画ファイルで未完了の範囲から続ける。`failed`か`stopped`で終わった範囲は、`id_from = last_id + 1`の新しいロードとして続きを取得する。

### 5.6 件数の確認（`verify`）

初期ロードのあと、リソースごとにRTSのidの数と、Bronzeのidの数を比べる。設計書14章の未決6（一覧に出ないレコードがあるか）を確かめるためである。クエリはリポジトリの`sql/`に置き、dry runで読み取り量を確かめてから実行する。

## 6. 二重書き込みの防止

### 6.1 計画ファイル

計画ファイルは、範囲ごとに`resource`、`id_from`、`id_to`、`load_cycle_id`、状態（未着手、取得中、完了）を持つJSONである。書き換えるときは、一時ファイルに書いてから置き換え、書きかけのファイルが残らないようにする。正はBigQueryのロードの記録で、計画ファイルは「次にどこから取得するか」を決めるためだけに使う。

### 6.2 BigQueryのjob ID

load jobのjob IDは、`load_cycle_id`から決める。RTSへのジョブは`rts_sat_{load_cycle_id}`、ロードの記録へのジョブは`rts_cyc_{load_cycle_id}`とする。

BigQueryは、すでにあるjob IDでジョブを作ろうとすると409（duplicate）を返す。ジョブの投入で5xxが返ったときは、ジョブが成功したかどうかが分からないため、再投入が必要になる。同じjob IDで再投入すれば、前の投入が成功していた場合は409が返るので、書き込み済みとして扱える。書き込みのあとで計画ファイルを更新する前にプロセスが止まった場合も、再実行で同じjob IDの409が返るので、二重には書き込まれない。

load jobには、テーブルごとの1日の上限があり、この上限は引き上げられない。失敗したジョブも上限に数えられる。そのため、ページごとではなく範囲ごとに1ジョブとする。

## 7. 技術スタック

### 7.1 選定

| 層 | 選定 | 理由 |
| --- | --- | --- |
| 言語・実行 | Python 3.14。`uv`で版と依存を固定し、`uv run`で起動する | 処理は応答を待つ逐次の呼び出しがほとんどで、言語の速さは実行時間に効かない。依存のWindows向けwheelが3.14でそろうことを確かめた（2026-12-01） |
| HTTP | `httpx`（同期の`Client`を1つ使い回す） | 接続を使い回すので、約29万回の呼び出しでTLSの接続を毎回作らずに済む。paramsのエンコードを任せられる |
| 再試行とレート制限 | 自作（`match`文で応答を分類する） | 分類と待ち時間の計算は数十行で書ける。依存を増やすほどではない |
| BigQueryへの書き込み | `google-cloud-bigquery`のload job | job IDを指定して投入できる。取り込みにクエリの料金がかからない |
| ファイル形式 | NDJSON | 既存のパイプラインと同じ形式で、中身を目で確かめられる。型はテーブルのスキーマで決まる |
| 秘密情報 | `.env`を`uv run --env-file .env`で読み込む | `python-dotenv`が要らない |
| GCPの認証 | サービスアカウントのキー。`.env`の`GOOGLE_APPLICATION_CREDENTIALS`でキーの場所を渡す | `google-cloud-bigquery`がこの環境変数を読む |
| プロキシ | `.env`の`HTTPS_PROXY` | `httpx`も、`google-cloud-bigquery`が使う`requests`も、この環境変数を読む |
| CLI | `argparse`（標準ライブラリ） | サブコマンドが5つで、依存を増やすほどではない |
| ログ | `logging`（標準ライブラリ）。`logs`フォルダにファイルで書く | 10章 |

### 7.2 採らなかった選択肢

| 候補 | 採らない理由 |
| --- | --- |
| SQLiteに途中経過を持つ | PCの再起動を考えないなら、失うのは取得中の範囲1つ分（約1,000コール）だけで済む。計画ファイルとBigQueryのロードの記録で、どこから続けるかがわかる |
| `tenacity`で再試行する | `match`文で書けば、Retry-Afterを含めても数十行で済む |
| Go・.NETで1つの実行ファイルにする | 担当者の環境にはすでに`uv`があり、得るものが少ない |
| BigQueryのストリーミング挿入、Storage Write API | 前者は課金され、重複の排除も保証されない。後者は、この量に対して実装が重い |
| asyncioやスレッドで並列に呼ぶ | 設計書10章の方針が逐次で、上限の毎秒25リクエストをDataSpiderと共有している |
| Bronzeの既存データからRTSの初期値を作る | Bronzeは照合される側なので、RTSの値はCoupaから取得する必要がある |

### 7.3 Pythonの新しい機能の使いどころ

依存とコードの量を減らすために、次の機能を使う。

| 機能 | 版 | 使いどころ | 減らせるもの |
| --- | --- | --- | --- |
| `uuid.uuid7()` | 3.14 | `load_cycle_id`を作る。UUIDv7は時刻順に並ぶので、IDの並びがロードの順になる | 外部のUUIDライブラリ |
| `datetime.fromisoformat()`と`datetime.UTC` | 3.11 | Coupaの`updated-at`（`+09:00`付き）を解析し、UTCに直す | `python-dateutil` |
| `match`文 | 3.10 | HTTPの応答を「成功」「トークンを取り直す」「再試行」「失敗」に分類する | `tenacity` |
| `enum.StrEnum` | 3.11 | `load_type`と`status`の値を定義する。値をそのままBigQueryのSTRING列に書ける | 値の書き間違い |
| `dataclass(slots=True, frozen=True, kw_only=True)` | 3.10 | 設定、範囲、RTSの1行を表す | 辞書のキーの書き間違い |
| 括弧なしの`except` | 3.14 | `except httpx.ConnectError, httpx.ReadTimeout:`のように、再試行する例外を並べる | 括弧 |
| 遅延評価の型注釈 | 3.14 | 前方参照の型注釈を文字列にせずに書ける | `from __future__ import annotations` |
| `uv run --env-file` | uv | `.env`を読み込んでから起動する | `python-dotenv` |
| `[project.scripts]` | uv | `uv run record-tracking run`のように、コマンド名で起動する | 起動用のスクリプト |

使い方の例を示す。

```python
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

import httpx


class LoadStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"


class Action(StrEnum):
    OK = "ok"
    REFRESH_TOKEN = "refresh_token"
    RETRY = "retry"
    FAIL = "fail"


@dataclass(slots=True, frozen=True, kw_only=True)
class RtsRow:
    resource: str
    id: int
    src_updated_at: datetime
    src_status: str | None
    src_parent_id: int | None
    load_datetime: datetime
    page_no: int


def classify(resp: httpx.Response) -> Action:
    match resp.status_code:
        case 200:
            return Action.OK
        case 401:
            return Action.REFRESH_TOKEN
        case 429 | 500 | 502 | 503 | 504:
            return Action.RETRY
        case _:
            return Action.FAIL


load_cycle_id = str(uuid.uuid7())
updated_at = datetime.fromisoformat("2026-11-25T13:05:12+09:00").astimezone(UTC)
```

フリースレッド版のPython（3.14で正式にサポート）とサブインタープリターは使わない。処理は逐次で、CPUを使う部分がほとんどないためである。

## 8. リポジトリの構成

```
coupa-record-tracking-loader/
  pyproject.toml          # requires-python = ">=3.14"、[project.scripts]
  uv.lock
  .python-version         # 3.14
  .env.example            # .envの雛形。値は空にする
  .gitignore              # .env、キー、logs/、data/、plans/ を除外する
  .gitattributes
  README.md
  src/coupa_record_tracking_loader/
    settings.py           # 環境変数を読み、dataclassにする
    auth.py               # トークンの取得と更新
    http.py               # httpx、レート制限、再試行
    paginate.py           # keyset paginationとページの検査
    planner.py            # 最大idの取得と、idの範囲の分割
    plan_file.py          # 計画ファイルの読み書き
    bq_writer.py          # NDJSONの作成とload job
    logging_setup.py      # logsフォルダへのファイル出力
    cli.py                # plan / run / upload / verify / status
  sql/
    verify_counts.sql     # RTSとBronzeのidの数の比較
  tests/
  docs/
    concept.md            # 本書
  logs/                   # 実行時に作る（gitの対象外）
  data/                   # NDJSON（gitの対象外）
  plans/                  # 計画ファイル（gitの対象外）
```

## 9. 設定と秘密情報

設定は、秘密情報も含めてすべて`.env`に書く。`.env`はgitに入れず、リポジトリには値を空にした`.env.example`だけを置く。

| 変数 | 内容 |
| --- | --- |
| `COUPA_HOST` | Coupaのインスタンスのホスト名 |
| `COUPA_CLIENT_ID`、`COUPA_CLIENT_SECRET` | OAuthクライアントの資格情報 |
| `COUPA_SCOPES` | 要求するスコープ（空白区切り） |
| `SOURCE_INSTANCE_ID` | RTSに書くテナントの識別子（例は`mssa-prd`） |
| `GOOGLE_APPLICATION_CREDENTIALS` | サービスアカウントのキーファイルの場所 |
| `BQ_PROJECT`、`BQ_DATASET` | 書き込み先（`mhi-gcp-general-lake-jp-prd`、`bronze`） |
| `BQ_JOB_PROJECT` | load jobを実行するプロジェクト。書き込み先と違う場合だけ指定する |
| `BQ_LOCATION` | データセットのロケーション |
| `RATE_LIMIT_RPS`、`MAX_RETRIES` | 秒間の上限と、再試行の回数 |
| `HTTPS_PROXY` | 社内のプロキシ（例は`http://proxy.example:8080`）。CoupaとBigQueryの両方への接続に使う |

サービスアカウントのキーファイルは、リポジトリの外に置く。`uv run --env-file`では、シェルですでに設定されている環境変数が`.env`の値より優先される。

## 10. 動かし方

| 項目 | 扱い |
| --- | --- |
| 起動 | `uv run --env-file .env record-tracking <コマンド>` |
| 止め方 | Ctrl+Cで止める。ページの区切りで止まり、それまでの行と`status = stopped`を書き込む |
| ログ | `logs/<開始日時>_<コマンド>.log`に、UTF-8のJSON Linesで書く。ページごとに、リソース、`load_cycle_id`、ページ番号、`last_id`、件数、応答時間、再試行の回数を記録する。コンソールには範囲ごとの進捗だけを出す |
| 証明書 | 今回は対応しない。社内のプロキシがTLSを検査していて、`CERTIFICATE_VERIFY_FAILED`で接続できないときに見直す |

## 11. 量と時間の見積もり

主な4リソースの約28.6万コールは、設計書12章の0.6〜1.0秒/ページで計算すると、逐次で約48〜80時間かかる。この秒数は全項目を取得したときの値で、`fields`で絞ったときの値はまだ測っていない。

短くする方法は2つある。どちらも疎通で測ってから決める。

- 2並列にし、秒間5リクエストに抑える。時間はおよそ半分になる。Coupa APIの利用量は、Coupa管理者とDataSpider担当との合意が要る（設計書14章の未決7）
- 発注明細を、発注ヘッダの一覧に含めて取得する。`fields=["id","updated-at","status",{"order-lines":["id","updated-at","status"]}]`のように指定する。発注明細の約11万コールが発注ヘッダの約5.8万コールに含まれ、全体は約18万コールになる見込みである。ただし、設計書9章の手順2（不在の判定）で、発注明細だけは発注ヘッダのidの範囲を単位にすることになり、設計の変更を伴う

BigQueryのload jobは、範囲ごとに2つ（RTSとロードの記録）で、初期ロード全体で数百ジョブの見込みである。

## 12. 未決事項

1. 発注明細の取り方。発注明細の一覧で`fields`が効くか。効かないときに、発注ヘッダの一覧に含めて取得するか
2. OAuthクライアントのスコープ。14リソースの読み取りがすべて付いているかを、テナントの`/oauth2/scopes`で確かめる
3. 並列数と秒間の上限。設計書14章の未決7の合意に含めるか
4. リフレッシュを実行する条件（設計書14章の未決2）
5. 設計書の修正。10章と14章の未決2の担当を、本リポジトリに書き換える

## 13. 次の一歩

全体を作る前に、`settings.py`、`auth.py`、`http.py`、`paginate.py`だけで疎通用のスクリプトを作り、設計書14章の未決5を測る。測るのは次の3つである。

- 14リソースそれぞれで、keyset paginationのクエリ（`id[gt]`と`id[lt_or_eq]`の同時指定、`order_by=id`、`dir`）が通るか
- 発注明細などで`fields`が効くか。全項目のときとレスポンスのバイト数を比べる
- 1ページあたりの時間

この結果で、発注明細の取り方と、全体の実行時間の見積もりが決まる。

## 改訂履歴

- v0.3（2026-12-01）: リポジトリ名を`coupa-record-tracking-loader`に決めた。プロキシは`.env`の`HTTPS_PROXY`で指定する形にした。サービスアカウントは運用の実例があるため、未決事項から外した
- v0.2（2026-12-01）: 秘密情報を`.env`に、GCPの認証をサービスアカウントのキーに、プロキシをシステムの設定に変えた。起動を`uv run`だけにした。PCのスリープと再起動、定期実行、証明書の対応を対象から外した。これに合わせてSQLiteをやめ、計画ファイルとBigQueryのロードの記録で続きを決める方式にした。失敗と停止の扱いは設計書5章のまま（`failed`・`stopped`の行と`last_id`）とした。Pythonを3.14に上げ、依存を`httpx`と`google-cloud-bigquery`の2つにした
- v0.1（2026-12-01）: 初版

## 出典

- 設計書: [CoupaのRecord Tracking Satelliteと照合の設計 v0.2](https://claude.ai/artifact/XZsHnLujEPgM6ouSj86nES)
- Coupa: [Querying Options](https://compass.coupa.com/en-us/products/product-documentation/integration-technical-documentation/the-coupa-core-api/get-started-with-the-api/querying-options)（50件の上限、演算子、日時の書式、`exported`）
- Coupa: [API Return Formats](https://compass.coupa.com/en-us/products/product-documentation/integration-technical-documentation/the-coupa-core-api/get-started-with-the-api/api-return-formats)（`fields`、`return_object`）
- Coupa: [API: Using the new API query parameter "fields"](https://compass.coupa.com/en-us/products/core-platform/integration-playbooks-and-resources/integration-knowledge-articles/api-using-the-new-api-query-parameter-fields-alternative-to-return-object)（`fields`が使えるリソースの一覧、`return_object`の廃止予定）
- Coupa: [Exception Handling and Error Codes](https://compass.coupa.com/en-us/products/product-documentation/integration-docs/the-coupa-core-api/get-started-with-the-api/exception-handling-and-error-codes)（毎秒25リクエスト、バースト20）
- Coupa: [OAuth 2.0 Getting Started with Coupa API](https://compass.coupa.com/en-us/products/core-platform/integration-playbooks-and-resources/integration-knowledge-articles/oauth-2.0-getting-started-with-coupa-api)（トークンの有効期限と20時間ごとの更新）
- Coupa: [OpenID Connect Clients](https://compass.coupa.com/en-us/products/product-documentation/integration-technical-documentation/the-coupa-core-api/oauth-2.0-and-oidc/openid-connect-clients)（トークンの取得方法、取得後5秒の待ち）
- 第三者の解説: [How to Build a Coupa API Integration（Truto）](https://truto.one/blog/how-to-build-a-coupa-api-integration-developer-tutorial-code-examples/)（既定の応答がXML）
- BigQuery: [Error messages](https://docs.cloud.google.com/bigquery/docs/error-messages)（409 duplicate、jobs.insertの5xx）
- BigQuery: [Optimize load jobs](https://docs.cloud.google.com/bigquery/docs/optimize-load-jobs)（テーブルごとのload jobの上限）
- uv: [Configuration files](https://docs.astral.sh/uv/concepts/configuration-files/)（`uv run --env-file`）
- Python: [uuid](https://docs.python.org/3/library/uuid.html)（3.14でUUIDv6・v7・v8を追加）、[What's new in Python 3.14](https://docs.python.org/3/whatsnew/3.14.html)（括弧なしの`except`、遅延評価の型注釈、フリースレッド版の正式サポート）
