"""Tests for the renderers and diff narrative."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from aigovops_lantern.bundle import load
from aigovops_lantern.render import (
    receipt_oneliner,
    render_bundle,
    render_diff,
    render_ucid,
)
from aigovops_lantern.ucid import Ucid, lookup

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
EVIL = "x` | <img src=https://evil.example/t.png> <!-- \n| forged | row |"


def _markdown_policy_receipt(
    receipt_id: str,
    subject: str,
    action: str,
    tier: str,
    decision: str,
    approver_role: str = "owner",
) -> dict[str, object]:
    return {
        "id": receipt_id,
        "ts_utc": "2026-10-29T00:00:00Z",
        "user": {"sub": "umbrella-conformance"},
        "vendor": "in-house",
        "model": "n/a",
        "version": "0.1.0",
        "prompt_hash": "x",
        "result_hash": "y",
        "event_type": "policy.control",
        "environment": "local",
        "subject": subject,
        "attributes": {
            "policy": "my-agent-v1",
            "action": action,
            "tier": tier,
            "decision": decision,
            "approver_role": approver_role,
        },
    }


def _write_receipts(path: Path, rows: list[dict[str, object]]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def _markdown_table_rows(out: str, section: str, columns: int) -> list[str]:
    lines = out.splitlines()
    start = lines.index(section)
    header = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("|"))
    rows: list[str] = []
    for line in lines[header + 2 :]:
        if not line:
            break
        if line.startswith("|"):
            assert len(re.findall(r"(?<!\\)\|", line)) == columns + 1
            rows.append(line)
    return rows


def _assert_code_spans_are_balanced(text: str) -> None:
    remaining = re.sub(r"(?<!`)(`+)(.*?)\1(?!`)", "", text, flags=re.DOTALL)
    assert "`" not in remaining


def _outside_code_spans(text: str) -> str:
    return re.sub(r"(?<!`)(`+)(.*?)\1(?!`)", "", text, flags=re.DOTALL)


def test_read_markdown_injection_is_escaped(tmp_path: Path) -> None:
    policy = _markdown_policy_receipt(
        "policy-1", "policy://unsafe", EVIL, EVIL, EVIL, approver_role=EVIL
    )
    gate_path = next((FIXTURES / "beacon_bundle" / "receipts").glob("*.ndjson"))
    gate = json.loads(gate_path.read_text().splitlines()[1])
    gate["id"] = "evil-gate-unique"
    gate["attributes"] = {
        **gate["attributes"],
        "gate": EVIL,
        "tier_target": EVIL,
        "reasons": [EVIL],
    }
    out = render_bundle(
        load(_write_receipts(tmp_path / "receipts.ndjson", [policy, gate])),
        fmt="markdown",
    )

    outside_code = _outside_code_spans(out)
    assert not re.search(r"(?<!\\)<", outside_code)
    assert "<!--" not in outside_code
    assert not any(line.startswith("| forged") for line in out.splitlines())
    assert len(_markdown_table_rows(out, "## Policy controls", columns=4)) == 1
    assert len(_markdown_table_rows(out, "## Gate decisions", columns=5)) == 1


def test_beacon_markdown_injection_is_escaped(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "beacon_bundle"
    shutil.copytree(FIXTURES / "beacon_bundle", bundle_dir)
    manifest_path = bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["beacon_version"] = EVIL
    manifest["signing_algorithm"] = EVIL
    manifest["public_key_fingerprints"] = [EVIL]
    manifest_path.write_text(json.dumps(manifest))

    out = render_bundle(load(bundle_dir), fmt="markdown")

    assert not re.search(r"(?<!\\)<", _outside_code_spans(out))
    assert not any(line.startswith("| forged") for line in out.splitlines())
    fingerprint = EVIL.replace("\n", " ")
    assert any(
        fingerprint in body
        for _fence, body in re.findall(r"(?<!`)(`{2,})(.*?)\1(?!`)", out)
    )


@pytest.mark.parametrize("role", [None, "engineer"])
def test_diff_markdown_injection_is_escaped(tmp_path: Path, role: str | None) -> None:
    changed_subject = "policy://unsafe` | rule"
    old_rows = [
        _markdown_policy_receipt("changed-old", changed_subject, "action", "C2", "deny"),
        _markdown_policy_receipt("removed`<img>", "policy://removed", "remove", "C1", "deny"),
    ]
    new_rows = [
        _markdown_policy_receipt("changed-new", changed_subject, "action", "C2", EVIL),
        _markdown_policy_receipt("added`<img>", "policy://added", "add", "C1", "allow"),
    ]
    old = load(_write_receipts(tmp_path / "old.ndjson", old_rows))
    new = load(_write_receipts(tmp_path / "new.ndjson", new_rows))

    out = render_diff(old, new, fmt="markdown", role=role)  # type: ignore[arg-type]

    assert not re.search(r"(?<!\\)<", _outside_code_spans(out))
    assert not any(line.startswith("| forged") for line in out.splitlines())
    rows = _markdown_table_rows(out, "## What changed", columns=4)
    assert rows
    _assert_code_spans_are_balanced(out)
    for line in out.splitlines():
        if line.startswith("- `"):
            _assert_code_spans_are_balanced(line)


def test_diff_added_id_pipe_is_not_escaped_outside_tables(tmp_path: Path) -> None:
    old = load(_write_receipts(tmp_path / "old.ndjson", []))
    new = load(
        _write_receipts(
            tmp_path / "new.ndjson",
            [_markdown_policy_receipt("id|pipe", "policy://new", "action", "C1", "allow")],
        )
    )

    out = render_diff(old, new, fmt="markdown")

    assert "- `id|pipe`" in out
    assert r"- `id\|pipe`" not in out


def test_ucid_markdown_injection_is_escaped() -> None:
    ucid = Ucid(
        id="UCID-X",
        title=EVIL,
        status=EVIL,
        nist_ai_rmf=(EVIL,),
        eu_ai_act_articles=(EVIL,),
        eu_ai_act_annex_iv=(EVIL,),
        iso_42001=(EVIL,),
        implementing_controls=(EVIL,),
    )

    out = render_ucid(ucid, fmt="markdown")

    assert out.splitlines()[0].startswith("# UCID-X — x")
    assert "forged" in out.splitlines()[0]
    assert sum(line.startswith("# ") for line in out.splitlines()) == 1
    assert not re.search(r"(?<!\\)<", _outside_code_spans(out))
    assert not any(line.startswith("| forged") for line in out.splitlines())


def test_text_markdown_injection_escaping_does_not_change_text_output() -> None:
    old = load(FIXTURES / "bundle_old.ndjson")
    new = load(FIXTURES / "bundle_new.ndjson")
    diff_out = render_diff(old, new, fmt="text")
    ucid_out = render_ucid(
        Ucid(id="UCID_X", title="title_with_underscores", status="status_value"),
        fmt="text",
    )

    for out in (diff_out, ucid_out):
        assert r"\_" not in out
        assert r"\|" not in out
        assert r"\<" not in out
    assert "title_with_underscores" in ucid_out


def test_render_bundle_json_is_valid_json() -> None:
    bundle = load(FIXTURES / "bundle_old.ndjson")
    out = render_bundle(bundle, fmt="json")
    data = json.loads(out)
    assert data["receipt_count"] == 8
    assert data["signed_count"] == 0
    assert "gate.evaluated" in data["event_types"]


def test_render_bundle_markdown_contains_summary() -> None:
    bundle = load(FIXTURES / "bundle_old.ndjson")
    out = render_bundle(bundle, fmt="markdown")
    assert "Bundle:" in out
    assert "Receipts:" in out
    assert "## Event types" in out
    # 0 signed receipts → warning should appear
    assert "No receipts in this bundle carry a signature envelope" in out


def test_render_bundle_markdown_with_role() -> None:
    bundle = load(FIXTURES / "bundle_signed.ndjson")
    out = render_bundle(bundle, fmt="markdown", role="auditor")
    assert "Auditor view" in out
    # signed bundle should NOT trigger the unsigned warning
    assert "No receipts in this bundle carry a signature envelope" not in out


def test_render_bundle_text_runs() -> None:
    bundle = load(FIXTURES / "bundle_old.ndjson")
    out = render_bundle(bundle, fmt="text")
    assert "Bundle" in out
    assert "Beacon signs. Lantern reads." in out


def test_render_diff_json() -> None:
    old = load(FIXTURES / "bundle_old.ndjson")
    new = load(FIXTURES / "bundle_new.ndjson")
    out = render_diff(old, new, fmt="json")
    data = json.loads(out)
    assert len(data["added_ids"]) == 4  # 12 new - 8 old shared = 4 added
    assert data["removed_ids"] == []
    assert data["kept_count"] == 8


def test_render_diff_markdown_no_change() -> None:
    bundle = load(FIXTURES / "bundle_old.ndjson")
    out = render_diff(bundle, bundle, fmt="markdown")
    assert "Added: **0**" in out
    assert "Removed: **0**" in out


def test_render_diff_role_compliance_mentions_ucid_mapping() -> None:
    old = load(FIXTURES / "bundle_old.ndjson")
    new = load(FIXTURES / "bundle_new.ndjson")
    out = render_diff(old, new, fmt="markdown", role="compliance")
    assert "Compliance view" in out
    assert "UCID" in out


def test_render_ucid_markdown() -> None:
    u = lookup("UCID-DATA-BIAS-001")
    out = render_ucid(u, fmt="markdown")
    assert "UCID-DATA-BIAS-001" in out
    assert "Dataset bias examination" in out
    assert "NIST AI RMF" in out
    assert "EU AI Act" in out
    assert "ISO/IEC 42001" in out


def test_render_ucid_json() -> None:
    u = lookup("UCID-DATA-BIAS-001")
    out = render_ucid(u, fmt="json")
    data = json.loads(out)
    assert data["id"] == "UCID-DATA-BIAS-001"
    assert data["status"] == "provisional"
    assert "MEASURE-2.11" in data["nist_ai_rmf"]


def test_render_ucid_text_does_not_interpret_registry_markup() -> None:
    u = Ucid(
        id="UCID-X-[bold]001[/bold]",
        title="[red]x[/red] [link=https://evil.example]click[/link]",
        status="[black on black]hidden[/black on black]",
        nist_ai_rmf=("[blink]MAP-1.1[/blink]",),
        eu_ai_act_articles=("[i]10[/i]",),
        eu_ai_act_annex_iv=("[u]2(d)[/u]",),
        iso_42001=("[dim]A.7.4[/dim]",),
        implementing_controls=("[reverse]ctrl[/reverse]",),
    )
    out = render_ucid(u, fmt="text")
    assert "UCID-X-[bold]001[/bold]" in out
    assert "[red]x[/red] [link=https://evil.example]click[/link]" in out
    assert "[black on black]hidden[/black on black]" in out
    assert "[blink]MAP-1.1[/blink]" in out
    assert "[i]10[/i]" in out
    assert "[u]2(d)[/u]" in out
    assert "[dim]A.7.4[/dim]" in out
    assert "[reverse]ctrl[/reverse]" in out


def test_receipt_oneliner_format() -> None:
    bundle = load(FIXTURES / "bundle_signed.ndjson")
    line = receipt_oneliner(bundle.receipts[0])
    assert "[✓]" in line  # signed mark
    assert "bundle.signed" in line


@pytest.mark.parametrize("role", ["engineer", "compliance", "auditor", "regulator"])
def test_all_roles_render_without_error(role: str) -> None:
    bundle = load(FIXTURES / "bundle_signed.ndjson")
    out = render_bundle(bundle, fmt="markdown", role=role)  # type: ignore[arg-type]
    assert role.title() in out
