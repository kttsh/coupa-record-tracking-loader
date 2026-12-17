# Coupa Record Tracking Satelliteローダー 開発計画

- 版: v0.7（2026-12-17）
- 前提資料: 「Coupa Record Tracking Satelliteローダー 構想 v0.3」（`docs/concept.md`、以下、構想）、「CoupaのRecord Tracking Satelliteと照合の設計 v0.2」（以下、設計書）
- 想定読者: ローダーを実装し、動かす担当者と、作業を任せるコーディングエージェント（Devin CLIなど）

この計画は、開発の状態、これからやること（エージェントへの指示つき）、計画の本体（1〜8章）、開発ログ（9章）の順に並ぶ。
終わった作業の中身は9章にある。

## 開発の状態（2026-12-17）

M1（偽のCoupaとSQLiteで`plan`→`run`→`show`が通る）まで、macOSで作り終えた。
フェーズ7・9のコード（`BigQuerySink`、`RESOURCES_FROM=bigquery`、`scripts/probe.py`、`verify`）も書いたが、本物のCoupaとBigQueryにはまだ接続していない。
テストは246件あり、すべて通る（約1.5秒。ネットワークに出ない）。ruff、pyright（strict）もエラーは0件である。

2026-12-17に方針を2つ変え、コードを足した（テストは292件）。どちらも本物のGCPではまだ動かしていない。

- BigQueryのTerraformをこのリポジトリ（`terraform/`）に置く。置き場所は専用のデータセット`bronze_tracking`で、開発は`mhi-gcp-general-lake-jp-dev`、本番は`mhi-gcp-general-lake-jp-prd`である。データセットもTerraformで作る（`docs/bigquery-tables.md` v0.3）
- 取り込みはSQLiteに書き（別の環境ですでに動いている）、`export --target dev|prd`でBigQueryに書き出す。取り込みの処理（`run`、`SqliteSink`、SQLiteのスキーマ）は変えていない。`SINK=bigquery`で`run`から直に書く経路も残してある

この計画で「検証用のデータセット」と書いたものは、開発の`mhi-gcp-general-lake-jp-dev.bronze_tracking`を指す。

| フェーズ | 状態 | 残り |
| --- | --- | --- |
| 0〜5 | 済（2026-12-01〜02） | なし |
| 6 | macOSで済 | Windowsでの確認（T1） |
| 7 | コードは済。BigQueryはクライアントの偽物で試しただけ | 実環境での接続、計測、試験（T2〜T6） |
| 8 | 未着手 | 判断と構想v0.4（T7） |
| 9 | コードは済。BigQueryはクライアントの偽物で試しただけ | 実環境での実行（T8） |
| 10 | 未着手 | 初期ロード（T9） |

実環境に持っていく前に知っておく制約は次のとおりである。

- 4章の仮定は、どれもまだ本物のCoupaで確かめていない
- `show`はSQLiteだけを読む。BigQueryに書いた結果の整合の検査（`show check`と同じ内容）は、まだ無い（T6で作る）
- `verify`は、BronzeのテーブルがRTSと同じプロジェクトにあり（データセットは`BQ_BRONZE_DATASET`）、`id`と`source_instance_id`の列を持つと仮定している（T8で確かめる）
- プロキシは`HTTPS_PROXY`を`httpx`と`google-cloud-bigquery`がそれぞれ読むだけである。社内のプロキシがTLSを検査している場合の証明書の扱いは、まだ無い（T2、T5で確かめる）

## これからやること

### 進め方

- タスクはT0から順に進める。T2〜T6がフェーズ7、T7がフェーズ8、T8がフェーズ9、T9がフェーズ10に当たる
- 1つのタスクを、Devin CLIへの1回の依頼にする。依頼するときは、下の「共通の指示」に続けて、そのタスクのプロンプトを貼る
- 担当が「人」の手順は、Devinに代わりに行わせない。Devinは手順を示し、人が行ったあとの結果を確かめる
- タスクが終わったら、下の表の状態を「済」にし、9章の開発ログに結果を足す。共通の指示で、Devinにもこれをさせる

| タスク | 内容 | フェーズ | 担当 | 状態 |
| --- | --- | --- | --- | --- |
| T0 | 前提をそろえる | 7 | 人 | 未 |
| T1 | Windowsでの土台の確認 | 6 | Devin、人（Ctrl+C） | 未 |
| T2 | Coupaへの疎通 | 7 | Devin | 未 |
| T3 | 計測と仮定の照合 | 7 | Devin | 未 |
| T4 | CoupaからSQLiteへの試し取り | 7 | Devin、人（値の照合） | 未 |
| T5 | BigQueryへの書き込み | 7 | Devin | 未 |
| T6 | BigQueryでの整合の検査と障害の試験 | 7 | Devin、人（Ctrl+C） | 未 |
| T7 | 判断と構想v0.4 | 8 | 人（Devinが材料と下書きを作る） | 未 |
| T8 | 件数の確認 | 9 | Devin、人（読み取り量の承認） | 未 |
| T9 | 初期ロードの実施 | 10 | 人（Devinが見守りを手伝う） | 未 |

### 共通の指示

どのタスクのプロンプトの前にも、次を貼る。

