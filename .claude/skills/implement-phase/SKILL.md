---
name: implement-phase
description: docs/plan.mdのフェーズ（0〜10）を実装するときの手順。「フェーズ3をやって」「次のフェーズを進めて」「M1まで作って」などで使う。計画の読み方、完了の条件の確かめ方、計画から外れたときの扱い、終わったときの報告の形を定める。
---

# フェーズの実装

`docs/plan.md`のフェーズを1つずつ実装する。AGENTS.mdの「守ること」は前提として読んでおく。

## 手順

1. **範囲を決める。** AGENTS.mdの「進み具合」で済んだフェーズを確かめ、計画の該当の節（フェーズ7〜10なら5章と「これからやること」）を読む。節が参照している構想の節、設計書付録のDDL（`docs/record-tracking-ddl.sql`）も読む。BigQueryの列の定義の正本は`terraform/schemas/*.json`で、DDLは参考である。
2. **作るものと完了の条件を書き出す。** 計画の表と「完了の条件」を、モジュールとテストの一覧にする。完了の条件は、できるだけ`pytest`の試験にする。
3. **計画に書いていないことを決める。** 決まった形（既存のコードの流儀、標準ライブラリの普通の使い方）があればそれに従い、決めた内容を報告に書く。外から見える振る舞い（コマンドの引数、ファイルの形式、テーブルの列）を変える場合や、計画・構想と食い違う場合は、作る前にユーザーに聞く。
4. **実装する。** 前のフェーズの部品（`source.open_coupa`、`paginate.fetch_range`など）を使い、同じことを書き直さない。テストは偽のCoupaと`FakeClock`で書く（`fake-coupa`のskill）。
5. **検査を通す。** `uv run pytest`、`uv run ruff check`、`uv run ruff format --check`、`uv run pyright`。コマンドを作ったフェーズでは、既定の設定（`SOURCE=fake`、`SINK=sqlite`）で手でも動かす。`data/`と`plans/`はgitの対象外なので、そこに書いてよい。
6. **文書を直す。** AGENTS.mdの「進み具合」、`README.md`のコマンドの表と構成を直す。計画から外れたところは`docs/plan.md`を直し、版と改訂履歴を上げる。
7. **報告する。** 下の形で書く。コミットはユーザーに頼まれたときだけ行う。

## 報告の形

- 完了の条件のそれぞれと、満たしたことの証拠（テストの名前、手で動かしたコマンドと出力）
- 作ったもの（モジュールと役割を1行ずつ）
- 計画から変えた点、計画に書いていなくて自分で決めた点
- ユーザーに確かめてほしいこと

## フェーズごとの注意

### フェーズ3（計画と書き込み）

- `examples/resources.json`の列は、DDLの`record_tracking_resources`に合わせる。ただしDDLにはCoupaのAPIのキーの名前（`updated-at`、`order-header-id`）を書く列が無い（`parent_id_column`はBronze側の`order_header_id`）。`fields`を組み立てるのに要るので、列を足すか、どこから読むかを決めてユーザーに確かめる
- `planner`の最大id・最小idの問い合わせは、偽のCoupaの障害の`page`の数に入る
- `SqliteSink`の`load_jobs`への1行と、RTSの行の追加は、同じトランザクションで行う。job IDがすでにあれば何も書かずに「すでにある」と返す
- 計画ファイルの状態（`pending`→`fetching`→`fetched`→`rts_loaded`→`done`）と、`run`をやり直したときの扱いは計画9.4節の表のとおりにする

### フェーズ4（取得の本体）

- Ctrl+Cは`signal.signal(signal.SIGINT, ...)`でフラグを立て、ページの区切りで止める。2回目は待たずに止める。Windowsのコンソールでも`SIGINT`は届く。`taskkill /F`は捕まえられないので、計画ファイルの`fetching`から再開できればよい
- 続けて決まった数の範囲が`failed`になったら`run`を止める。数は設定にし、既定値を報告に書く

### フェーズ5（結果の閲覧）

- 集計は`sql/sqlite_schema.sql`のビュー（`v_resource_summary`、`v_cycles`、`v_check`）に置き、`show`はビューを読むだけにする

### フェーズ6（障害の試験）

- 計画9.7節の表の1行を、1つの試験にする。どれも最後に`show check`と同じ検査がOKになることを確かめる
- Windowsでの確認（本物のCtrl+Cと`taskkill /F`）はユーザーに頼む。手順を書いて渡す
