# Coupa Record Tracking Satellite設計

Dec 1, 2026 ·

## 1. 結論

レコードごとにidとupdated\_atを記録し、Coupaから定期に取得し直した値と比べて、差分のあるレコードを再取得する方式を採る。#335の主因に対して、仕組みとして対策になるためである。今の取得はupdated\_atの範囲で差分を取るtimestamp-based CDCで、一度取得漏れが起きると、そのレコードが再び更新されない限り二度と取得されない。記録した値と比べる方式なら、取得漏れは次の比較で必ず差分として出る。

ただし、記録した値は正本ではない。正本はCoupaで、Record Tracking Satellite（RTS）に記録するのは、最後に取得した時点のCoupaの値である。次の4つの条件を満たさないと、RTS自体に欠落が生じる。

| 条件 | 満たさないと起きること |
| --- | --- |
| 一覧はidの昇順のkeyset pagination（`order_by=id`と`id[gt]=前ページの最大id`）で取得する | offsetで取得すると、RTSへのロードでも#335と同じページ境界の取得漏れが起きる |
| ロードごとに、最後のページまで取得し終えたかを記録する | 途中で止まったロードから削除を推定し、誤った削除判定が大量に出る |
| 削除は「最後まで取得し終えた全件ロードに出ない」と「ID指定のGETで404」の両方で確定する | 権限や既定の絞り込みで一覧に出ないだけのレコードを、削除と誤って判定する |
| updated\_atと一緒にstatusも取得する | updated\_atが進まない更新（#335のC1）を見逃す。同じ呼び出しで取得できるので、追加の負荷はない |

この設計で作るのは、テーブル4つ、ビュー2つ、判定関数1つである（3章）。RTSと照合は検知だけを受け持つ。修正は、ID指定のGETによる再取得と、Silverの除外規則で行う。DataSpiderのページングのkeyset pagination化（#335対応方針の優先1）の代わりにはならず、その補完策として置く。

## 2. 方式の全体像

DataSpiderの取得経路はそのまま残し、その横に「ロードして比べ、差分があれば再取得する」経路を足す。

&#91;embedded content: RTSと照合の全体像 · 今の取得経路と、検知・再取得の経路\]

ロードではCoupaからid・updated\_at・statusだけを取得し、RTSに追記する。照合ではRTSの値とBronzeの最新の版を比べ、差分のあるidをID指定のGETで再取得する。再取得した版はDataSpiderと同じ形式でGCSに書くので、既存のローダーでBronzeに取り込まれる。

## 3. テーブル一覧

テーブル4つ、ビュー2つ、関数1つで構成する。置き場所は`mhi-gcp-general-lake-jp-prd.bronze`（既存の制御テーブル`ingested_files_log`と同じデータセット）に決めた。Silverのサービスアカウントがこのデータセットを既に読めるためである。

| 名前 | 種類 | 1行の単位 | 書き方 | 役割 |
| --- | --- | --- | --- | --- |
| `record_tracking_satellite` | テーブル | 1回のロードで確認した1件のid | 追記のみ | Record Tracking Satellite。Coupaから取得したid・updated\_at・statusを記録する |
| `record_tracking_load_cycles` | テーブル | ロード1回（updated\_atの範囲1つ、またはidの範囲1つ） | 追記のみ | 最後のページまで取得し終えたかの記録。削除を推定する根拠 |
| `record_tracking_resources` | テーブル | リソース | 手で管理 | 対象リソースとロードの設定 |
| `record_reconciliation` | テーブル | レコード（resource×id） | MERGEで更新 | 照合の結果。Coupa側の版、Bronze側の版、照合状態を1行に並べる |
| `record_reconciliation_landed_versions` | ビュー | Bronzeの行 | — | Bronze parsedテーブルから型付き列だけを縦に並べる |
| `record_reconciliation_refetch_targets` | ビュー | `record_reconciliation`の行 | — | 再取得と削除確認の対象 |
| `record_reconciliation_classify` | 関数 | — | — | 照合状態の判定（8章） |

名前はData Vault 2.0の用語に合わせた。Coupaで確認した結果を追記するテーブルは、Record Tracking Satellite（RTS）にあたる（15章）。Coupa側とBronze側を比べるテーブルにはData Vaultの対応物がないので、reconciliation（照合）の名前を付けた。

updated\_atを上書きし続けるのは`record_reconciliation`である。RTSは追記のみで、行を上書きしない。

## 4. record\_tracking\_resources（対象リソースとロードの設定）

リソースごとのロードの方法を1行で持つ設定表である。リソースを足すときは、この表に1行足し、付録のビュー`record_reconciliation_landed_versions`に1ブロック足すだけで済む。初期値は11章に記す。