```text
このリポジトリは、CoupaからBigQueryのRecord Tracking Satellite（RTS）へ初期ロードを行うCLI（record-tracking）である。
作業の前に、AGENTS.mdと、docs/plan.mdの「開発の状態」「これからやること」を読む。AGENTS.mdの「守ること」に従う。特に次を守る。

- .envと.env.*（.env.exampleを除く）、サービスアカウントのキーを開かない、表示しない。設定の項目は.env.exampleで確かめる。値が要るときは人に頼む。
- コマンドは uv run --env-file <人が指定したファイル> record-tracking ... の形で実行する。どのenvファイルを使うかはタスクに書いてある。
- Coupaには書き込まない。使うのは一覧のGETとトークンのPOSTだけ。exportedフラグも読み書きしない。
- 秒間の呼び出しはRATE_LIMIT_RPSの既定（5）を超えない。テナントの上限（毎秒25）はDataSpiderなどと共有している。
- BigQueryに書き込むのは検証用のデータセット（mhi-gcp-general-lake-jp-dev.bronze_tracking、export --target dev）だけ。本番（mhi-gcp-general-lake-jp-prd、export --target prd）への書き込みと本番でのterraform applyは、T9で人が指示するまで行わない。
- トークン、Authorization、client_secret、応答の実データ（取引先名、人名、金額、メールアドレスなど）を、コード、テストのデータ、docs、ログの抜粋、報告に書かない。書いてよいのは件数、id、キーの名前、型、時間、バイト数だけ。
- 依存を足す前に人に相談する。
- コードを直したら uv run pytest、uv run ruff check、uv run ruff format --check、uv run pyright を通す。テストはネットワークに出ないままにする（本物の応答に合わせるときも、偽のCoupaと tests/fake_bigquery.py を直す）。
- 漏れと二重を防ぐ仕組み（AGENTS.mdの「漏れと二重を防ぐ仕組みを崩さない」）とページの検査を、試験を通すために緩めない。
- 計画から外れる変更や、外から見える振る舞い（コマンドの引数、ファイルの形式、テーブルの列、設定の変数）を変える変更は、作る前に人に確かめる。
- 偽のCoupaを直すときは .claude/skills/fake-coupa/SKILL.md の手順に従う。
- 終わったら、docs/plan.mdの「これからやること」の表でそのタスクを「済」にし、9章の開発ログに日付と結果を足し、版と改訂履歴を上げる。直したことに合わせてAGENTS.mdの「進み具合」とREADME.mdも直す。
- コミットとpushは、人に頼まれたときだけ行う。コミットメッセージは「<type>: 日本語の件名」。
- 報告は日本語で、次の順に書く。完了の条件のそれぞれの結果と証拠（実行したコマンドと出力の要点）、直したもの、自分で決めたこと、人に確かめてほしいこと。
```

### T0: 前提をそろえる（人）

Devinに頼む前に、人が次をそろえる。6章の表も見る。

- [ ] OAuthクライアント（client credentials、14リソースの読み取りのスコープ）を受け取る
- [ ] サービスアカウントのキーを受け取り、リポジトリの外に置く。権限は、`BQ_JOB_PROJECT`での`bigquery.jobUser`、検証用のデータセットへの追記、`record_tracking_resources`とBronzeのテーブルの読み取り
- [ ] 開発のデータセットを作る。`terraform/README.md`に従い、`mhi-gcp-general-lake-jp-dev`に`bronze_tracking`とテーブルを作り、`record_tracking_resources`に初期値を入れる
- [ ] Windows PCに、git、uv、Python 3.14（`uv python install 3.14`）、Devin CLIを入れ、このリポジトリを置く
- [ ] envファイルを2つ作る。中身は`.env.example`を写して埋める。どちらもgitの対象外である
  - `.env.coupa-sqlite`（T2〜T4）: `SOURCE=coupa`、`SINK=sqlite`、`SQLITE_PATH=data/coupa.sqlite3`、`RESOURCES_FROM=file`、Coupaの資格情報、`SOURCE_INSTANCE_ID`、`HTTPS_PROXY`
  - `.env.coupa-bq-verify`（T5〜T8）: 上に加えて`SINK=bigquery`、`RESOURCES_FROM=bigquery`、`GOOGLE_APPLICATION_CREDENTIALS`、`BQ_PROJECT`（`mhi-gcp-general-lake-jp-dev`）、`BQ_DATASET`（`bronze_tracking`）、`BQ_JOB_PROJECT`、`BQ_LOCATION`、`BQ_BRONZE_DATASET`（`bronze`）。`export --target dev`を使うときは`BQ_DEV_CREDENTIALS`も
- [ ] 本番用の`.env.coupa-bq-prod`は、T9の直前まで作らない

### T1: Windowsでの土台の確認（フェーズ6の残り）

envファイルは使わない（既定の`SOURCE=fake`、`SINK=sqlite`）。

```text
T1: Windowsでの土台の確認を行う。envファイルは使わない（既定のSOURCE=fake、SINK=sqlite）。シェルはPowerShellとする。

1. uv sync のあと、4つの検査（pytest、ruff check、ruff format --check、pyright）を実行する。失敗したら原因を調べる。Windowsに固有の問題（パスの区切り、改行、文字コード、os.replaceのPermissionError、signal）なら直す。
2. README.mdの「Windowsでの確認」の2を行う（plan、run、show、show check --plan）。
3. 同じ節の4（taskkill /F）を行う。taskkillには、tasklistで確かめたPIDを /PID で指定する。
4. 同じ節の3（本物のCtrl+C）は人が行う。人に手順を示し、人が終えたら status と show check --plan の結果を確かめる。
5. コンソールの日本語が文字化けしないこと、logs/ のログがUTF-8のJSON Linesとして読めることを確かめる。

完了の条件:
- 4つの検査がWindowsで通る
- 2、3、4のそれぞれのあとに show check --plan が「すべてOK」になる
- 3で、再実行したときに「前の取得が途中で止まっていました」と出て、同じ範囲を最初から取得し直す
- 4で、Ctrl+Cの1回目で stopped で終わり、再実行で last_id + 1 から続く
```

### T2: Coupaへの疎通（フェーズ7）

envファイルは`.env.coupa-sqlite`を使う。

```text
T2: 本物のCoupaへの疎通を確かめる。envファイルは .env.coupa-sqlite（人が用意した。中身は開かない）。

1. 件数の少ないリソース1つで、1ページだけ計測する。結果はgitの対象外の data/ に書く。
   uv run --env-file .env.coupa-sqlite python scripts/probe.py --resources uoms --pages 1 --out data/probe-smoke.md
2. 失敗したら、表示されたエラーと logs/ の最新のprobeのログから原因を分け、人に伝える。
   - CERTIFICATE_VERIFY_FAILED、プロキシの407、接続の失敗: 社内のプロキシかTLSの検査が原因の見込み。証明書の扱いの案（SSL_CERT_FILE、OSの証明書ストアを使う方法など）を調べて人に示す。依存を足す案は、足す前に相談する。
   - トークンの取得の401、400: クライアントIDか秘密情報の誤り。値を人に確かめてもらう。
   - 一覧の403: スコープの不足。COUPA_SCOPESに足すべきスコープを、エラーの本文の要点とともに人に伝える。
   - 404: COUPA_HOSTか、examples/resources.json の api_path の誤り。
3. 通ったら、ログを確かめる。トークンを取ったあと5秒待っていること。Authorization、トークン、client_secret がログに出ていないこと（logs/ を access_token、Bearer、client_secret で検索し、0件であることを示す）。
4. コードを直した場合は、同じ失敗を偽のCoupaで再現するテストを足す。

完了の条件:
- 1が終了コード0で終わり、data/probe-smoke.md に件数と1ページの時間が出る
- logs/ に秘密情報が無い
```

