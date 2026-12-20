"""Human-facing rendering for receipts, bundles, diffs, and UCIDs.

Three render targets are supported:

  - ``text`` — Rich-styled terminal output (default)
  - ``markdown`` — plain Markdown suitable for PR comments and email
  - ``json`` — machine-readable, for downstream tooling

Lantern follows a "dignity premise": every output explains what it
shows and what action (if any) the reader should consider. We do not
emit raw artifact dumps without context.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Literal

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .bundle import Bundle, GateDecision, Receipt
from .ucid import Ucid

RenderFormat = Literal["text", "markdown", "json"]

Role = Literal["engineer", "compliance", "auditor", "regulator"]

_ROLE_TONES: dict[Role, str] = {
    "engineer": (
        "Engineer view — focus on the integrity of the pipeline that produced this bundle."
    ),
    "compliance": (
        "Compliance view — focus on which controls are covered, which gaps remain, and the "
        "evidence-to-control mapping."
    ),
    "auditor": (
        "Auditor view — focus on the chain of custody: who produced each receipt, when, "
        "in which environment, and whether the receipt carries a signature."
    ),
    "regulator": (
        "Regulator view — focus on framework citations (NIST AI RMF, EU AI Act, ISO 42001) "
        "and which obligations the bundle claims to satisfy."
    ),
}


# ──────────────────────────────────────────────────────────────────────
# Gate decisions, policy controls, Beacon bundle facts
# ──────────────────────────────────────────────────────────────────────

_DECISION_RANK = {"allow": 0, "hold": 1, "deny": 2}
_TIER_RANK = {f"C{i}": i for i in range(5)}
_TIER_TARGET_RANK = {**_TIER_RANK, **{f"T{i}": i for i in range(5)}}
_RESULT_RANK = {
    "PASS": 0,
    "ALLOW": 0,
    "ALLOWED": 0,
    "APPROVED": 0,
    "HOLD": 1,
    "FAIL": 2,
    "DENY": 2,
    "DENIED": 2,
}
_RANKED_FIELDS: dict[str, tuple[dict[str, int], Callable[[str], str]]] = {
    "decision": (_DECISION_RANK, str.lower),
    "tier": (_TIER_RANK, str.upper),
    "tier_target": (_TIER_TARGET_RANK, str.upper),
    "result": (_RESULT_RANK, str.upper),
}
_CHANGE_FIELDS = (
    "tier",
    "decision",
    "approver_role",
    "reason",
    "result",
    "tier_target",
    "reasons",
    "status",
)


def _policy_controls(bundle: Bundle) -> list[Receipt]:
    return [
        r
        for r in bundle.receipts
        if r.event_type == "policy.control" and "decision" in r.attributes
    ]


def _gate_dict(g: GateDecision) -> dict[str, object]:
    return {
        "receipt_id": g.receipt_id,
        "gate": g.gate,
        "result": g.result,
        "tier_target": g.tier_target,
        "reasons": list(g.reasons),
    }


def _beacon_dict(bundle: Bundle) -> dict[str, object] | None:
    b = bundle.beacon
    if b is None:
        return None
    return {
        "beacon_version": b.beacon_version,
        "generated_at_utc": b.generated_at_utc,
        "signing_algorithm": b.signing_algorithm,
        "public_key_fingerprints": list(b.public_key_fingerprints),
        "manifest_sha256_ok": b.manifest_sha256_ok,
        "receipt_files": list(b.receipt_files),
        "gate_decision_rows": b.gate_decision_rows,
        "problems": b.problems,
    }


def _md(v: object) -> str:
    s = str(v).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    s = s.replace("\\", "\\\\")
    for char in "`*_[]<>|!#~&":
        s = s.replace(char, f"\\{char}")
    return s


def _md_code(v: object, *, in_table: bool = False) -> str:
    s = str(v).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    if in_table:
        s = s.replace("|", r"\|")
    if not s:
        return "—"
    fence = "`" * (max((len(run) for run in re.findall(r"`+", s)), default=0) + 1)
    if s.startswith(("`", " ")) or s.endswith(("`", " ")):
        s = f" {s} "
    return f"{fence}{s}{fence}"


def _md_value(v: object, markdown: bool) -> str:
    return _md(v) if markdown else str(v)


def _md_code_value(v: object, markdown: bool, *, in_table: bool = False) -> str:
    return _md_code(v, in_table=in_table) if markdown else f"`{v}`"


def _beacon_markdown(bundle: Bundle) -> list[str]:
    b = bundle.beacon
    if b is None:
        return []
    sha = {True: "matches", False: "**MISMATCH**", None: "absent"}[b.manifest_sha256_ok]
    lines = [
        "## Beacon audit bundle",
        "",
        f"- **Beacon version:** {_md(b.beacon_version or 'unknown')}",
        f"- **Generated:** {_md(b.generated_at_utc or 'unknown')}",
        f"- **Signing:** {_md(b.signing_algorithm or 'unknown')} · keys "
        + (", ".join(_md_code(k) for k in b.public_key_fingerprints) or "none listed"),
        f"- **manifest.sha256:** {sha}",
        "- **Receipt files:** " + ", ".join(_md_code(f) for f in b.receipt_files),
        f"- **gate_decisions.json rows:** {b.gate_decision_rows}",
    ]
    for problem in b.problems:
        lines.append(f"- ⚠️ {_md(problem)}")
    lines.append("")
    return lines


def _gates_markdown(bundle: Bundle, role: Role | None) -> list[str]:
    gates = bundle.gate_decisions
    if not gates:
        return []
    passed = sum(1 for g in gates if g.passed)
    lines = [
        "## Gate decisions",
        "",
        f"{passed} of {len(gates)} gate decision(s) passed.",
        "",
        "| Receipt | Gate | Tier target | Result | Reasons |",
        "|---|---|---|---|---|",
    ]
    for g in gates:
        reasons = "; ".join(g.reasons) if g.reasons else "—"
        lines.append(
            f"| {_md_code(g.receipt_id, in_table=True)} "
            f"| {_md(g.gate)} | {_md(g.tier_target or '—')} "
            f"| **{_md(g.result)}** | {_md(reasons)} |"
        )
    if role == "auditor":
        lines.append("")
        lines.append(
            "> Each decision is only as good as its receipt's signature. Lantern reports "
            "presence, not validity — run `beacon-verify` on the bundle."
        )
    lines.append("")
    return lines


def _controls_markdown(bundle: Bundle) -> list[str]:
    controls = _policy_controls(bundle)
    if not controls:
        return []
    lines = [
        "## Policy controls",
        "",
        "| Action | Tier | Decision | Approver / reason |",
        "|---|---|---|---|",
    ]
    for r in controls:
        a = r.attributes
        who = a.get("approver_role") or a.get("reason") or "—"
        lines.append(
            f"| {_md_code(a.get('action', r.subject or '?'), in_table=True)} "
            f"| {_md(a.get('tier', '—'))} "
            f"| **{_md(a.get('decision'))}** | {_md(who)} |"
        )
    lines.append("")
    return lines


def _gate_key(g: GateDecision, r: Receipt) -> str:
    # Never pair decisions across inventory items. With no inventory id
    # (a receipt outside a Beacon bundle), the model identity stands in.
    item = g.inventory_id or f"{r.vendor}/{r.model}@{r.raw.get('version', '?')}/{r.environment}"
    return f"gate://{g.gate}/{item}"


def _comparable(r: Receipt, g: GateDecision | None) -> dict[str, object]:
    a: dict[str, object] = dict(r.attributes)
    if g is not None:
        a["result"] = g.result
        a["tier_target"] = g.tier_target
        a["reasons"] = "; ".join(g.reasons) if g.reasons else None
    return a


def _weakened(field_name: str, old: object, new: object) -> bool:
    """True when ``new`` is less restrictive than ``old``.

    Values are normalized (trimmed, case-folded) before ranking. Once the old
    value is known, an unknown or missing new value fails closed and counts
    as weakened.
    """
    spec = _RANKED_FIELDS.get(field_name)
    if spec is None:
        return False
    ranks, norm = spec

    def rank(v: object) -> int | None:
        return None if v is None else ranks.get(norm(str(v).strip()))

    old_rank = rank(old)
    if old_rank is None:
        return False
    new_rank = rank(new)
    return new_rank is None or new_rank < old_rank


def compute_changes(old: Bundle, new: Bundle) -> list[dict[str, object]]:
    """Field-level changes between receipts that describe the same thing.

    Receipts are paired by ``subject`` (policy controls, checks) or, for gate
    decisions, by gate + inventory item, comparing the latest decision in
    each bundle. ``weakened`` marks a lower decision (deny > hold > allow), a
    lower tier or tier target, a gate result that moved toward pass, or an
    unknown/removed value where a known one stood — the Knight Capital case:
    a policy change is itself a governed event.
    """
    def latest(b: Bundle) -> dict[str, tuple[Receipt, GateDecision | None]]:
        gates = {g.receipt_id: g for g in b.gate_decisions}
        out: dict[str, tuple[Receipt, GateDecision | None]] = {}
        for r in sorted(b.receipts, key=lambda x: x.ts_utc):
            g = gates.get(r.id)
            k = _gate_key(g, r) if g is not None else r.subject
            if k is not None:
                out[k] = (r, g)
        return out

    old_by, new_by = latest(old), latest(new)
    changes: list[dict[str, object]] = []
    for key in sorted(set(old_by) & set(new_by)):
        (o, og), (n, ng) = old_by[key], new_by[key]
        if o.id == n.id:
            continue
        oa, na = _comparable(o, og), _comparable(n, ng)
        for f in _CHANGE_FIELDS:
            if oa.get(f) != na.get(f):
                changes.append(
                    {
                        "subject": key,
                        "field": f,
                        "old": None if oa.get(f) is None else str(oa.get(f)),
                        "new": None if na.get(f) is None else str(na.get(f)),
                        "weakened": _weakened(f, oa.get(f), na.get(f)),
                    }
                )
    return changes


# ──────────────────────────────────────────────────────────────────────
# `lantern read`
# ──────────────────────────────────────────────────────────────────────


def render_bundle(bundle: Bundle, fmt: RenderFormat, role: Role | None = None) -> str:
    """Render a bundle in the requested format."""
    if fmt == "json":
        return _bundle_to_json(bundle)
    if fmt == "markdown":
        return _bundle_to_markdown(bundle, role=role)
    return _bundle_to_text(bundle, role=role)


def _bundle_to_json(bundle: Bundle) -> str:
    payload: dict[str, object] = {
        "source": str(bundle.source),
        "receipt_count": len(bundle),
        "signed_count": bundle.signed_count,
        "event_types": bundle.event_types,
        "evidence_types": bundle.evidence_type_counts,
        "receipt_ids": sorted(bundle.id_set),
        "gate_decisions": [_gate_dict(g) for g in bundle.gate_decisions],
    }
    beacon = _beacon_dict(bundle)
    if beacon is not None:
        payload["beacon_bundle"] = beacon
    return json.dumps(payload, indent=2, sort_keys=True)


def _bundle_to_markdown(bundle: Bundle, role: Role | None) -> str:
    lines: list[str] = []
    lines.append(f"# Bundle: {_md_code(bundle.source.name)}")
    lines.append("")
    lines.append("_AIGovOps Lantern — Beacon signs. Lantern reads._")
    lines.append("")
    if role:
        lines.append(f"> **{role.title()} view.** {_ROLE_TONES[role]}")
        lines.append("")
    lines.append(f"- **Receipts:** {len(bundle)}")
    lines.append(f"- **Signed:** {bundle.signed_count} of {len(bundle)}")
    lines.append(f"- **Distinct event types:** {len(bundle.event_types)}")
    lines.append(f"- **Distinct evidence types:** {len(bundle.evidence_type_counts)}")
    lines.append("")
    lines.append("## Event types")
    lines.append("")
    lines.append("| Event | Count |")
    lines.append("|---|---:|")
    for ev, count in sorted(bundle.event_types.items(), key=lambda kv: -kv[1]):
        lines.append(f"| {_md_code(ev, in_table=True)} | {count} |")
    if bundle.evidence_type_counts:
        lines.append("")
        lines.append("## Evidence types")
        lines.append("")
        lines.append("| Type | Count |")
        lines.append("|---|---:|")
        for et, count in sorted(bundle.evidence_type_counts.items(), key=lambda kv: -kv[1]):
            lines.append(f"| {_md_code(et, in_table=True)} | {count} |")
    lines.append("")
    lines.extend(_beacon_markdown(bundle))
    lines.extend(_gates_markdown(bundle, role))
    lines.extend(_controls_markdown(bundle))
    if bundle.signed_count == 0:
        lines.append("")
        lines.append("> ⚠️ **No receipts in this bundle carry a signature envelope.**")
        lines.append(
            "> Lantern reads but does not verify signatures. Run `beacon verify` "
            "to confirm cryptographic integrity before relying on this bundle."
        )
    lines.append("")
    return "\n".join(lines)


def _bundle_to_text(bundle: Bundle, role: Role | None) -> str:
    console = Console(record=True, force_terminal=True, width=100)

    header = f"[bold]Bundle:[/bold] {escape(bundle.source.name)}"
    subtitle = "Beacon signs. Lantern reads."
    console.print(Panel(f"{header}\n[dim]{subtitle}[/dim]", border_style="cyan"))

    if role:
        console.print(f"[yellow]{role.title()} view —[/yellow] {_ROLE_TONES[role]}")
        console.print()

    summary = Table(show_header=False, box=None, padding=(0, 1))
    summary.add_column(style="bold")
    summary.add_column()
    summary.add_row("Receipts", str(len(bundle)))
    summary.add_row("Signed", f"{bundle.signed_count} of {len(bundle)}")
    summary.add_row("Distinct event types", str(len(bundle.event_types)))
    summary.add_row("Distinct evidence types", str(len(bundle.evidence_type_counts)))
    console.print(summary)
    console.print()

    if bundle.event_types:
        ev_table = Table(title="Event types", show_header=True, header_style="bold cyan")
        ev_table.add_column("Event")
        ev_table.add_column("Count", justify="right")
        for ev, count in sorted(bundle.event_types.items(), key=lambda kv: -kv[1]):
            ev_table.add_row(escape(ev), str(count))
        console.print(ev_table)
        console.print()

    if bundle.evidence_type_counts:
        et_table = Table(title="Evidence types", show_header=True, header_style="bold cyan")
        et_table.add_column("Type")
        et_table.add_column("Count", justify="right")
        for et, count in sorted(bundle.evidence_type_counts.items(), key=lambda kv: -kv[1]):
            et_table.add_row(escape(et), str(count))
        console.print(et_table)
        console.print()

    _text_sections(console, bundle)

    if bundle.signed_count == 0:
        console.print(
            "[yellow]⚠ No receipts in this bundle carry a signature envelope.[/yellow]"
        )
        console.print(
            "[dim]Lantern reads but does not verify signatures. "
            "Run `beacon verify` for cryptographic assurance.[/dim]"
        )

    return console.export_text()


def _text_sections(console: Console, bundle: Bundle) -> None:
    b = bundle.beacon
    if b is not None:
        sha = {True: "matches", False: "[red]MISMATCH[/red]", None: "absent"}[
            b.manifest_sha256_ok
        ]
        console.print(
            f"[bold]Beacon audit bundle[/bold] v{escape(b.beacon_version or '?')} · "
            f"{escape(b.signing_algorithm or '?')} · "
            f"keys {escape(', '.join(b.public_key_fingerprints) or '-')} · "
            f"manifest.sha256 {sha} · gate_decisions.json rows {b.gate_decision_rows}"
        )
        for problem in b.problems:
            console.print(f"[yellow]⚠ {escape(problem)}[/yellow]")
        console.print()
    gates = bundle.gate_decisions
    if gates:
        t = Table(title="Gate decisions", show_header=True, header_style="bold cyan")
        for col in ("Receipt", "Gate", "Tier target", "Result", "Reasons"):
            t.add_column(col)
        for g in gates:
            style = "green" if g.passed else "red"
            t.add_row(
                escape(g.receipt_id),
                escape(g.gate),
                escape(g.tier_target or "-"),
                f"[{style}]{escape(g.result)}[/{style}]",
                escape("; ".join(g.reasons) or "-"),
            )
        console.print(t)
        console.print()
    controls = _policy_controls(bundle)
    if controls:
        t = Table(title="Policy controls", show_header=True, header_style="bold cyan")
        for col in ("Action", "Tier", "Decision", "Approver / reason"):
            t.add_column(col)
        for r in controls:
            a = r.attributes
            t.add_row(
                escape(str(a.get("action", r.subject or "?"))),
                escape(str(a.get("tier", "-"))),
                escape(str(a.get("decision"))),
                escape(str(a.get("approver_role") or a.get("reason") or "-")),
            )
        console.print(t)
        console.print()


# ──────────────────────────────────────────────────────────────────────
# `lantern diff`
# ──────────────────────────────────────────────────────────────────────


def render_diff(
    old: Bundle, new: Bundle, fmt: RenderFormat, role: Role | None = None
) -> str:
    """Compare two bundles and render a role-targeted narrative."""
    added_ids = sorted(new.id_set - old.id_set)
    removed_ids = sorted(old.id_set - new.id_set)
    kept_count = len(new.id_set & old.id_set)

    old_events = old.event_types
    new_events = new.event_types
    event_keys = sorted(set(old_events) | set(new_events))
    event_deltas = [
        (ev, old_events.get(ev, 0), new_events.get(ev, 0))
        for ev in event_keys
        if old_events.get(ev, 0) != new_events.get(ev, 0)
    ]

    changes = compute_changes(old, new)

    if fmt == "json":
        return json.dumps(
            {
                "changes": changes,
                "old": str(old.source),
                "new": str(new.source),
                "added_ids": added_ids,
                "removed_ids": removed_ids,
                "kept_count": kept_count,
                "event_deltas": [
                    {"event": ev, "old": o, "new": n} for ev, o, n in event_deltas
                ],
            },
            indent=2,
            sort_keys=True,
        )

    narrative = _diff_narrative(
        old=old,
        new=new,
        added_ids=added_ids,
        removed_ids=removed_ids,
        kept_count=kept_count,
        event_deltas=event_deltas,
        role=role,
        changes=changes,
        markdown=fmt == "markdown",
    )

    if fmt == "markdown":
        return narrative
    # text uses Rich for color
    console = Console(record=True, force_terminal=True, width=100)
    # markup=False: subjects, reasons and ids come from the bundle and must
    # never be interpreted as Rich markup (or hyperlinks).
    console.print(narrative, markup=False)
    return console.export_text()


def _diff_narrative(
    *,
    old: Bundle,
    new: Bundle,
    added_ids: list[str],
    removed_ids: list[str],
    kept_count: int,
    event_deltas: list[tuple[str, int, int]],
    role: Role | None,
    markdown: bool,
    changes: list[dict[str, object]] | None = None,
) -> str:
    lines: list[str] = []
    lines.append(
        f"# Diff: {_md_code_value(old.source.name, markdown)} → "
        f"{_md_code_value(new.source.name, markdown)}"
    )
    lines.append("")
    if role:
        lines.append(f"> **{role.title()} view.** {_ROLE_TONES[role]}")
        lines.append("")
    lines.append(f"- Added: **{len(added_ids)}**")
    lines.append(f"- Removed: **{len(removed_ids)}**")
    lines.append(f"- Carried over: **{kept_count}**")
    lines.append(f"- Old total: {len(old)} · New total: {len(new)}")
    lines.append("")

    if event_deltas:
        lines.append("## Event type changes")
        lines.append("")
        lines.append("| Event | Was | Now | Δ |")
        lines.append("|---|---:|---:|---:|")
        for ev, o, n in event_deltas:
            delta = n - o
            sign = "+" if delta > 0 else ""
            lines.append(
                f"| {_md_code_value(ev, markdown, in_table=True)} "
                f"| {o} | {n} | {sign}{delta} |"
            )
        lines.append("")
    else:
        lines.append("_No change in the distribution of event types._")
        lines.append("")

    lines.extend(_changes_markdown(changes or [], role, markdown=markdown))

    if role == "engineer" and event_deltas:
        lines.append("### What an engineer should check")
        lines.append("")
        new_fail = next(
            (n for ev, _o, n in event_deltas if ev == "gate.failed" and n > 0), 0
        )
        if new_fail:
            lines.append(
                f"- {new_fail} `gate.failed` receipt(s) appear in the new bundle. "
                "Look at the gate name and inspect the policy file before re-running."
            )
        new_signed = next(
            (n - o for ev, o, n in event_deltas if ev == "bundle.signed"), 0
        )
        if new_signed > 0:
            lines.append(
                f"- {new_signed} additional `bundle.signed` event(s) — pipeline produced new "
                "signed artifacts; confirm they correspond to expected releases."
            )

    if role == "compliance" and added_ids:
        lines.append("### What compliance should review")
        lines.append("")
        new_evidence_types = (
            set(new.evidence_type_counts) - set(old.evidence_type_counts)
        )
        if new_evidence_types:
            lines.append(
                "- New evidence types introduced: "
                + ", ".join(
                    _md_code_value(t, markdown) for t in sorted(new_evidence_types)
                )
            )
        lines.append(
            f"- {len(added_ids)} new receipt(s) — confirm each maps to a UCID via the "
            "implementing-controls crosswalk."
        )

    if role == "auditor":
        unsigned_new = sum(1 for r in new.receipts if r.id in added_ids and not r.is_signed)
        if unsigned_new:
            lines.append("### What an auditor should flag")
            lines.append("")
            lines.append(
                f"- {unsigned_new} of the {len(added_ids)} newly-added receipt(s) "
                "have no signature envelope. Lantern does not verify signatures — "
                "run `beacon verify` to confirm chain of custody."
            )

    if added_ids:
        lines.append("")
        lines.append("## Added receipt IDs")
        lines.append("")
        for rid in added_ids[:20]:
            lines.append(f"- {_md_code_value(rid, markdown)}")
        if len(added_ids) > 20:
            lines.append(f"- … and {len(added_ids) - 20} more")
    if removed_ids:
        lines.append("")
        lines.append("## Removed receipt IDs")
        lines.append("")
        for rid in removed_ids[:20]:
            lines.append(f"- {_md_code_value(rid, markdown)}")
        if len(removed_ids) > 20:
            lines.append(f"- … and {len(removed_ids) - 20} more")

    return "\n".join(lines)


def _changes_markdown(
    changes: list[dict[str, object]], role: Role | None, markdown: bool
) -> list[str]:
    if not changes:
        return []
    lines = [
        "## What changed",
        "",
        "| Subject | Field | Was | Now |",
        "|---|---|---|---|",
    ]
    for c in changes:
        flag = " ⚠️ weakened" if c["weakened"] else ""
        lines.append(
            f"| {_md_code_value(c['subject'], markdown, in_table=True)} "
            f"| {_md_value(c['field'], markdown)} "
            f"| {_md_value(c['old'] or '—', markdown)} "
            f"| **{_md_value(c['new'] or '—', markdown)}**{flag} |"
        )
    lines.append("")
    weakened = sorted({str(c["subject"]) for c in changes if c["weakened"]})
    failing = sorted(
        {
            str(c["subject"])
            for c in changes
            if c["field"] == "result" and str(c["new"]).upper() == "FAIL"
        }
    )
    if role == "engineer" and (weakened or failing):
        lines.append("### What an engineer should check")
        lines.append("")
        for subj in weakened:
            lines.append(
                f"- {_md_code_value(subj, markdown)} was **weakened**. "
                "A policy change is itself a governed event: "
                "the policy gate should refuse the merge until a reviewer has seen this diff."
            )
        for subj in failing:
            lines.append(
                f"- {_md_code_value(subj, markdown)} now **fails** its gate. "
                "Read the reasons before re-running."
            )
        lines.append("")
    elif weakened:
        lines.append(
            f"> ⚠️ {len(weakened)} rule(s) weakened: "
            + ", ".join(_md_code_value(x, markdown) for x in weakened)
        )
        lines.append("")
    return lines


# ──────────────────────────────────────────────────────────────────────
# `lantern explain`
# ──────────────────────────────────────────────────────────────────────


def render_ucid(u: Ucid, fmt: RenderFormat) -> str:
    if fmt == "json":
        return json.dumps(
            {
                "id": u.id,
                "title": u.title,
                "status": u.status,
                "nist_ai_rmf": list(u.nist_ai_rmf),
                "eu_ai_act_articles": list(u.eu_ai_act_articles),
                "eu_ai_act_annex_iv": list(u.eu_ai_act_annex_iv),
                "iso_42001": list(u.iso_42001),
                "implementing_controls": list(u.implementing_controls),
            },
            indent=2,
            sort_keys=True,
        )

    markdown = fmt == "markdown"
    lines: list[str] = []
    lines.append(
        f"# {_md_value(u.id, markdown)} — {_md_value(u.title, markdown)}"
    )
    lines.append("")
    lines.append(f"**Status:** {_md_code_value(u.status, markdown)}")
    lines.append("")
    if u.nist_ai_rmf:
        lines.append(
            "**NIST AI RMF:** "
            + ", ".join(_md_code_value(x, markdown) for x in u.nist_ai_rmf)
        )
    if u.eu_ai_act_articles or u.eu_ai_act_annex_iv:
        bits: list[str] = []
        if u.eu_ai_act_articles:
            bits.append(
                "Articles "
                + ", ".join(_md_value(x, markdown) for x in u.eu_ai_act_articles)
            )
        if u.eu_ai_act_annex_iv:
            bits.append(
                "Annex IV "
                + ", ".join(_md_value(x, markdown) for x in u.eu_ai_act_annex_iv)
            )
        lines.append("**EU AI Act:** " + " · ".join(bits))
    if u.iso_42001:
        lines.append(
            "**ISO/IEC 42001:** "
            + ", ".join(_md_code_value(x, markdown) for x in u.iso_42001)
        )
    if u.implementing_controls:
        lines.append(
            "**Implementing controls:** "
            + ", ".join(_md_code_value(x, markdown) for x in u.implementing_controls)
        )
    lines.append("")
    lines.append("> Source of truth: ")
    lines.append(
        "> https://github.com/aigovops-foundation/umbrella-govops/blob/main/UCID-REGISTRY.md"
    )

    md = "\n".join(lines)
    if fmt == "markdown":
        return md
    # text — print via Rich for nice styling
    console = Console(record=True, force_terminal=True, width=100)
    console.print(Panel(Text(md), border_style="cyan", title=Text(u.id)))
    return console.export_text()


def receipt_oneliner(r: Receipt) -> str:
    """A single line summary for log-style output."""
    sig = "✓" if r.is_signed else " "
    return f"[{sig}] {r.ts_utc}  {r.event_type:<32} {r.subject or '-'}"