| 列 | 型 | 必須 | 意味 |
| --- | --- | --- | --- |
| `resource` | STRING | ○ | リソース名。Bronze parsedテーブル名と同じ（例は`purchase_orders`） |
| `bronze_table` | STRING | ○ | Bronze側の版を読むBronze parsedテーブル |
| `api_path` | STRING |  | 一覧APIのパス（例は`/api/purchase_orders`）。NULLは独立にロードしない子リソース |
| `parent_resource` | STRING |  | 親リソース。トップレベルはNULL |
| `parent_id_column` | STRING |  | Bronze上の親IDの列（例は`order_header_id`、`invoice_id`） |
| `status_field` | STRING |  | 一覧でupdated-atと一緒に取得する状態の項目（例は`status`）。無いリソースはNULL |
| `lookback_lags_hours` | ARRAY\<INT64> |  | lookbackで取得し直すupdated\_atの範囲の遅れ（時間）。例は\[2, 26\]。空ならlookbackしない |
| `full_load_cycle_days` | INT64 |  | 全件ロードで一周する日数。NULLなら全件ロードしない |
| `full_load_chunk_ids` | INT64 |  | 全件ロードの1単位のidの幅 |
| `refetch_grace_minutes` | INT64 |  | 差分が出てから再取得するまで待つ時間（grace period）。DataSpiderの通常の取得に先に機会を与える |
| `refetch_max_per_run` | INT64 |  | 1回の再取得の上限件数。超えたら上流の障害とみなして警告し、再取得しない |
| `active` | BOOL | ○ | ロードと照合の対象か |
| `note` | STRING |  | メモ |

## 5. record\_tracking\_load\_cycles（ロードの記録）

ロード1回ごとに、終わったときに1行だけ追記する。Data Vault 2.0のload cycleにあたる。途中でプロセスが止まったロードは行が残らないので、最後まで取得し終えたロードと取り違えることがない。削除の推定（9章の手順2）は、`completed = TRUE`の全件ロードだけを根拠にする。

| 列 | 型 | 必須 | 意味 |
| --- | --- | --- | --- |
| `load_cycle_id` | STRING | ○ | ロードの識別子（UUID） |
| `source_instance_id` | STRING | ○ | Coupaテナントの識別子（例は`mssa-prd`）。Bronzeと同じ値 |
| `resource` | STRING | ○ | 対象リソース |
| `load_type` | STRING | ○ | `lookback`（updated\_atの範囲を取得し直す）、`full_load`（全件ロード）、`get_by_id`（ID指定のGET。再取得と削除確認） |
| `window_start` | TIMESTAMP |  | lookbackでのupdated\_atの下限（含む） |
| `window_end` | TIMESTAMP |  | lookbackでのupdated\_atの上限（含まない） |
| `id_from` | INT64 |  | 全件ロードでのidの下限（含む） |
| `id_to` | INT64 |  | 全件ロードでのidの上限（含む） |
| `request_template` | STRING |  | 実際に送ったクエリの雛形（`fields`・`order_by`を含む） |
| `started_at` | TIMESTAMP | ○ | 開始時刻。パーティション列 |
| `finished_at` | TIMESTAMP | ○ | 終了時刻 |
| `status` | STRING | ○ | `succeeded`、`failed`、`stopped`（呼び出し回数の上限などで意図して止めた） |
| `completed` | BOOL | ○ | 件数がlimit未満のページまで取得し終えたか |
| `pages`、`records`、`api_calls`、`http_errors` | INT64 |  | 取得量とエラーの数 |
| `last_id` | INT64 |  | 最後に取得したid。失敗したときの再開点 |
| `error_message` | STRING |  | 失敗の内容 |
| `code_version` | STRING |  | ロードのプログラムの版（gitのSHA） |

パーティションは`DATE(started_at)`、クラスタは`resource, load_type`とする。

## 6. record\_tracking\_satellite（Record Tracking Satellite）

1回のロードで確認したidを、1件1行で追記する。Data Vault 2.0のRecord Tracking Satellite（RTS）にあたり、本のRTSの列（ハッシュキー、ロード日時、レコードソース、出現の有無）に、updated\_atとstatusを足した形である。`record_reconciliation`はこのテーブルから作り直せるので、`record_reconciliation`の更新を誤っても、Coupaで確認した値は失われない。#335で手作業で調べた「その版をCoupaでいつ確認したか」にも、このテーブルで答えられる。

| 列 | 型 | 必須 | 意味 |
| --- | --- | --- | --- |
| `source_instance_id` | STRING | ○ | Coupaテナントの識別子 |
| `resource` | STRING | ○ | リソース。`source_instance_id`と合わせて、Data Vaultのレコードソースにあたる |
| `id` | INT64 | ○ | Coupaのid。Data Vaultのハッシュキーの代わりにこのidを使う |
| `src_updated_at` | TIMESTAMP |  | Coupaのupdated-at。404のときNULL |
| `src_status` | STRING |  | `status_field`の値 |
| `src_parent_id` | INT64 |  | 親のid（発注明細ならorder-header-id） |
| `http_status` | INT64 | ○ | 一覧で取得できた行は200。ID指定のGETで存在しなかったときは404。Data Vaultの出現の有無にあたる |
| `load_datetime` | TIMESTAMP | ○ | そのページを取得した時刻。パーティション列 |
| `load_cycle_id` | STRING | ○ | `record_tracking_load_cycles`のロード |
| `load_type` | STRING | ○ | 絞り込み用に複写したロードの種類 |
| `page_no` | INT64 |  | 何ページ目で確認したか |

パーティションは`DATE(load_datetime)`、クラスタは`resource, id`とする。パーティションの有効期限は設けず、無期限に保持する（14章の未決3で決定）。1年で約60GB増える見込みである（主な4リソースの全件ロードとlookbackからの粗い見積もり）。

## 7. record\_reconciliation（照合の結果）