### T3: 計測と仮定の照合（フェーズ7）

envファイルは`.env.coupa-sqlite`を使う。

```text
T3: 14リソースを計測し、docs/plan.md 4章の仮定を本物のCoupaで確かめる。envファイルは .env.coupa-sqlite。

1. 計測する。秒間5回で数分かかる。
   uv run --env-file .env.coupa-sqlite python scripts/probe.py --pages 20
   結果は docs/probe-results.md に書かれる。応答の実データが入っていないことを、ファイルを読んで確かめる。
2. 発注ヘッダに埋め込む明細のキーが order-lines でないと出たら、正しいキーを調べて --embedded-key で測り直す。
3. 4章の表に「結果」の列を埋める（確かめた、違った、確かめられなかった）。違ったものは、何が違ったかを1行で書く。
4. 違った仮定は、偽のCoupaと本体の両方を直す（.claude/skills/fake-coupa/SKILL.md）。直す場所は4章の表の右の列に従う。キーの名前の違いは config/api_keys.json で直し、コードに書かない。
5. 本物の応答の形（キーの名前、日時の形式、エラーの本文の形）をテストのデータに取り込む。値は作り物に置き換え、実データを入れない。
6. probe-results.md の数字から、リソースごとの「1ページの時間」と「fieldsの効き（バイト数の比）」を表にし、5.2節の判断の材料として probe-results.md の末尾にまとめる。判断そのものはしない（T7で人が決める）。

完了の条件:
- docs/probe-results.md があり、14リソースの結果が入っている
- 4章の表のすべての行に結果が入っている
- 違った仮定に合わせた修正があれば、4つの検査が通る
```

### T4: CoupaからSQLiteへの試し取り（フェーズ7）

envファイルは`.env.coupa-sqlite`を使う。

```text
T4: 本物のCoupaから、小さな範囲をSQLiteに取り込み、取得の処理が本物の応答で正しく動くことを確かめる。envファイルは .env.coupa-sqlite。

1. 小さいリソース1つを全件で取る。
   uv run --env-file .env.coupa-sqlite record-tracking plan --resources uoms
   uv run --env-file .env.coupa-sqlite record-tracking run --plan plans/<計画ID>.json
2. 大きいリソース1つを、狭い範囲で取る。
   まず plan --resources invoices で全件の計画を作り、計画ファイルの最後の範囲の id_to で最大idを知る（この計画は run しない）。
   次に、最大idの近くの5000ほどの幅で計画を作り直す。
   uv run --env-file .env.coupa-sqlite record-tracking plan --resources invoices --id-from <最大id-5000> --id-to <最大id>
   run も同じように行う。
3. それぞれ status、show、show cycles、show check --plan を実行し、結果を報告する。
4. 正しさを確かめる。
   - logs/ で、fields が効いているか（ignore_fieldsの警告が無いか）、1ページの時間、再試行の回数を見る
   - show id で数件のidを出し、src_updated_at がUTCに直っていること（Coupaの +09:00 から9時間引いた値）を確かめる
   - そのidのCoupaの画面での更新日時と状態を、人に照合してもらう（Devinは画面を見ない。人にidの一覧を渡す）
5. 2の run の途中で人にCtrl+Cを押してもらい、stopped で終わったあと再実行で続きから取れることを、本物のCoupaでも確かめる。

完了の条件:
- 1と2の show check --plan が「すべてOK」
- 4の照合で、日時と状態が人の見た値と一致する
- 5のあとも show check --plan が「すべてOK」
```

### T5: BigQueryへの書き込み（フェーズ7）

envファイルは`.env.coupa-bq-verify`を使う。書き込み先は検証用のデータセットである。

```text
T5: BigQueryの検証用のデータセットに、本物のCoupaから取った行を書き込む。envファイルは .env.coupa-bq-verify（SINK=bigquery、RESOURCES_FROM=bigquery、BQ_DATASETは検証用）。
書き込む前に、BQ_DATASET が検証用であることを人に確かめる。

1. RESOURCES_FROM=bigquery で record_tracking_resources を読めることを確かめる。plan --resources uoms を作り、計画ファイルの resources が examples/resources.json と同じ値になっているかを比べ、違いがあれば報告する。
2. run で書き込む。失敗したら原因を分ける。
   - 認証、権限（403）: サービスアカウントに足りない権限を人に伝える
   - CERTIFICATE_VERIFY_FAILED、プロキシ: T2と同じ扱い。google-cloud-bigquery はhttpxではなくrequestsを使うので、T2の対処がそのまま効くとは限らない
   - load job のエラー: スキーマの不一致なら、rows.py の行と terraform/schemas/*.json の列（列の定義の正本）を比べる
3. 書き込んだ結果を、bq コマンドかコンソールで確かめる。RTSの行数が data/<load_cycle_id>.ndjson の行数と一致し、ロードの記録が1行入っていること。
4. 二重書き込みの防止を本物で確かめる。
   - 同じ計画で upload を2回実行し、行が増えないこと
   - そのときのログで、409のあとに get_job で結果を見ていること。409がgoogle.api_core.exceptions.Conflict として届くこと（違えば bq_writer.py と tests/fake_bigquery.py を直す）
   - BQ_LOCATION と BQ_JOB_PROJECT を指定したときに get_job が見つかること
5. 2で大きいリソースの狭い範囲（T4の2と同じ範囲）も書き込み、1ページの時間と書き込みの時間をログから報告する。

完了の条件:
- 3で行数が一致する
- 4で、2回目の upload で行が増えず、ログに get_job の確認が出る
- logs/ に秘密情報が無い
```

### T6: BigQueryでの整合の検査と障害の試験（フェーズ7）

envファイルは`.env.coupa-bq-verify`を使う。

