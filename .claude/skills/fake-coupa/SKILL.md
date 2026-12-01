---
name: fake-coupa
description: 偽のCoupa（src/coupa_record_tracking_loader/fake/）を使ってテストを書くとき、障害の種類や偽のCoupaの振る舞いを足すとき、実環境で測った結果に偽のCoupaを合わせるときに使う。障害の起こし方、ページの数え方、FakeClockの使い方、「プロセスの再起動」の再現のしかたを定める。
---

# 偽のCoupa

偽のCoupaは`httpx.MockTransport`のhandlerで、シナリオ（`fake/scenario.py`の`Scenario`）からデータを作って返す。
M1の障害の試験と`SOURCE=fake`の実行は、すべてこれを相手にする。

## テストの書き方

`tests/conftest.py`のfixtureを使う。

```python
def test_xxx(make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory) -> None:
    scenario = make_scenario(
        faults=[{"resource": "purchase_orders", "page": 3, "kind": "503", "times": 2}],
        users={"count": 100, "gap_ratio": 0.0},  # リソースごとの上書き
    )
    fake = FakeCoupa(scenario, clock=clock)
    client = make_client(fake, max_retries=3)
    ...
    assert fake.served_pages("purchase_orders") == 4
    assert clock.sleeps == [...]
```

- `make_scenario`の既定は`purchase_orders`（120件）、`purchase_order_lines`（200件、親は`purchase_orders`）、`users`（30件、`status_field`なし）の3つ
- `make_client`のトークンは取得後に5秒待つ。再試行の待ちだけを見たいときは、`clock.sleeps`から5.0を除く
- 送った要求は`fake.requests`、発行したトークンの数は`fake.tokens_issued`で確かめる
- 期待するidは`fake.data[resource].ids`から取る。idを手で書かない
- `run`まで通す試験は、`harness` fixtureを使う（`harness.fake(faults)`で偽のCoupaを作り直す）
- 発注ヘッダに発注明細を埋め込むには、発注明細の`parent`に`"embedded_as": "order-lines"`を書く。`id[in]`も使える

## 障害の数え方

- `page`は、そのリソースの一覧で200を返した回数に1を足した数。最大id・最小idの問い合わせ（`limit=1`）も数に入る
- エラーを返す障害（`429`、`5xx`、`401`、`connect_error`、`read_timeout`）はページを進めない。同じページで`times`回失敗してから成功する
- ページの中身を崩す障害（`unsorted`、`out_of_range`、`ignore_fields`、`ignore_order_by`）は、`page`から続く`times`ページに起こす
- `times: null`なら止めずに起こし続ける。`resource`を省くと、すべてのリソースに起こす
- `401`は発行済みのトークンをすべて失効させる。古いトークンでの呼び出しは、障害が終わっても401になる
- `429`の`retry_after`は秒数か、HTTPの日付の文字列で書く

## プロセスの再起動を再現する

`FakeCoupa`の障害の残り回数とページの数は、インスタンスごとに持つ。再起動のあとの`run`を試すときは、同じシナリオから`FakeCoupa`を作り直す。障害を起こし直したくなければ、`faults`を空にしたシナリオで作る。データは同じシナリオからは毎回同じになる。

## 振る舞いを足すとき

1. 障害の種類なら、`fake/scenario.py`の`FaultKind`に足す。ページの中身を崩すものは同じファイルの`_PAGE_ALTERING`にも足し、`FakeCoupa._list`の`match`で扱う。エラーを返すものは`FakeCoupa._fail`で扱う
2. `fake/scenario.py`のdocstringと、`docs/plan.md`4.2節の障害の表を直す
3. `tests/fake/test_fake_coupa.py`に、その振る舞いだけを確かめるテストを足す
4. 偽のCoupaが本物のCoupaの仮定に頼るなら、`docs/plan.md`5章の仮定の表に足す

偽のCoupaは本体のモジュールを使わない（`clock.py`だけは使ってよい）。本体の都合に合わせて偽のCoupaを本物から遠ざけない。

## 本物に合わせるとき（フェーズ7以降）

`scripts/probe.py`で測った応答（キーの名前、日時の形式、エラーの本文、`fields`の効き）が偽のCoupaと違ったら、偽のCoupaを本物に合わせ、本体を直し、計画5章の仮定の表に結果を書く。応答の例をテストのデータに入れるときは、テナントの実データ（名前、金額、メールアドレスなど）を含めない。