1レコード1行で、Coupaで最後に確認した版（`src_*`）と、Bronzeに取り込まれた最新の版（`lnd_*`）を並べる。「idとupdated\_atの正本」と呼んでいたものは、このテーブルの`src_*`列にあたる。`src_*`は必ず`src_load_datetime`と組で読む。

| 区分 | 列 | 型 | 意味 |
| --- | --- | --- | --- |
| キー | `source_instance_id` | STRING | 主キーの一部 |
| キー | `resource` | STRING | 主キーの一部 |
| キー | `id` | INT64 | 主キーの一部 |
| 親 | `parent_resource` | STRING | 親リソース |
| 親 | `parent_id` | INT64 | 親のid。RTSかBronzeの親IDの列から入れる |
| Coupa | `src_updated_at` | TIMESTAMP | RTSにある最新のupdated-at |
| Coupa | `src_status` | STRING | RTSにある最新のstatus |
| Coupa | `src_load_datetime` | TIMESTAMP | `src_*`をRTSにロードした時刻 |
| Coupa | `src_load_cycle_id` | STRING | そのロード |
| Coupa | `src_last_full_load_at` | TIMESTAMP | 最後まで取得し終えた全件ロードで、最後に存在を確かめた時刻 |
| Coupa | `src_absent_since` | TIMESTAMP | 最後まで取得し終えた全件ロードに出てこなかった最初の時刻。再び出たらNULLに戻す |
| Coupa | `src_deleted_at` | TIMESTAMP | ID指定のGETで404を確かめた時刻 |
| Bronze | `lnd_updated_at` | TIMESTAMP | Bronzeにある最大のupdated\_at（全取得経路） |
| Bronze | `lnd_status` | STRING | その版のstatus |
| Bronze | `lnd_source_origin` | STRING | その版を運んだ取得経路（例は`purchase_orders.order_lines`） |
| Bronze | `lnd_ingested_at` | TIMESTAMP | その版を取り込んだ時刻 |
| Bronze | `lnd_source_uri` | STRING | その版の出所のGCSファイル |
| Bronze | `lnd_payload_fp` | INT64 | その版を含むpayloadのフィンガープリント。`source_uri`・`source_generation`・`source_record_index`のFARM\_FINGERPRINTで、子の所属の判定に使う |
| Bronze | `lnd_by_origin` | ARRAY\<STRUCT> | 取得経路ごとの最新の版（source\_origin、updated\_at、ingested\_at）。発注明細のapi経路と埋め込み経路の差を見る |
| Bronze | `lnd_in_parent_latest` | BOOL | 独立にロードしない子だけが持つ。親の最新payloadに含まれているか |
| 判定 | `reconciliation_status` | STRING | 8章の判定結果 |
| 判定 | `status_since` | TIMESTAMP | 今の`reconciliation_status`になった時刻。差分が何時間続いているかを測る |
| 再取得 | `refetch_requested_at` | TIMESTAMP | 最後に再取得を依頼した時刻 |
| 再取得 | `refetch_attempts` | INT64 | 再取得した回数 |
| 再取得 | `last_refetch_load_cycle_id` | STRING | 最後の再取得のロード |
| 管理 | `row_updated_at` | TIMESTAMP | この行を最後に更新した時刻 |

主キーは`(source_instance_id, resource, id)`（NOT ENFORCED）、クラスタは`resource, id`とする。現在の状態だけを持つテーブルなので、パーティションは切らない。履歴はRTSとBronzeにある。

## 8. 照合状態（reconciliation\_status）の判定規則

上から順に評価し、最初に当てはまった状態を採る。判定は関数`record_reconciliation_classify`の1か所だけに書き、`record_reconciliation`の更新も分析もその関数を呼ぶ。時刻は秒で切り捨てて比べる（Coupaのupdated-atは秒単位）。

| 順 | reconciliation\_status | 条件 | 次の動き | #335での例 |
| --- | --- | --- | --- | --- |
| 1 | `deleted` | `src_deleted_at`が入っている | Silverで除外する | T4のうちCoupaで404の114明細 |
| 2 | `absent_suspect` | `src_absent_since`が入っている | ID指定のGET。200ならその版を取り込み、404なら`deleted` | — |
| 3 | `removed_from_parent` | `lnd_in_parent_latest = FALSE` | Silverで除外する | 改版で消えた明細の残留（TBD-S31の論点） |
| 4 | `in_parent_latest` | 独立にロードしない子で、親の最新payloadにある | なし。鮮度は親の状態に従う | — |
| 5 | `unobserved` | `src_updated_at`がNULL | 次の全件ロードを待つ | 初回の全件ロードより前の行 |
| 6 | `not_landed` | `lnd_updated_at`がNULL | 再取得 | — |
| 7 | `behind` | `lnd_updated_at < src_updated_at` | 再取得 | T3の1,051 PO、T1のうち両経路とも未着の7明細 |
| 8 | `src_stale` | `lnd_updated_at > src_updated_at` | なし。RTSの値が古いだけで、次のロードで解消する | — |
| 9 | `status_drift` | updated\_atは同じでstatusが違う | 再取得し、C1の疑いとして数える | 今回は0件 |
| 10 | `in_sync` | 上のどれにも当てはまらない | なし | 対照の109明細 |