```text
T6: BigQueryに書いた結果を、show check と同じ内容で検査できるようにし、障害の試験を BigQuery で行う。envファイルは .env.coupa-bq-verify。

1. sql/bq_check.sql を書く。sql/sqlite_schema.sql の v_check と同じ5つの検査（docs/plan.md 9.6節の1〜5）を、BigQueryのSQLで行う。@source_instance_id で絞り、ロードの記録の時刻（または load_cycle_id の一覧）で範囲を絞れるようにする。読み取り量を減らすため、パーティションとクラスタの列（terraform/main.tf、docs/bigquery-tables.md 4章）で絞る。
2. 先にdry runで読み取り量を出し、人に示してから実行する。T5で書いた結果に対して「すべてOK」になることを確かめる。
3. この検査をコマンド（例: SINK=bigquery のときの show check）に組み込むかを人に聞く。組み込むなら、show.py の結果の形を共通にし、tests/fake_bigquery.py で試験を書く。組み込まないなら、README.md に実行の手順を書く。
4. 障害の試験を BigQuery で行う。どれも最後に1の検査が「すべてOK」になることを確かめる。
   - Ctrl+C: 人が run の途中で押す
   - taskkill /F: Devinが tasklist で確かめたPIDを指定して止める
   - 書き込みの失敗: 人が一時的に BQ_DATASET を存在しない名前に替えたenvファイルで run し、NDJSONが data/ に残ることを確かめる。元のenvファイルで upload し、書き込めることを確かめる

完了の条件:
- 1の検査が、T5の結果と4の試験のあとで「すべてOK」になる
- 4の3つの試験が、9.7節の表の期待する結果のとおりになる
```

### T7: 判断と構想v0.4（フェーズ8）

人が決める。Devinには材料と下書きを作らせる。

```text
T7: フェーズ8の判断の材料をそろえ、構想v0.4の下書きを作る。判断は人が行う。Devinは決めない。

1. docs/probe-results.md と、T4、T5のログから、5.2節の表の「決めること」のそれぞれについて材料を表にする。
   - 発注明細の取り方: 発注明細の一覧でfieldsが効くか、発注ヘッダに埋め込んだときの明細の欠け
   - fieldsが効かないリソース
   - keyset paginationが通らないリソース
   - 全体の実行時間: リソースごとに「件数 ÷ 50 × 1ページの時間」で見積もり、合計を逐次の場合で出す。並列にした場合（2、3並列）の見積もりも、テナントの上限（毎秒25）の範囲で並べる
2. 1の表を docs/decisions-phase8.md に書き、人に判断を求める。発注明細をヘッダに含める場合は設計書9章の手順2が変わるので、設計書の担当との合意が要ることを書き添える。
3. 人の判断が出たら、docs/concept.md をv0.4に改訂する。8章の指摘1〜10と、2の判断を反映する。冒頭の版と日付を上げ、改訂履歴に1行足す。
4. 判断によってコードを直す必要があれば、直す内容を一覧にして人に確かめてから直す。

完了の条件:
- docs/decisions-phase8.md に材料と、人の判断が書かれている
- docs/concept.md がv0.4になり、8章の指摘がすべて反映されている
```

### T8: 件数の確認（フェーズ9）

envファイルは`.env.coupa-bq-verify`を使う。

```text
T8: verify を実環境で動かす。envファイルは .env.coupa-bq-verify。

1. verify の仮定を確かめる。verify.py は Bronze のテーブルを BQ_PROJECT.BQ_BRONZE_DATASET.<bronze_table>（BQ_BRONZE_DATASET を省略すると BQ_DATASET）として読み、id と source_instance_id の列を使う。
   - Bronze のテーブルが実際にどのプロジェクトとデータセットにあるかを人に聞き、INFORMATION_SCHEMA か bq show --schema で列を確かめる（中身の行は読まない）
   - 置き場所が違う、列の名前が違う場合は、設定の変数を足すなどの直し方を人に示し、確かめてから直す
2. T5、T6で書いたリソースに絞って実行する。先にdry runの読み取り量が出るので、人に示し、承認を得てから実行する。
   uv run --env-file .env.coupa-bq-verify record-tracking verify --resources uoms
3. 結果のうち、only_in_rts と only_in_bronze が0でないものについて、理由の候補を書く（Bronze は、全件ロードで取得したidの範囲（表の「比べた範囲」）に入るものだけを数える。試し取りで範囲が狭くても、範囲の外のidは only_in_bronze に出ない）。

完了の条件:
- 2が実行でき、リソースごとの件数の表が出る
- 1で分かった違いがあれば、直したうえで4つの検査が通る
```

### T9: 初期ロードの実施（フェーズ10）

人が行う。5.4節の手順に従う。Devinには、始める前の確かめと、毎日の見守りを手伝わせる。

始める前に、人が次を済ませる。

- [ ] 5.4節の「始める前に、次をそろえる」をすべて満たす
- [ ] `.env.coupa-bq-prod`を作る（`BQ_DATASET`は本番）
- [ ] Devinに、本番のデータセットへの書き込みを許すことを明示する

始める前の確かめのプロンプトは次のとおりである。

```text
T9（始める前）: 本番の初期ロードを始める前の確かめをする。envファイルは .env.coupa-bq-prod。人は本番のデータセットへの書き込みを許可している。ただし run は人が実行する。Devinは実行しない。

1. 4つの検査が通ること、git status に未コミットの変更が無いこと（計画ファイルの code_version に -dirty が付かないように）を確かめる。
2. plan を全リソースで作り、範囲の数とリソースごとの最大id、最小idを報告する。
3. status の残りの時間の目安と、T7の見積もりを比べる。
4. data/ と logs/ のあるドライブの空きを確かめ、全リソースのNDJSONの大きさの見積もり（T5のNDJSONの1行の平均バイト数 × 件数）と比べる。
5. powercfg /a、powercfg /q でスリープの設定を確かめ、スリープと自動の再起動が止まっているかを報告する。

完了の条件: 1〜5の結果を報告し、人が run を始めてよいと判断できる。
```

毎日の見守りのプロンプトは次のとおりである。

```text
T9（毎日）: 初期ロードの進み具合を確かめる。envファイルは .env.coupa-bq-prod。run を止めたり、始めたりしない。BigQueryには読み取りのクエリしか投げない。

1. status --plan plans/<計画ID>.json の結果を報告する。前日からの進み、残りの時間の目安。
2. logs/ の最新の run のログから、警告以上の行を種類ごとに数える（再試行、429、5xx、書き込みの失敗、ページの検査の失敗）。
3. failed の範囲があれば、ログから理由を調べ、run を再実行すれば続くものか、人の対応が要るものかを分ける。
4. 書き込み待ち（fetched、rts_loaded）の範囲があれば報告する。upload を実行するかは人が決める。
5. sql/bq_check.sql の検査を、前日以降に書いたロードに絞って実行する（dry runの読み取り量が1 GiBを超えるときは、実行する前に人に聞く）。

完了の条件: 1〜5の結果を短く報告する。
```

すべての範囲が終わったら、5.4節の4と5（`upload`で残りが無いことの確認、`verify`、設計書の担当への連絡）を人が行う。

## 1. 方針

