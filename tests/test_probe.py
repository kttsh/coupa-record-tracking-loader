import contextlib
from pathlib import Path

import pytest

from coupa_record_tracking_loader.clock import FakeClock
from coupa_record_tracking_loader.fake.coupa import FakeCoupa
from coupa_record_tracking_loader.probe import (
    main,
    probe_embedded_lines,
    probe_resource,
    run_probe,
)
from tests.conftest import ClientFactory, ScenarioFactory, resource_config, scenario_resources

EMBEDDED = {
    "parent": {
        "resource": "purchase_orders",
        "field": "order-header-id",
        "embedded_as": "order-lines",
    }
}


def test_resource_probe_on_fake(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    result = probe_resource(
        make_client(fake), scenario_resources()["purchase_order_lines"], pages=3
    )
    ids = fake.data["purchase_order_lines"].ids
    assert (result.min_id, result.max_id) == (ids[0], ids[-1])
    assert result.keyset_ok
    assert result.full_page_ok
    assert result.fields_effective
    assert result.bytes_with_fields is not None
    assert result.bytes_without_fields is not None
    assert result.bytes_with_fields < result.bytes_without_fields
    assert result.updated_at_shape == "9999-99-99T99:99:99+99:99", "値は伏せる"
    assert result.updated_at_ok
    assert len(result.page_seconds) == 3


def test_resource_probe_reports_problems(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    faults = [
        {"resource": "purchase_orders", "kind": "ignore_fields", "page": 5},
        {"resource": "purchase_orders", "kind": "unsorted", "page": 7},
    ]
    fake = FakeCoupa(make_scenario(faults=faults), clock=clock)
    result = probe_resource(make_client(fake), scenario_resources()["purchase_orders"], pages=5)
    assert result.fields_effective is False
    assert "created-by" in result.unexpected_keys
    assert result.keyset_ok is False
    assert result.keyset_note is not None
    assert "昇順" in result.keyset_note


def test_unknown_path_is_reported(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(), clock=clock)
    missing = resource_config("users", api_path="/api/nope", status_field=None)
    result = probe_resource(make_client(fake), missing, pages=1)
    assert result.status_code == 404
    assert result.error is not None


def test_embedded_lines(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(purchase_order_lines=EMBEDDED), clock=clock)
    res = scenario_resources()
    result = probe_embedded_lines(
        make_client(fake), res["purchase_orders"], res["purchase_order_lines"]
    )
    assert result.error is None
    assert result.sampled_lines == 50
    assert result.headers > 0
    assert (result.headers_missing, result.lines_missing) == (0, 0)


def test_embedded_lines_detects_missing(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    """埋め込みのキーが違えば、明細はすべて欠けて見える。"""
    fake = FakeCoupa(make_scenario(purchase_order_lines=EMBEDDED), clock=clock)
    res = scenario_resources()
    result = probe_embedded_lines(
        make_client(fake),
        res["purchase_orders"],
        res["purchase_order_lines"],
        embedded_key="purchase-order-lines",
    )
    assert result.lines_missing == result.sampled_lines


def test_markdown_report(
    make_scenario: ScenarioFactory, clock: FakeClock, make_client: ClientFactory
) -> None:
    fake = FakeCoupa(make_scenario(purchase_order_lines=EMBEDDED), clock=clock)
    text = run_probe(
        make_client(fake),
        list(scenario_resources().values()),
        pages=2,
        embedded_key="order-lines",
        clock=clock,
        source="fake",
        rate_limit_rps=None,
    )
    assert text.startswith("# 実環境の計測結果")
    assert text.count("| OK |") >= 3
    assert "発注ヘッダの明細に入っていなかった発注明細: 0件" in text
    assert "user0" not in text, "応答の中身を書かない"


def test_main_writes_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).parents[1]
    for name in ["SOURCE", "FAKE_SCENARIO", "RESOURCES_FROM"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(root)
    monkeypatch.setattr("coupa_record_tracking_loader.probe.setup_logging", _no_logging)
    out = tmp_path / "probe.md"
    assert (
        main(
            [
                "--resources",
                "purchase_orders,purchase_order_lines",
                "--pages",
                "2",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    text = out.read_text(encoding="utf-8")
    assert "purchase_order_lines" in text
    assert "発注ヘッダの明細に入っていなかった発注明細: 0件" in text


def _no_logging(command: str) -> contextlib.nullcontext[None]:
    return contextlib.nullcontext()