再取得するのは、`status_since`から`refetch_grace_minutes`が過ぎた行だけである。それまでにDataSpiderが取得すれば、再取得せずに`in_sync`に戻る。

H-P（Bronzeに正しい版があるのにSilverが採用しない。T1の494明細など）は、照合では`in_sync`になる。Bronzeまでは正しく取り込まれているからである。H-Pは、Silverの採用版のupdated\_atが`lnd_updated_at`より古い行を数えるDQで別に検知する（13章）。

## 9. 照合の更新手順

毎時、lookbackのロードが終わったあとに次の順で実行する。どの手順も前回からの増分だけを読む。

1. RTSを反映する。前回以降のRTSの行から(resource, id)ごとに`load_datetime`が最新の1件を選び、`src_*`を更新する。`http_status = 404`なら`src_deleted_at`を入れる。`record_reconciliation`に無いidは行を足す。
2. 全件ロードから不在を判定する。`completed = TRUE`の`full_load`のidの範囲で、`record_reconciliation`にあるのにそのロードに出てこなかったidに`src_absent_since`を入れる。出てきたidは`src_last_full_load_at`を更新し、`src_absent_since`をNULLに戻す。
3. Bronzeを反映する。前回処理した`ingest_date`以降のパーティションだけを`record_reconciliation_landed_versions`から読む。(resource, id)ごとに最新の版（updated\_atの降順、同じならingested\_atの降順）を選び、`record_reconciliation`より新しければ`lnd_*`と`lnd_by_origin`を更新する。
4. 子の所属を判定する。手順3で`lnd_payload_fp`が変わった親について、その子の`lnd_in_parent_latest`を計算し直す。子が親の最新payloadと同じフィンガープリントの行をBronzeに持てばTRUEである。
5. 判定する。`record_reconciliation_classify`で`reconciliation_status`を出し、変わった行だけ`status_since`を現在時刻にする。
6. 再取得の対象を渡す。`record_reconciliation_refetch_targets`の行を、ID指定のGETのジョブ（10章）が読む。

BronzeはJSON列を読まず、型付き列（id、updated\_at、status、source\_origin、ingested\_at、source\_uriなど）だけを読む。発注明細1テーブルの読み取りで約225GBを使った過去の例を繰り返さないためである。

## 10. ロードの仕様

ロードは3種類ある。lookbackは軽く、直近の取得漏れを検知する。全件ロードは重いが、古い取得漏れと削除を検知する。ID指定のGETは、検知した差分を再取得する。

| ロード | 頻度 | 範囲 | クエリ | 検知するもの |
| --- | --- | --- | --- | --- |
| `lookback` | 毎時 | updated\_atが\[H−3h, H−2h)と\[H−27h, H−26h)の範囲 | `updated-at[gt_or_eq]=開始&updated-at[lt]=終了&order_by=id&dir=asc&id[gt]=前ページの最大id&limit=50&fields=["id","updated-at","status"]` | ページ境界の取得漏れ（E2）、欠けたページ（E5'）、抽出の停止（E5） |
| `full_load`（全件ロード） | 毎日、周期の1/Nのidの範囲 | idが\[id\_from, id\_to\] | `id[gt]=前ページの最大id&id[lt_or_eq]=id_to&order_by=id&dir=asc&limit=50&fields=[…]` | lookbackより古い取得漏れ（今残っているT3など）、削除、updated\_atが進まない更新 |
| `get_by_id`（ID指定のGET） | 毎時、対象の行だけ | 1件のid | `GET /api/{resource}/{id}` | 再取得そのものと、削除の確定 |

- ページングは必ずkeyset paginationで行い、offsetは使わない。idは変わらないので、取得中にほかのレコードが更新されても、後ろのレコードが前のページに移らない。
- lookbackのあとで更新されて範囲から外れたレコードは、後の範囲のlookbackで検知する。範囲を隙間なく並べれば、すべての更新を対象にできる。
- 全件ロードの最上位の範囲は、`id_to`をロード開始時の最大idにする。ロード中に作られた新しいidを、不在と誤って判定しないためである。
- 最後のページの件数がlimit未満なら`completed = TRUE`とする。HTTPエラーは再試行し、それでも失敗したら`status = failed`で行を書き、`last_id`から再開する。
- 再取得した版は、DataSpiderと同じ形式（1ファイル＝1ページのNDJSON）でGCSに書き、既存のローダーでBronzeに取り込む。`source_origin`は別の値にする（14章の未決4）。
- 1回の再取得の対象が`refetch_max_per_run`を超えたら、再取得せずに警告する。上流が止まっているときは、ID指定のGETを数万回送るより、範囲の再実行のほうが速い。
- 並列にせず逐次に呼ぶ。Coupaの上限は1テナントあたり毎秒25リクエスト・バースト20で、DataSpiderなどと共有している。

### 実装の分担

初期ロードとリフレッシュはcoupa-reconで、初期ロード後の定常処理はDataSpiderで行う（2026-12-01決定）。初期ロードが終わった後の定常処理は、DataSpiderが受け持つためである。

| 担当 | 内容 |
| --- | --- |
| procurement-management | データセットとテーブルの作成（付録のDDL） |
| coupa-recon | 初期ロードとリフレッシュ。初期ロードは主な4リソースで約29万コール、逐次で約48時間かかる（12章） |
| DataSpider | 初期ロード後の定常処理（lookback、全件ロード、ID指定のGET） |

