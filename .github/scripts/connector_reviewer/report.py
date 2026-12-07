"""The run report: what connector-reviewer did, in the job log, the job summary and an artifact.

The PR comment tells the author what connector-reviewer FOUND. This tells whoever runs connector-reviewer
what it DID: every model request (stage, status, latency, tokens, cost),
every bundle (turns, tools, why it stopped, what the fact-check removed),
triage and preflight decisions, and where the time went.

Nothing here contains a prompt, source code or a credential: request records
carry counts and statuses only, and any error text is already redacted by the
client.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from reviewer_core.llm import redact

from . import skeptic
from .review import (
    RunResult,
    incomplete_reasons,
    verify_cut_off_report,
    verify_skipped_report,
)


def call_line(event: dict[str, Any]) -> str:
    """One job-log line per model request, printed live as it completes."""
    if event.get("status") == 200:
        return (
            f"connector-reviewer: call {event['n']:>3} {event['stage']:<28} 200 {event['latency_ms']:>6}ms "
            f"in={event['input']} cached={event['cached']} out={event['output']} "
            f"reasoning={event['reasoning']} tools={event['tool_calls']} ${event['cost']:.5f}"
        )
    size = (
        f"sent={event['request_chars']}chars(~{event['input_tokens_est']}tok) "
        if "request_chars" in event
        else ""
    )
    return (
        f"connector-reviewer: call {event['n']:>3} {event['stage']:<28} {event['status']} {event['latency_ms']:>6}ms "
        f"attempt={event['attempt']} {size}{redact(str(event.get('error', '')))}"
    )


def build(res: RunResult) -> dict[str, Any]:
    st = res.state
    led = (st.ledger if st else {}) or {}
    # Every error is redacted again here, at the boundary to the Actions log and
    # the uploaded report: an error recorded anywhere upstream is covered.
    calls = [_redacted(c) for c in res.calls]
    ok = [c for c in calls if c.get("status") == 200]
    inp = sum(c.get("input", 0) for c in ok)
    return {
        "action": res.action,
        "reason": res.reason,
        "mode": res.mode,
        "mode_label": res.mode_label,
        "head": res.head,
        "incomplete": [redact(r) for r in incomplete_reasons(res)],
        "notes": res.notes,
        "timings_ms": res.timings_ms,
        "ledger": led,
        "totals": {
            "requests": len(calls),
            "failed_requests": len(calls) - len(ok),
            "input_tokens": inp,
            "cached_tokens": sum(c.get("cached", 0) for c in ok),
            "output_tokens": sum(c.get("output", 0) for c in ok),
            "reasoning_tokens": sum(c.get("reasoning", 0) for c in ok),
            "cache_hit_rate": round(sum(c.get("cached", 0) for c in ok) / inp, 3)
            if inp
            else 0.0,
            "cost_usd": round(sum(c.get("cost", 0.0) for c in ok), 6),
            "p50_latency_ms": sorted(c["latency_ms"] for c in ok)[len(ok) // 2]
            if ok
            else 0,
            "max_latency_ms": max((c["latency_ms"] for c in ok), default=0),
        },
        "bundles": [
            {
                "label": b.label,
                "turns": b.turns,
                "turn_budget": b.turn_budget,
                "planned": b.planned,
                "seconds": b.seconds,
                "forced": b.forced,
                "uncited_dropped": len(b.uncited),
                # Why each finding with no traced causal chain was dropped
                # (FND-5316): the reason only, never the quoted code.
                "untraced_dropped": [why for _, why in b.untraced],
                "tools": b.tool_calls,
                "stop": b.stop,
                # The context ceiling forced the final turn at this turn (0: it
                # did not), and whether that was early enough to be shallow.
                "ceiling_turn": b.ceiling_turn,
                "shallow": b.shallow,
                # An app-code bundle's empty final turn retried, and whether the
                # bundle still ended with no answer at all (FND-5316).
                "retried": b.retried,
                "unanswered": b.unanswered,
                # whole: the run report is where an error is read in full
                "error": redact(b.error) if b.error else b.error,
                "findings": len(b.findings),
                "unplaced": len(b.unplaced),
                "fact_check_removed": len(b.removed_by_reflector),
                **({"refusal": _redacted(b.refusal)} if b.refusal else {}),
            }
            for b in res.bundles
        ],
        "triage": {
            # Files not sent to the model, per reason (FND-5316: not every file
            # with a mechanical hunk, since the rest of such a file is reviewed).
            "mechanical": {k: len(v) for k, v in res.triage.withheld().items()},
            "renames": [f"{a} -> {b}" for a, b in res.triage.renames],
            "duplicates": len(res.triage.duplicate_of),
            "hunks_dropped": res.triage.hunks_dropped,
        },
        "skipped_files": [{"path": p, "why": w} for p, w in res.skipped_files],
        "new_findings": [
            {
                "id": f.id,
                "severity": f.severity,
                "category": f.category,
                "path": f.path,
                "line": f.line,
                "title": f.title,
            }
            for f in res.new_findings
        ],
        "resolved": {"free": res.resolved_free, "verified": res.resolved_verified},
        # The skeptic pass (skeptic.py): counts by outcome, and one entry per check
        # (locations only, never the quoted code).
        "skeptic": {
            "counts": skeptic.counts(res.skeptic),
            "checks": [
                {**o.to_report(), "error": redact(o.error)} for o in res.skeptic
            ],
        },
        "verify_cut_off": verify_cut_off_report(res),
        "verify_skipped": verify_skipped_report(res),
        "approach": (st.approach if st else {}) or {},
        "facts": (st.facts if st else {}) or {},
        "calls": calls,
    }


def _redacted(event: dict[str, Any]) -> dict[str, Any]:
    """`event` with its `error` text redacted (a copy; the original is kept)."""
    if not event.get("error"):
        return event
    return {**event, "error": redact(str(event["error"]))}


def _where(files: dict[str, list[str]]) -> str:
    return "; ".join(
        f"`{p}`" + (f" {', '.join(r)}" if r else "") for p, r in files.items()
    )


def _refusal_lines(bundles: list[dict[str, Any]]) -> list[str]:
    """Each request the model provider refused: its size, the full gateway error,
    and what it held, suspects (new since the last successful turn) first."""
    out: list[str] = []
    for b in bundles:
        r = b.get("refusal")
        if not r:
            continue
        out += [
            f"### Refused by the model provider: {r['stage']}",
            f"Turn {r['turn']} · request {r['request_chars']} chars (~{r['input_tokens_est']} tokens)",
            "",
            f"Gateway error: `{r['error']}`",
            "",
            "| new since last successful turn | source | chars | files and lines |",
            "|---|---|---|---|",
        ]
        for s in r["sent"]:
            what = s["kind"] + (f" {s['tool']}({s['args']})" if s.get("tool") else "")
            new = "**yes**" if s["after_turn"] == r["turn"] else ""
            out.append(
                f"| {new} | {what} | {s['chars']} | {_where(s.get('files') or {})} |"
            )
        out.append("")
    return out


def markdown(report: dict[str, Any], pr: int) -> str:
    t = report["totals"]
    tm = report["timings_ms"]
    lines = [
        f"## connector-reviewer · PR #{pr} · {report['action']} · {report.get('mode_label') or report['mode'] or '-'}",
        "",
    ]
    if report["reason"]:
        lines += [f"**Reason:** {report['reason']}", ""]
    for r in report["incomplete"]:
        lines.append(f"- ⚠️ incomplete: {r}")
    for n in report["notes"]:
        lines.append(f"- ℹ️ {n}")
    for key in ("verify_cut_off", "verify_skipped"):
        if report.get(key):
            lines.append(f"- {report[key]['message']}")
    lines += [
        "",
        "| requests | failed | input tok | cached | output tok | reasoning tok | cache hit | cost | p50 / max latency | total time |",
        "|---|---|---|---|---|---|---|---|---|---|",
        f"| {t['requests']} | {t['failed_requests']} | {t['input_tokens']} | {t['cached_tokens']} | {t['output_tokens']} "
        f"| {t['reasoning_tokens']} | {t['cache_hit_rate']:.0%} | ${t['cost_usd']:.4f} "
        f"| {t['p50_latency_ms'] / 1000:.1f}s / {t['max_latency_ms'] / 1000:.1f}s | {tm.get('total', 0) / 1000:.1f}s |",
        "",
    ]
    if tm:
        lines.append(
            "**Time by phase:** "
            + " · ".join(f"{k} {v / 1000:.1f}s" for k, v in tm.items() if k != "total")
        )
        lines.append("")
    if report["bundles"]:
        lines += [
            "### Bundles",
            "| bundle | turns | plan | tools | stop | time | findings | fact-check removed | no principle, dropped | not traced, dropped |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for b in report["bundles"]:
            tools = ", ".join(f"{k}×{v}" for k, v in b["tools"].items()) or "-"
            forced = f" (final turn forced: {b['forced']})" if b.get("forced") else ""
            lines.append(
                f"| {b['label']} | {b['turns']}/{b['turn_budget']} | {'yes' if b['planned'] else '-'} | {tools} "
                f"| {b['stop']}{forced}{(' — ' + b['error'][:80]) if b['error'] else ''} "
                f"| {b.get('seconds', 0):.1f}s | {b['findings']} | {b['fact_check_removed']} "
                f"| {b.get('uncited_dropped', 0)} | {len(b.get('untraced_dropped') or [])} |"
            )
        lines.append("")
    lines.extend(_refusal_lines(report["bundles"]))
    sk: dict[str, Any] = report.get("skeptic") or {}
    if sk.get("checks"):
        lines.append(
            "**Skeptic (new blocking findings):** "
            + ", ".join(f"{k} {v}" for k, v in sk["counts"].items() if v)
            + " — "
            + ", ".join(
                f"{c['id']} {c['outcome']}"
                + (
                    " → dropped"
                    if c.get("dropped")
                    else " → medium"
                    if c["outcome"] in skeptic.CHANGES
                    else ""
                )
                for c in sk["checks"]
            )
        )
        lines.append("")
    tri = report["triage"]
    if tri["mechanical"] or tri["duplicates"]:
        lines.append(
            "**Triage (not sent to the model):** "
            + ", ".join(f"{k}: {v}" for k, v in tri["mechanical"].items())
            + (f", duplicates: {tri['duplicates']}" if tri["duplicates"] else "")
        )
        lines.append("")
    if report["calls"]:
        lines += [
            "<details><summary>Every model request</summary>",
            "",
            "| # | stage | status | latency | in | cached | out | reasoning | cost |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for c in report["calls"]:
            if c.get("status") == 200:
                lines.append(
                    f"| {c['n']} | {c['stage']} | 200 | {c['latency_ms']}ms | {c['input']} | {c['cached']} | {c['output']} | {c['reasoning']} | ${c['cost']:.5f} |"
                )
            else:
                lines.append(
                    f"| {c['n']} | {c['stage']} | {c['status']} | {c['latency_ms']}ms | | | | | {c.get('error', '')[:60]} |"
                )
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def write(
    res: RunResult, pr: int, json_path: str | None, summary_path: str | None
) -> dict[str, Any]:
    rep = build(res)
    if json_path:
        Path(json_path).write_text(json.dumps(rep, indent=2, default=str))
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown(rep, pr))
    return rep
