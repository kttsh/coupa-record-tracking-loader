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
偽のCoupaは`examples/fake_scenario.json`のデータを返す。

## 使い方

```sh
uv run --env-file .env record-tracking plan --resources purchase_orders,invoices
uv run --env-file .env record-tracking run --plan plans/<計画ID>.json
uv run --env-file .env record-tracking status --plan plans/<計画ID>.json
uv run --env-file .env record-tracking show
```

| コマンド | 内容 | 状態 |
| --- | --- | --- |
| `plan` | 最大idを取得し、idの範囲に分けた計画ファイルを作る | 未実装（フェーズ3） |
| `run` | 計画ファイルの範囲を順に取得し、書き込む | 未実装（フェーズ4） |
| `upload` | 取得済みで書き込みが終わっていない範囲を書き込む | 未実装（フェーズ3） |
| `status` | 計画ファイルの進み具合と残りの時間を出す | 未実装（フェーズ4） |
| `show` | 書き込んだ結果を表で出す | 未実装（フェーズ5） |
| `verify` | RTSとBronzeのidの数を比べる | 未実装（フェーズ9） |

止めるときはCtrl+Cを押す。ページの区切りで止まり、次の`run`で続きから取得する。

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
  source.py       # 取得元の組み立て（SOURCE=fake / coupa）
  auth.py         # トークンの取得と更新
  http.py         # レート制限、応答の分類、再試行
  paginate.py     # keyset paginationとページの検査
  fake/
    scenario.py   # 偽のCoupaのシナリオ（データと障害の定義）
    data.py       # データの生成
    coupa.py      # 偽のCoupa（MockTransportのhandler）
examples/
  fake_scenario.json
docs/
  concept.md      # 構想
  plan.md         # 開発計画
AGENTS.md         # エージェント（Claude Code、Cursorなど）向けの指示。CLAUDE.mdはこれを読み込むだけ
.claude/skills/   # Claude Code向けの手順（implement-phase、fake-coupa）
```