DataSpiderが定常処理を受け持つので、DataSpider側にもkeyset paginationとID指定のGETの実装が要る。

## 11. 全リソースの初期設定

Bronzeにある20リソースをすべて対象にする。独立の一覧APIを持つのは14リソースで、残りの6つは親のpayloadに埋め込まれて取り込まれる子である。子はCoupaからロードせず、親の最新payloadに含まれるかで判定する。

| resource | 親（Bronzeの親IDの列） | api\_path | status\_field | lookbackの遅れ | 全件ロードの周期 |
| --- | --- | --- | --- | --- | --- |
| purchase\_orders | — | /api/purchase\_orders | status | 2h、26h | 14日 |
| purchase\_order\_lines | purchase\_orders（order\_header\_id） | /api/purchase\_order\_lines | status | 2h、26h | 14日 |
| invoices | — | /api/invoices | status | 2h、26h | 14日 |
| requisitions | — | /api/requisitions | status | 2h、26h | 14日 |
| receiving\_transactions | — | /api/receiving\_transactions | status | 2h、26h | 14日 |
| approvals | — | /api/approvals | status | 2h、26h | 14日 |
| asn\_headers | — | /api/asn/headers | status | 2h、26h | 14日 |
| suppliers | — | /api/suppliers | status | なし | 1日 |
| users | — | /api/users | — | なし | 1日 |
| items | — | /api/items | — | なし | 1日 |
| accounts | — | /api/accounts | — | なし | 1日 |
| account\_types | — | /api/account\_types | — | なし | 1日 |
| addresses | — | /api/addresses | — | なし | 1日 |
| uoms | — | /api/uoms | — | なし | 1日 |
| purchase\_order\_line\_allocations | purchase\_order\_lines（purchase\_order\_line\_id） | — | — | — | — |
| invoice\_lines | invoices（invoice\_id） | — | — | — | — |
| invoice\_line\_allocations | invoice\_lines（invoice\_line\_id） | — | — | — | — |
| requisition\_lines | requisitions（requisition\_id） | — | — | — | — |
| requisition\_line\_allocations | requisition\_lines（requisition\_line\_id） | — | — | — | — |
| asn\_lines | asn\_headers（asn\_header\_id） | — | — | — | — |

全リソース共通の初期値は、`refetch_grace_minutes`が180、`refetch_max_per_run`が2,000、`full_load_chunk_ids`が50,000（約1,000コール）とする。マスタ系は本番の件数を測ってから周期を決め直す。asn\_linesには`/api/asn/lines`があるが、今は取り込んでいないので子として扱う。

## 12. 量とコストの見積もり

重いのは全件ロードで、主な4リソースで1周約29万コール、逐次で約48時間かかる。14日で一周すれば、1日あたり約3.4時間である。周期は保留とし、fieldsで絞った一覧の取得時間を実測してから決める（14章の未決5）。Coupaの一覧は、1回の呼び出しで最大50件までしか返さない。

| resource | 本番の件数 | 1周のコール数 | 件数の根拠 |
| --- | --: | --: | --- |
| purchase\_order\_lines | 約550万（推定） | 約11万 | 11-25 13時台の範囲で、1ヘッダあたり約1.9明細（957ヘッダ、1,840明細） |
| invoices | 3,699,307 | 約7.4万 | 2026-10-19のstatus別件数の合計 |
| purchase\_orders | 2,917,968 | 約5.8万 | 同上 |
| requisitions | 2,092,975 | 約4.2万 | 同上 |
| 合計 | 約1,420万 | 約28.6万 | — |

- 実行時間は、#335で測った一覧の0.6〜1.0秒/ページ（全項目を取得したとき）を使った。`fields`で絞れば短くなる見込みだが、まだ測っていない。
- receiving\_transactions、approvals、マスタ系の本番の件数は測っておらず、この表に含めていない。
- lookbackは、発注ヘッダと明細で1範囲あたり約50コールである（11-25 13時台で明細1,554件・ヘッダ957件）。2つの遅れの分で毎時約100コール、0.6秒なら毎時約1分である。一括クローズの範囲（3,745ヘッダ）では、ヘッダだけで約75コールになる。
- BigQueryは、`record_reconciliation`のMERGEが参照列を毎回読むのが主な費用である。`record_reconciliation`は数千万行の見込みで、1回数GB程度とみている。BronzeはJSON列を読まず、増分のパーティションの型付き列だけを読む。どちらも初回にdry runで確かめる。

## 13. 前提と依存

RTSと照合だけではgoldは直らない。次の4つが揃って、検知した差分がgoldまで反映される。

| 依存 | 内容 | 無いとどうなるか |
| --- | --- | --- |
| 案A（#335） | Silverの`latest_record.js`をupdated\_at優先にし、同じ値のときだけ取得経路で決める。再取得の経路も、同じ値のときの順位に入れる | 再取得した版も、埋め込み経路と同じくapi経路の古い版より下位になり、採用されない |
| Silverの除外規則 | `reconciliation_status`が`deleted`か`removed_from_parent`の行を除くか、削除フラグを立てる | Coupaで消えた明細がSilverに残り続ける（T4の114明細） |
| H-PのDQ | Silverの採用版のupdated\_atが`lnd_updated_at`より古い行を数える | 照合はBronzeまでしか見ないので、Silverの選択の誤りは検知できない |
| DataSpiderのkeyset pagination化 | #335対応方針の優先1・1' | RTSと照合は取得漏れを後から補うだけで、発生は減らない。反映は最大でlookbackの遅れと猶予期間の分だけ遅れる |