1. 先に作りきる。CoupaとBigQueryには接続せず、偽のCoupaとSQLiteを相手に、`plan`から結果の閲覧までを手元で最後まで動かせる状態を最初の到達点にする（以下、M1）。実環境への接続はM1のあとに行う。
2. 外との境目は2か所だけにする。Coupaへの呼び出しは`httpx`のtransportで、書き込み先は`Sink`という小さなインターフェースで差し替える。M1では偽のCoupaとSQLiteを使い、あとで本物のCoupaと`BigQuerySink`に替える。取得、検査、再開の処理は、どちらの組み合わせでも同じコードが動く。
3. SQLiteの書き込みにも、BigQueryと同じ「job IDで二重を防ぐ」振る舞いを持たせる。こうすると、再開と二重書き込みの防止をM1の段階で試せる。
4. 障害の試験は、偽のCoupaに障害を起こさせて`pytest`で自動にする。初期ロードは逐次で48〜80時間かかり、途中で止まることはほぼ確実に起きる。再開したときに漏れも二重もないことが、このローダーで一番大事な品質である。
5. 開発はmacOSで行い、実行はWindowsで行う。M1の終わりに、担当者のWindows PCで同じ試験を通す。
6. 実環境に接続していない間は、Coupa APIの振る舞いを仮定して作る。その仮定は4章にまとめ、実環境に接続したら最初に確かめる。
7. 実環境での作業（フェーズ7以降）は、コーディングエージェント（Devin CLI）に「これからやること」のタスク単位で任せる。本番のデータセットへの書き込みと、利用量の合意が要る判断は人が行う。

## 2. フェーズの一覧

| フェーズ   | 内容       | 主な成果物                                                                   | 目安         | 状態                    |
| ------ | -------- | ----------------------------------------------------------------------- | ---------- | --------------------- |
| 0      | 土台       | `pyproject.toml`、テストと検査の入口                                              | 0.5日       | 済                     |
| 1      | 偽のCoupa  | データの生成、障害の注入                                                            | 1〜1.5日     | 済                     |
| 2      | 取得の部品    | `settings`・`auth`・`http`・`paginate`                                     | 1.5〜2日     | 済                     |
| 3      | 計画と書き込み  | `planner`・`plan_file`・`Sink`・`SqliteSink`、`plan`と`upload`               | 2日         | 済                     |
| 4      | 取得の本体    | `run`、`status`、ログ                                                       | 2日         | 済                     |
| 5      | 結果の閲覧    | `show`、SQLiteのビュー                                                       | 1日         | 済                     |
| 6      | 障害の試験    | 自動の試験、Windowsでの確認                                                       | 1日         | macOSで済。Windowsは未（T1） |
| **M1** | **作りきり** | **手元で**`plan`**→**`run`**→**`show`**が通る**                               | **計9〜10日** | **Windowsでの確認を残して済**  |
| 7      | 実環境への接続  | `BigQuerySink`、`record_tracking_resources`の読み込み、`scripts/probe.py`と計測結果 | 3〜4日       | コードは済。実環境は未（T2〜T6）    |
| 8      | 判断と構想の改訂 | 構想v0.4、見積もりの更新                                                          | 0.5日       | 未（T7）                 |
| 9      | 件数の確認    | `verify`、`sql/verify_counts.sql`                                        | 1日         | コードは済。実環境は未（T8）       |
| 10     | 初期ロードの実施 | 全14リソースのロード、`verify`の結果                                                 | 実行に3〜5日    | 未（T9）                 |

目安は1人で進めた場合で、外部の待ち（6章）を含まない。フェーズ7以降に要るOAuthクライアントとサービスアカウントのキーは待ちが長くなりやすいので、M1を作っている間に依頼しておく。

## 3. 構成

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
  bq_export.py            # SQLiteからBigQuery（dev / prd）への書き出し（export）
  tf_guard.py             # Terraformのplanの検査と適用（scripts/terraform_guard.pyから呼ぶ）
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
  terraform_guard.py      # planを検査してからTerraformを適用する
