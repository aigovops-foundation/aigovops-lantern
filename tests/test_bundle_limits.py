"""Input-size and count limits for bundle loading."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

import aigovops_lantern.bundle as bundle_mod
from aigovops_lantern.cli import app

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
BEACON = FIXTURES / "beacon_bundle"
NESTED_JSON = "[" * 100_000 + "]" * 100_000
runner = CliRunner()


def _assert_cli_error(path: Path, message: str) -> None:
    result = runner.invoke(app, ["read", str(path)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Traceback" not in result.output
    assert message.lower() in result.output.lower()


def _copy_beacon(tmp_path: Path) -> Path:
    bundle = tmp_path / "bundle"
    shutil.copytree(BEACON, bundle)
    return bundle


def _valid_receipt(i: int) -> dict[str, object]:
    return {
        "id": f"limit-test-{i}",
        "ts_utc": "2026-01-01T00:00:00Z",
        "user": {"sub": "test"},
        "vendor": "test",
        "model": "test",
        "version": "1.0",
        "event_type": "invocation",
        "environment": "test",
    }


def _write_receipts(path: Path, count: int, start: int = 0) -> None:
    path.write_text(
        "".join(json.dumps(_valid_receipt(i)) + "\n" for i in range(start, start + count)),
        encoding="utf-8",
    )


def _write_oversize_receipts(path: Path) -> None:
    valid_line = next((BEACON / "receipts").glob("*.ndjson")).read_bytes().splitlines()[0]
    with path.open("wb") as f:
        f.write(valid_line + b"\n")
        f.write(b"\n" * (64 * 1024 * 1024))


def test_manifest_json_nested_too_deep_exits_cleanly(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    (bundle / "manifest.json").write_text(NESTED_JSON, encoding="utf-8")
    _assert_cli_error(bundle, "nested too deeply")


def test_gate_decisions_json_nested_too_deep_exits_cleanly(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    (bundle / "gate_decisions.json").write_text(NESTED_JSON, encoding="utf-8")
    _assert_cli_error(bundle, "nested too deeply")


def test_standalone_json_nested_too_deep_exits_cleanly(tmp_path: Path) -> None:
    receipt = tmp_path / "x.json"
    receipt.write_text(NESTED_JSON, encoding="utf-8")
    _assert_cli_error(receipt, "nested too deeply")


def test_standalone_oversize_ndjson_exits_cleanly(tmp_path: Path) -> None:
    receipts = tmp_path / "big.ndjson"
    _write_oversize_receipts(receipts)
    _assert_cli_error(receipts, "limit")


def test_beacon_oversize_receipts_file_exits_cleanly(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    _write_oversize_receipts(next((bundle / "receipts").glob("*.ndjson")))
    _assert_cli_error(bundle, "limit")


def test_beacon_receipt_file_count_limit_exits_cleanly(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    receipts = bundle / "receipts"
    for i in range(1000):
        _write_receipts(receipts / f"extra-{i:04d}.ndjson", 1, i + 10)
    _assert_cli_error(bundle, "receipt file")


def test_total_receipt_limit_within_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundle_mod, "MAX_RECEIPTS", 3)
    receipts = tmp_path / "four.ndjson"
    _write_receipts(receipts, 4)
    _assert_cli_error(receipts, "3")


def test_total_receipt_limit_across_beacon_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundle_mod, "MAX_RECEIPTS", 3)
    bundle = _copy_beacon(tmp_path)
    receipt_files = sorted((bundle / "receipts").glob("*.ndjson"))
    _write_receipts(receipt_files[0], 2)
    _write_receipts(bundle / "receipts" / "second.ndjson", 2, 2)
    _assert_cli_error(bundle, "3")


def test_receipt_count_exactly_at_limit_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundle_mod, "MAX_RECEIPTS", 3)
    receipts = tmp_path / "three.ndjson"
    _write_receipts(receipts, 3)
    result = runner.invoke(app, ["read", "-f", "json", str(receipts)])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["receipt_ids"]) == 3


def test_beacon_total_bytes_limit_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _copy_beacon(tmp_path)
    files = [
        bundle / "manifest.json",
        bundle / "manifest.sha256",
        *sorted((bundle / "receipts").glob("*.ndjson")),
        bundle / "gate_decisions.json",
    ]
    file_sizes = [path.stat().st_size for path in files]
    monkeypatch.setattr(bundle_mod, "MAX_FILE_BYTES", max(file_sizes) + 1)
    monkeypatch.setattr(bundle_mod, "MAX_BUNDLE_BYTES", sum(file_sizes) - 1)
    _assert_cli_error(bundle, "bundle byte limit")


def test_standalone_bundle_byte_limit_bounds_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bundle_mod, "MAX_BUNDLE_BYTES", 1000)
    receipts = tmp_path / "receipts.ndjson"
    _write_receipts(receipts, 20)
    assert 1000 < receipts.stat().st_size < bundle_mod.MAX_FILE_BYTES
    _assert_cli_error(receipts, "bundle byte limit")


def test_beacon_manifest_with_utf8_bom_loads(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    manifest = bundle / "manifest.json"
    manifest.write_bytes(b"\xef\xbb\xbf" + manifest.read_bytes())
    result = runner.invoke(app, ["read", "-f", "json", str(bundle)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["receipt_count"] == 3


def test_beacon_manifest_encoded_as_utf16_loads(tmp_path: Path) -> None:
    bundle = _copy_beacon(tmp_path)
    manifest = bundle / "manifest.json"
    manifest.write_bytes(manifest.read_bytes().decode("utf-8").encode("utf-16"))
    result = runner.invoke(app, ["read", "-f", "json", str(bundle)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["receipt_count"] == 3