将来は、RTSを主の取得経路にすることもできる。一覧でidとupdated-atだけを取得し、差分のあるidだけ本体を取得する方式で、Salesforceの複製API（getUpdatedでIDの一覧を取得し、retrieveで本体を取得する）と同じ形である。ただし取得はDataSpiderの担当なので、v0.2では補完策に留める。

## 14. 未決事項

実装の前に決めることと、疎通で確かめることは次の7つである。

- [ ] 1\. 置き場所。`bronze`データセットに決定（2026-12-01）。残るのは、個人の読み取り権が無い件（#335のQ8）
- [ ] 2\. ロードと再取得を動かす場所と担当。データセットとテーブルの作成はprocurement-management、初期ロードとリフレッシュはcoupa-recon、初期ロード後の定常処理はDataSpiderで行うことに決定（2026-12-01、10章）。残るのは、DataSpiderの出力をRTSに取り込む方法、照合の更新（9章）を実行する場所、リフレッシュを実行する条件
- [ ] 4\. 再取得した版の`source_origin`の値（例は`purchase_orders_refetch`）と、Silverの同じ値のときの順位での位置
- [ ] 5\. Coupa APIの疎通。`id[gt]`と`id[lt_or_eq]`の同時指定、`updated-at[lt]`、`dir`、`fields`が14リソースすべてで使えるか。`fields`で絞ったときの1ページの時間。この実測で全件ロードの周期（仮に14日）を決める
- [ ] 6\. 一覧に出ないレコードがあるか（権限や既定の絞り込み）。初回の全件ロードの件数を、Bronzeのidの数と突き合わせて確かめる
- [ ] 7\. Coupa APIの利用量を、Coupa管理者とDataSpider担当に伝えて合意する（逐次で1日最大約4時間）

## 15. 用語と参考にした実践

Coupaで確認した結果を追記するテーブルは、Data Vault 2.0のRecord Tracking Satellite（RTS）にあたる。Linstedt・Olschimkeの本の5.3.5節のRTSは、全件のロードごとにキーの出現を挿入で記録するもので、全件のロードだけでは削除を確実に特定できないとしている。この設計では、ID指定のGETの404で削除を確定させる。

同じ本の5.3.3節のStatus Tracking Satelliteは、ソースシステムが出すCDCや監査証跡の操作コードを取り込むものである。操作コードを出さないCoupaには当てはまらない。照合の方式全体には決まった名前がなく、ETLでは全件の差分比較、分散システムではanti-entropy、Kubernetesではlevel-triggeredなreconciliationと呼ぶ。