terraform/                # BigQueryのデータセットbronze_trackingとテーブル。列の定義の正本はschemas/*.json
```

## 4. 実環境で確かめる仮定

偽のCoupaは、次の仮定で作った。フェーズ7（T3）で最初に確かめ、違っていたら偽のCoupaと本体の両方を直す。「結果」の列は、確かめたら埋める。

| 仮定 | 違っていたときに直す場所 | 結果 |
| --- | --- | --- |
| `id[gt]`と`id[lt_or_eq]`を同時に指定でき、`order_by=id&dir=asc`で昇順に返る | `paginate.py`。取り方を変える必要がある | 未確認 |
| `dir=desc&limit=1`で最大のidが取れる | `planner.py` | 未確認 |
| `fields`はJSONの配列で指定し、キーはハイフン（`updated-at`）で書く | `config/api_keys.json`のキーの名前 | 未確認 |
| `id[lt]`が使える（最小idの確かめ） | `planner.py` | 未確認 |
| `id[in]`にカンマ区切りでidを並べられる（計測だけで使う） | `probe.py` | 未確認 |
| 発注ヘッダに埋め込む発注明細のキーは`order-lines` | `scripts/probe.py`の`--embedded-key` | 未確認 |
| `updated-at`はタイムゾーン付きのISO 8601で返る | `RtsRow`への変換 | 未確認 |
| 1ページの上限は50件 | `paginate.py`の終わりの判定 | 未確認 |
| トークンの応答は`access_token`と`expires_in`を持つ | `auth.py` | 未確認 |

キーの書き方は、公式の例（`invoice_number`）がアンダースコアで、構想11章の例（`updated-at`）がハイフンである。どちらでも動くように、キーの名前はコードに書かず、`config/api_keys.json`から読む。

## 5. フェーズ7〜10: M1のあと

### 5.1 フェーズ7: 実環境への接続

| 作業 | 内容 | 状態 |
| --- | --- | --- |
| `BigQuerySink` | load jobで書く。`NEWLINE_DELIMITED_JSON`、`WRITE_APPEND`、`CREATE_NEVER`、`max_bad_records = 0`。jobが終わったら`output_rows`がNDJSONの行数と一致することを確かめる。409のあとは`get_job`で結果を見る（8章の指摘1） | コードは済（T5で確かめる） |
| `resources.py` | `RESOURCES_FROM=bigquery`で`record_tracking_resources`から読む | コードは済（T5で確かめる） |
| `scripts/probe.py` | 14リソースについて、4章の仮定、スコープ、`fields`の効き（バイト数）、1ページあたりの時間（中央値と95パーセンタイル）、発注ヘッダに含めた発注明細の欠けを測り、`docs/probe-results.md`にまとめる | コードは済（T2、T3で動かす） |
| 接続の確認 | 担当者のWindows PCから、プロキシとサービスアカウントのキーでBigQueryに書けること。`CERTIFICATE_VERIFY_FAILED`が出ないこと | 未（T2、T5） |
| 検証用のデータセットでの試験 | フェーズ6の試験のうち、Ctrl+C、`taskkill /F`、書き込みの失敗を、`SINK=bigquery`で手で行う。`show check`と同じ内容をSQLで確かめる | 未（T6） |

SQLiteは、M1のあとも`SINK=sqlite`で使える状態に残す。本番の前の小さな試し取りや、BigQueryに入れる前の中身の確認に使う。

### 5.2 フェーズ8: 判断と構想の改訂

| 決めること | 判断の材料 |
| --- | --- |
| 発注明細の取り方（構想12章の未決1） | 発注明細の一覧で`fields`が効くか。発注ヘッダに含めたときに明細が欠けないか。ヘッダに含める場合は設計書9章の手順2が変わるので、設計書の担当と合意する |
| `fields`が効かないリソースの扱い | 全項目のまま取得し、時間の見積もりに反映する |
| keyset paginationが通らないリソースの扱い | 対象から外すか、別の取り方を考える |
| 全体の実行時間 | 1ページあたりの時間 × コール数で見積もりを更新し、並列にするか（構想12章の未決3）を決める材料にする |

決めた内容と8章の指摘を反映し、構想をv0.4に改訂する。

### 5.3 フェーズ9: 件数の確認

- `sql/verify_counts.sql`を書く。リソースごとに、RTSのidの数とBronzeのidの数を比べる
- `verify`は、先にdry runで読み取り量を表示し、確認してから実行する。`--yes`で確認を省き、`--resources`で対象を絞る
- 結果は、リソースごとにRTSのidの数、Bronzeのidの数、両方にあるidの数、片方にだけあるidの数を出す。Bronzeにだけあるidは、一覧に出ないレコードか削除の候補である（設計書14章の未決6）
- Bronzeは、全件ロードで取得したidの範囲に入るものだけを数える。一部の範囲だけをロードしたときに、まだ取得していない範囲のidがBronzeにだけあるidに出ないようにするためである。取得した範囲は`show check --plan`の覆いと同じにする（`succeeded`は`id_from`〜`id_to`、`failed`と`stopped`は`id_from`〜`last_id`）。表には、比べた範囲（最小と最大、飛び飛びなら区間の数）も出す
- Bronzeのテーブルは、RTSと同じプロジェクトの`BQ_BRONZE_DATASET`（省略するとRTSと同じデータセット）にあり、`id`と`source_instance_id`の列を持つと仮定している。T8で確かめる

### 5.4 フェーズ10: 初期ロードの実施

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

## 6. 前提として必要なもの

| もの | 用途 | 誰に頼むか | 要るフェーズ |
| --- | --- | --- | --- |
| 設計書付録のDDL | SQLiteのテーブルと`examples/resources.json`の形 | 手元の設計書 | 3 |
| OAuthクライアント（client credentials、14リソースの読み取りのスコープ） | Coupaの呼び出し | Coupaの管理者 | 7 |
| サービスアカウントのキーと権限（`BQ_JOB_PROJECT`での`bigquery.jobUser`、書き込み先のテーブルへの追記、`record_tracking_resources`とBronzeのテーブルの読み取り） | BigQuery | GCPの管理者 | 7、9 |
| 検証用のデータセット（`mhi-gcp-general-lake-jp-dev.bronze_tracking`） | フェーズ7の試験 | このリポジトリの`terraform/`で作る | 7 |
| 本番のデータセットとテーブル、`record_tracking_resources`の中身 | 本番のロード | このリポジトリの`terraform/`で作り、中身は`docs/record-tracking-ddl.sql`の8節を人が流す（`terraform/README.md`） | 10 |
| リソースとBronzeのテーブルの対応 | `verify` | Bronzeの担当 | 9 |
| 利用量の合意（設計書14章の未決7） | 本番のロード | Coupaの管理者、DataSpiderの担当 | 10 |
| Devin CLIを使える環境 | フェーズ7以降の作業 | 担当者 | 7 |

M1に要るのは設計書付録のDDLだけである。フェーズ7以降に要るものは、M1を作っている間に依頼しておく。

## 7. リスク

| リスク | 起きたときの影響 | 対応 |
| --- | --- | --- |
| 4章の仮定が外れる | M1で作った取得の処理を直す | 外との境目を`paginate.py`とリソースの設定に寄せておき、直す場所を限る。フェーズ7の最初に確かめる |
| 偽のCoupaが本物と違う振る舞いをする | M1の試験が通っても、本番で失敗する | フェーズ7の計測で得た応答の例を、偽のCoupaのテストのデータに取り込む |
| 一部のリソースで`order_by=id`や`id`の範囲指定が効かない | そのリソースはkeyset paginationで取れない | フェーズ8で扱いを決める。実行時はページの検査で止まる |
| `fields`が効かないリソースが多い | 1ページの時間が延び、全体が80時間を超える | フェーズ8で見積もりを直し、並列にするかを未決7の合意に含める |
| 社内のプロキシがTLSを検査している | CoupaにもBigQueryにも接続できない | フェーズ7で確かめる。起きたら証明書の扱いを構想に足す |
| 数日にわたる実行の途中で、PCの再起動やスリープが起きる | 取得中の範囲1つ分を失う | 電源の設定で防ぐ。起きても再実行で続きから取れることを、フェーズ6で確かめておく |
| 一覧に出ないレコードがある（設計書14章の未決6） | RTSの件数がBronzeより少なくなる | フェーズ10の`verify`で差を出し、設計書の担当と扱いを決める |
| エージェントが本番のデータセットに書き込む、秘密情報を読む | 本番のRTSに試しの行が入る。秘密情報が漏れる | envファイルを検証用と本番で分け、本番用はT9の直前まで作らない。共通の指示で、envファイルとキーを開かないこと、本番に書かないことを毎回渡す |

## 8. 構想への指摘

構想v0.4で、次を決める。

1. 409を「書き込み済み」とみなす扱い（構想6.2）。409は「そのjob IDのjobがすでにある」という意味で、そのjobが成功したとは限らない。前のjobが失敗していた場合に書き込み済みとすると、その範囲のRTSの行が抜ける。`get_job`で結果を見てから判断し、失敗していれば`_r1`のように番号を付けたjob IDで投入し直す
2. 計画ファイルの状態（構想6.1）。「未着手、取得中、完了」の3つでは、NDJSONを書いたがBigQueryに書き込めていない範囲と、RTSだけ書けた範囲を表せない。`fetched`と`rts_loaded`を足し、範囲ごとに試行の一覧を持つ（9.4）
3. 行が0件の範囲の扱い。RTSには書かず、ロードの記録だけを書く
4. `fields`のキーの書き方。ハイフンとアンダースコアのどちらで効くかを、フェーズ7で確かめる
5. 範囲の始まり。1からではなく、最小のidから始める
6. `status`コマンドの中身。構想にはコマンドの名前しかない。9.5の内容にする
7. 続けて失敗したときの打ち切り。構想5.5では範囲ごとに失敗を書いて次へ進むので、ネットワークが切れたままだと全範囲が`failed`になる
8. 失敗の理由を書く場所。構想5.5の「理由を書く」に当たる列が、`record_tracking_load_cycles`のDDLにあるかを確かめる。無ければログにだけ書く
9. SQLiteと`show`の追加。構想7.2では、途中経過をSQLiteに持つ案を採らなかった。今回のSQLiteは途中経過ではなく書き込み先の1つで、どこから続けるかは引き続き計画ファイルで決める。構想の7.1、7.2、8章、9章に、`Sink`、`SqliteSink`、`show`、`SOURCE`、`SINK`を足す
10. データセットとテーブルを作る担当と置き場所（構想2章）。構想ではprocurement-managementが設計書付録のDDLで作るとしているが、このリポジトリの`terraform/`で作り、置き場所を専用のデータセット`bronze_tracking`にした（v0.5）。SQLiteに取り込んでから`export`でBigQueryに書き出す経路も足した。構想の2章、7章、8章に反映する。設計書10章の分担表も、設計書の担当と合わせて直す

## 9. 開発ログ

終わった作業の記録である。9.1〜9.7は、フェーズ0〜6を作ったときの計画で、今も仕様として有効である。コードのdocstringとテストは、この節の番号を参照している。

### 9.0 作業の記録

| 日付 | 作業 | 結果 |
| --- | --- | --- |
| 2026-12-01 | 構想v0.3、計画v0.1、v0.2 | 実環境への接続を後に回し、偽のCoupaとSQLiteで作りきる順番にした |
| 2026-12-01 | フェーズ0〜2 | 土台、偽のCoupa、取得の部品（`settings`、`auth`、`http`、`paginate`） |
| 2026-12-02 | フェーズ3〜6（M1） | 計画、書き込み、取得の本体、結果の閲覧、障害の試験。テスト246件。macOSで手で`plan`→`run`→`status`→`show`→`show check`を通した（偽のCoupaの14リソース、16範囲、27,472行）。本物のSIGINTと`kill -9`のあとに再開し、`show check`がすべてOKになることを確かめた |
| 2026-12-02 | フェーズ7・9のコード | `BigQuerySink`、`RESOURCES_FROM=bigquery`、`scripts/probe.py`、`verify`。BigQueryはクライアントの偽物（`tests/fake_bigquery.py`）で試した |
| 2026-12-02 | 計画v0.4 | 実環境での作業をDevin CLIに任せるため、開発の状態とタスク（T0〜T9）を冒頭に置いた |
| 2026-12-17 | Terraformと`export`（計画v0.5） | `terraform/`（`bronze_tracking`、開発と本番）、`scripts/terraform_guard.py`、`export --target dev\|prd`、`verify`の`BQ_BRONZE_DATASET`。テスト292件。本物のGCPではまだ動かしていない |

### 9.1 フェーズ0: 土台

- `pyproject.toml`を作る。`requires-python = ">=3.14"`、依存は`httpx`と`google-cloud-bigquery`の2つ、`[project.scripts]`に`record-tracking = "coupa_record_tracking_loader.cli:main"`を書く。SQLiteは標準ライブラリの`sqlite3`を使うので、依存は増えない
- 開発用の依存（`[dependency-groups] dev`）に`pytest`、`ruff`、`pyright`を入れる
- `.python-version`（3.14）、`.gitignore`（`.env`、キー、`logs/`、`data/`、`plans/`、`.venv/`）、`.gitattributes`（`* text=auto eol=lf`）、`.env.example`、`README.md`の骨組みを置く
- `cli.py`に`argparse`の骨組みを作る。サブコマンドは`plan`、`run`、`upload`、`status`、`show`、`verify`の6つにする（`show`は構想に無い。8章の指摘9）

完了の条件: `uv run pytest`、`uv run ruff check`、`uv run ruff format --check`、`uv run pyright`が通り、`uv run record-tracking --help`が表示される。

### 9.2 フェーズ1: 偽のCoupa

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

### 9.3 フェーズ2: 取得の部品

| モジュール | 作るもの |
| --- | --- |
| `settings.py` | 環境変数を読み、`frozen`のdataclassにする。足りない変数はまとめて表示して止める。秘密情報の項目は`field(repr=False)`にする。`SOURCE=fake`のときはCoupaの資格情報を求めない |
| `auth.py` | client credentialsでトークンを取得する。取得後に5秒待つ。20時間で取り直す。401が返ったら1回だけ取り直す |
| `http.py` | `httpx.Client`を1つ使い回す。`Accept: application/json`、タイムアウトの明示、プロセス全体で1つのレート制限器、`match`文での応答の分類、指数バックオフとゆらぎ、Retry-After。`ConnectError`、`ReadTimeout`、`RemoteProtocolError`も再試行する |
| `paginate.py` | keyset paginationでページを順に返す。ページの検査（構想5.3）と、件数が50未満で終わる判定を持つ |

時刻と待ちは、`clock`と`sleep`を引数で受け取る形にする。テストでは偽の時計を渡し、5秒の待ち、バックオフ、20時間でのトークンの更新を、実際には待たずに試す。

完了の条件: 偽のCoupaに対して、フェーズ1の障害のそれぞれで期待どおりに再試行、取り直し、失敗をする。

### 9.4 フェーズ3: 計画と書き込み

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

### 9.5 フェーズ4: 取得の本体

- `run`: 計画ファイルの範囲を順に処理する。ページごとに行を`RtsRow`にしてメモリに集め、範囲を取得し終えたらNDJSONを書き、RTS、ロードの記録の順に書き込む
- 構想5.5の失敗と停止を実装する。Ctrl+Cは`signal`でフラグを立て、ページの区切りで止める。2回目のCtrl+Cでは、待たずに止める
- 行が1件も無い範囲は、RTSへの書き込みをせず、ロードの記録だけを書く
- 続けて決まった数の範囲が`failed`になったら、`run`を止める。トークンの失効やネットワークの断で、残りの範囲をすべて失敗させないためである。数は`MAX_CONSECUTIVE_FAILURES`（既定は3）で決める。書き込みの失敗も数に入れる。書き込み先の資格情報が切れたまま数十時間取得を続けないためである
- 書き込みに失敗したときは、NDJSONを残して次の範囲に進む（構想5.4）
- `logging_setup.py`: `logs/<開始日時>_<コマンド>.log`にJSON Linesで書く。`httpx`と`google`のロガーは`WARNING`以上にし、トークンや秘密情報がログに出ないようにする。コンソールには範囲ごとの進捗と、警告以上（再試行、書き込みの失敗など）だけを出す
- `status`: 計画ファイルを読み、リソースごとの範囲の数を状態別に数え、平均のページ時間から残りの時間を出す

完了の条件: `SOURCE=fake`、`SINK=sqlite`で、14リソースの`plan`、`run`、`status`が最後まで通る。

### 9.6 フェーズ5: 結果の閲覧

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

### 9.7 フェーズ6: 障害の試験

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

加えて、担当者のWindows PCで、本物のCtrl+Cと`taskkill /F`を1回ずつ試す（T1）。

完了の条件（M1）: 上の試験がmacOSとWindowsで通り、Windowsで`plan`→`run`→`show`を手で通せる。

### 9.8 フェーズ7・9のコード

実環境に接続せずに書いた。BigQueryはクライアントの偽物（`tests/fake_bigquery.py`）で試した。

| モジュール | 作ったもの |
| --- | --- |
| `bq_writer.py` | `BigQuerySink`（load job、`output_rows`の確かめ、409を`Conflict`として受けて「すでにある」を返す）、`record_tracking_resources`の読み込み |
| `probe.py`、`scripts/probe.py` | 4章の仮定、`fields`の効き、1ページの時間、発注ヘッダに埋め込んだ明細の欠けを測り、Markdownに書く。`SOURCE=fake`でも動く |
| `verify.py`、`sql/verify_counts.sql` | Bronzeのテーブルを`record_tracking_resources`の`bronze_table`から埋め、dry runの読み取り量を出してから実行する |

### 9.9 作るときに決めたこと

フェーズ3〜6と、フェーズ7・9のコードを作るときに、計画に書いていなかったことを次のように決めた（2026-12-02）。どれも9.1〜9.8の本文に反映してある。

- APIのキーの名前は、ローダー専用の`config/api_keys.json`に置く。`record_tracking_resources`の列は増やさない（ユーザーが決めた）
- 計画を作るとき、最大id・最小idに加え、その外側が空であることを確かめる（1リソースにつき4回の呼び出し）
- ロードの記録の1行もNDJSON（`.cycle.ndjson`）に書き、`upload`はそれを書き込む
- NDJSONは書き込んだあとも残す
- `show check --plan`の覆いの判定では、`failed`と`stopped`のロードも`id_from`〜`last_id`を覆うとみなす。止めてから続けた範囲をNGにしないためである
- 続けての失敗の数に、書き込みの失敗も入れる。既定は3（`MAX_CONSECUTIVE_FAILURES`）
- 最後の試行が`last_id >= id_to`なら、その範囲は終わったとみなす
- 計画ファイルと`.env`の`SOURCE_INSTANCE_ID`が違えば、`run`と`upload`を止める
- `plan --id-from/--id-to`は`--resources`と一緒にだけ使える。`verify`に`--yes`と`--resources`を足した
- コンソールには進捗と警告以上だけを出し、詳しいことはログのファイルに書く
- 偽のCoupaに`id[in]`と、発注ヘッダへの発注明細の埋め込みを足した
- 取得元の例外を`SourceError`に包み、本体から`fake/`への参照を`source.py`に限った

## 改訂履歴

- v0.7（2026-12-17）: `verify`で、Bronzeを全件ロードで取得したidの範囲に絞って比べるようにした（5.3節、T8）
- v0.6（2026-12-17）: 文書どうしの食い違いを直した。開発の状態の日付とテストの件数、T5・T6の列の定義とパーティションの参照先（`terraform/`）、T8と5.3節の`BQ_BRONZE_DATASET`、3.2節の構成（`bq_export.py`、`tf_guard.py`、`terraform/`）、6章のテーブルを作る担当を直した。8章に指摘10（データセットとテーブルを作る担当と置き場所）、9.0節にv0.5の作業を足した
- v0.5（2026-12-17）: BigQueryのTerraformをこのリポジトリ（`terraform/`）に置き、置き場所を専用のデータセット`bronze_tracking`（開発`mhi-gcp-general-lake-jp-dev`、本番`mhi-gcp-general-lake-jp-prd`）に変えた。SQLiteからBigQueryへの書き出し（`export --target dev|prd`）と、`verify`の`BQ_BRONZE_DATASET`を足した。開発の状態とT0を直した
- v0.4（2026-12-02）: 実環境での作業をDevin CLIに任せるため、冒頭に開発の状態と、これからやること（T0〜T9のタスクとプロンプト）を置いた。終わったフェーズ0〜6の計画を9章の開発ログに移し、章の番号を詰めた（仮定は5章から4章、構想への指摘は9章から8章、フェーズ0〜6は4章から9章）。2章と5.1節に状態の列、4章に結果の列を足した。章の番号の誤り（11章、12章の指摘）を直した
- v0.3（2026-12-02）: フェーズ3〜6（M1）と、フェーズ7・9のコードを作った結果を反映した。APIのキーの名前を`config/api_keys.json`に置いた。最大id・最小idの確かめの問い合わせ、ロードの記録のNDJSON、`show check`の検査の番号と覆いの定義、連続の失敗に書き込みの失敗を含めること、`MAX_CONSECUTIVE_FAILURES`、`verify`の引数、5章の仮定（`id[lt]`、`id[in]`、`order-lines`）を足した
- v0.2（2026-12-01）: 実環境への接続を後に回し、偽のCoupaとSQLiteで手元で作りきる順番に入れ替えた。M1（作りきり）を置いた。`Sink`、`SqliteSink`、結果の閲覧（`show`）、偽のCoupaのフェーズを足した。障害の試験を`pytest`で自動にした。疎通と計測はフェーズ7に移した
- v0.1（2026-12-01）: 初版