| 呼び名 | 分野 | この設計での対応 | 出典 |
| --- | --- | --- | --- |
| Record Tracking Satellite | Data Vault 2.0 | `record_tracking_satellite`。全件のロードごとにキーの出現を記録する | [Linstedt・Olschimkeの本（O'Reilly）](https://www.oreilly.com/library/view/building-a-scalable/9780128026489/B9780128025109000052/B9780128025109000052.xhtml)、[datavault4dbt](https://www.datavault4dbt.com/documentation/macro-instructions/satellites/record-tracking-satellites/) |
| Status Tracking Satellite | Data Vault 2.0 | 対応しない。ソースが出す操作コードを取り込むもの | [本の5.3.3節の抜粋（ScienceDirect）](https://www.sciencedirect.com/topics/computer-science/data-vault-satellite) |
| Full diff compare（全件の差分比較） | KimballのETLサブシステム、CDCの手法の1つ | 全件ロードの結果と比べること | [Rittman Meadの解説](https://pt.slideshare.net/MichaelRainey3/a-walk-through-the-kimball-etl-subsystems-with-oracle-data-integration) |
| Timestamp-based CDC（query-based CDC） | ETL | 今のDataSpiderの方式。削除を検知できない | [IBM](https://www.ibm.com/topics/change-data-capture)、[Confluent](https://developer.confluent.io/courses/data-pipelines/cdc-data-from-rdbms-into-kafka) |
| Lookback window | ELTツール | `lookback`のロード | [Airbyte](https://docs.airbyte.com/connector-development/connector-builder-ui/incremental-sync) |
| Reconciliation、level-triggered | Kubernetesのコントローラ | 「今の状態を比べて差分をなくす」考え方。watchと定期のresyncの組は、DataSpiderの差分取得とRTSのロードの組と同じ構図 | [kubebuilder](https://book-v1.book.kubebuilder.io/basics/what_is_a_controller)、[Programming Kubernetes](https://oreilly.com/library/view/programming-kubernetes/9781492047094/ch01.html) |
| Anti-entropy repair | 分散DB（Cassandra、Dynamo） | 複製同士を定期に比べて新しい版に揃える。Merkle treeで比較を軽くする | [DataStax](https://docs.datastax.com/en/hyper-converged-database/2.0/architecture/database-architecture/anti-entropy-repair.html)、[Database Internals 第12章](https://www.oreilly.com/library/view/database-internals/9781492040330/ch12.html) |
| Change Tracking | SQL Server | 主キーと版番号の組を持つ表。同期が古すぎると全件を取り直す（再初期化） | [Microsoft Learn](https://learn.microsoft.com/sql/relational-databases/track-changes/work-with-change-tracking-sql-server) |
| Watermark（control table） | ETL | 表ごとに最後の時刻を1つ持つ。DataSpiderの状態ファイルがこれで、RTSはレコード単位の記録 | [IBM](https://public.dhe.ibm.com/software/solutions/curam/6.0.5.0/en/html/BusinessAnalysts/BusinessIntelligenceGuide/c_BI_UseBIDataCapture.html) |
| Keyset pagination（seek method） | DB | idの昇順のkeyset paginationで一覧を取得すること | [Use The Index, Luke](https://use-the-index-luke.com/no-offset) |
| getUpdated / getDeleted | Salesforceの複製API | ソースがIDの一覧を返し、取り込む側が反映する形 | [Salesforce](https://developer.salesforce.com/docs/atlas.en-us.api.meta/api/data_replication_steps.htm) |
| hard\_deletes | dbtのsnapshot | 削除の扱いをignore、invalidate、new\_recordから選ぶ | [dbt](https://docs.getdbt.com/reference/resource-configs/hard-deletes) |

Coupa APIの制約の出典は、[1回最大50件](https://compass.coupa.com/en-us/products/product-documentation/integration-technical-documentation/the-coupa-core-api/get-started-with-the-api/arguments)、[毎秒25リクエスト・バースト20](https://compass.coupa.com/en-us/products/product-documentation/integration-technical-documentation/the-coupa-core-api/get-started-with-the-api/exception-handling-and-error-codes)、[fieldsパラメータ](https://compass.coupa.com/en-us/products/core-platform/integration-playbooks-and-resources/integration-knowledge-articles/api-using-the-new-api-query-parameter-fields-alternative-to-return-object)である。

## 付録. DDL

BigQueryのDDLで、テーブル4つ、関数1つ、ビュー2つと、設定表の初期値を含む。手元のパーサーで構文を確かめたが、関数（CREATE FUNCTION … OPTIONS）だけはパーサーが対応しておらず未確認なので、実行前にdry runで確かめる。

```sql
-- 1. 対象リソースとロードの設定
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_resources` (
  resource                 STRING NOT NULL,
  bronze_table             STRING NOT NULL,
  api_path                 STRING,          -- NULLは独立にロードしない子リソース
  parent_resource          STRING,
  parent_id_column         STRING,
  status_field             STRING,
  lookback_lags_hours      ARRAY<INT64>,    -- 例は[2, 26]
  full_load_cycle_days     INT64,
  full_load_chunk_ids      INT64,
  refetch_grace_minutes    INT64,
  refetch_max_per_run      INT64,
  active                   BOOL NOT NULL,
  note                     STRING
);

-- 2. ロードの記録（Data Vault 2.0のload cycle。ロードが終わったときに1行だけ追記する）
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_load_cycles` (
  load_cycle_id       STRING    NOT NULL,
  source_instance_id  STRING    NOT NULL,
  resource            STRING    NOT NULL,
  load_type           STRING    NOT NULL,  -- lookback / full_load / get_by_id
  window_start        TIMESTAMP,           -- 含む
  window_end          TIMESTAMP,           -- 含まない
  id_from             INT64,               -- 含む
  id_to               INT64,               -- 含む。最上位の範囲はロード開始時の最大id
  request_template    STRING,
  started_at          TIMESTAMP NOT NULL,
  finished_at         TIMESTAMP NOT NULL,
  status              STRING    NOT NULL,  -- succeeded / failed / stopped
  completed           BOOL      NOT NULL,  -- 件数がlimit未満のページまで取得し終えたか
  pages               INT64,
  records             INT64,
  api_calls           INT64,
  http_errors         INT64,
  last_id             INT64,
  error_message       STRING,
  code_version        STRING
)
PARTITION BY DATE(started_at)
CLUSTER BY resource, load_type;

-- 3. Record Tracking Satellite（追記のみ）
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_satellite` (
  source_instance_id  STRING    NOT NULL,
  resource            STRING    NOT NULL,  -- source_instance_idと合わせてレコードソースにあたる
  id                  INT64     NOT NULL,  -- ハッシュキーの代わり
  src_updated_at      TIMESTAMP,           -- 404のときNULL
  src_status          STRING,
  src_parent_id       INT64,
  http_status         INT64     NOT NULL,  -- 一覧は200、ID指定のGETで存在しなければ404（出現の有無）
  load_datetime       TIMESTAMP NOT NULL,
  load_cycle_id       STRING    NOT NULL,
  load_type           STRING    NOT NULL,
  page_no             INT64
)
PARTITION BY DATE(load_datetime)
CLUSTER BY resource, id
OPTIONS (description = 'Record Tracking Satellite');  -- 保持期限は設けない（未決3で決定）

-- 4. 照合の結果（1行=1レコード。現在の状態だけを持つ）
CREATE TABLE IF NOT EXISTS `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation` (
  source_instance_id          STRING    NOT NULL,
  resource                    STRING    NOT NULL,
  id                          INT64     NOT NULL,
  parent_resource             STRING,
  parent_id                   INT64,
  -- Coupa側（RTSにある最新の値。必ずsrc_load_datetimeと組で読む）
  src_updated_at              TIMESTAMP,
  src_status                  STRING,
  src_load_datetime           TIMESTAMP,
  src_load_cycle_id           STRING,
  src_last_full_load_at       TIMESTAMP,
  src_absent_since            TIMESTAMP,
  src_deleted_at              TIMESTAMP,
  -- Bronze側（Bronzeに取り込まれた最新の版）
  lnd_updated_at              TIMESTAMP,
  lnd_status                  STRING,
  lnd_source_origin           STRING,
  lnd_ingested_at             TIMESTAMP,
  lnd_source_uri              STRING,
  lnd_payload_fp              INT64,
  lnd_by_origin               ARRAY<STRUCT<source_origin STRING, updated_at TIMESTAMP, ingested_at TIMESTAMP>>,
  lnd_in_parent_latest        BOOL,
  -- 判定と再取得
  reconciliation_status       STRING    NOT NULL,
  status_since                TIMESTAMP NOT NULL,
  refetch_requested_at        TIMESTAMP,
  refetch_attempts            INT64,
  last_refetch_load_cycle_id  STRING,
  row_updated_at              TIMESTAMP NOT NULL,
  PRIMARY KEY (source_instance_id, resource, id) NOT ENFORCED
)
CLUSTER BY resource, id;

-- 5. 照合状態の判定（8章の表と同じ順）
CREATE OR REPLACE FUNCTION `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_classify`(
  is_listed BOOL, src_updated_at TIMESTAMP, src_status STRING,
  src_absent_since TIMESTAMP, src_deleted_at TIMESTAMP,
  lnd_updated_at TIMESTAMP, lnd_status STRING, lnd_in_parent_latest BOOL
)
RETURNS STRING
AS (
  CASE
    WHEN src_deleted_at IS NOT NULL THEN 'deleted'
    WHEN src_absent_since IS NOT NULL THEN 'absent_suspect'
    WHEN lnd_in_parent_latest IS FALSE THEN 'removed_from_parent'
    WHEN NOT is_listed THEN IF(lnd_in_parent_latest IS NULL, 'unobserved', 'in_parent_latest')
    WHEN src_updated_at IS NULL THEN 'unobserved'
    WHEN lnd_updated_at IS NULL THEN 'not_landed'
    WHEN TIMESTAMP_TRUNC(lnd_updated_at, SECOND) < TIMESTAMP_TRUNC(src_updated_at, SECOND) THEN 'behind'
    WHEN TIMESTAMP_TRUNC(lnd_updated_at, SECOND) > TIMESTAMP_TRUNC(src_updated_at, SECOND) THEN 'src_stale'
    WHEN src_status IS DISTINCT FROM lnd_status THEN 'status_drift'
    ELSE 'in_sync'
  END
);

-- 6. Bronzeの版の一覧（型付き列だけを読む。全20リソースを同じ形でUNION ALLする）
CREATE OR REPLACE VIEW `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_landed_versions` AS
SELECT 'purchase_orders' AS resource, source_instance_id, id, CAST(NULL AS INT64) AS parent_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING))) AS payload_fp
FROM `mhi-gcp-general-lake-jp-prd.bronze.purchase_orders`
UNION ALL
SELECT 'purchase_order_lines', source_instance_id, id, order_header_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.purchase_order_lines`
UNION ALL
SELECT 'invoice_lines', source_instance_id, id, invoice_id,
       updated_at, status, source_origin, ingested_at, ingest_date, source_uri,
       FARM_FINGERPRINT(CONCAT(source_uri, '|', source_generation, '|', CAST(source_record_index AS STRING)))
FROM `mhi-gcp-general-lake-jp-prd.bronze.invoice_lines`
-- 残りの17リソースも同じ形（status列の無いテーブルはCAST(NULL AS STRING)）
;

-- 7. 再取得と削除確認の対象（absent_suspectも同じID指定のGETで扱う）
CREATE OR REPLACE VIEW `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation_refetch_targets` AS
SELECT r.source_instance_id, r.resource, c.api_path, r.id, r.reconciliation_status, r.status_since,
       r.src_updated_at, r.lnd_updated_at, COALESCE(r.refetch_attempts, 0) AS refetch_attempts
FROM `mhi-gcp-general-lake-jp-prd.bronze.record_reconciliation` AS r
JOIN `mhi-gcp-general-lake-jp-prd.bronze.record_tracking_resources` AS c USING (resource)
WHERE c.active
  AND c.api_path IS NOT NULL
  AND r.reconciliation_status IN ('not_landed', 'behind', 'status_drift', 'absent_suspect')
  AND r.status_since < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL c.refetch_grace_minutes MINUTE)
  AND COALESCE(r.refetch_attempts, 0) < 5;  -- 5回で打ち切り、残りは警告で人が確認する
```

全20リソースのUNION、列の説明（OPTIONS）、設定表の初期値のINSERTを含む完全版は、チャットで渡した`record_tracking_ddl.sql`にある。子の`payload_fp`は「子の`source_record_index`が親オブジェクトの位置」であることを前提にしている。発注明細の埋め込み経路と発注明細の配分では、この意味を実データで確かめる。
