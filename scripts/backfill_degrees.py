#!/usr/bin/env python3
"""Controlled eligibility.degrees backfill using upgraded deterministic rules.

Strictly enforces OpenGSA privacy and provenance boundaries:
- Never guesses degrees from program titles alone or program_descriptor claims.
- Never sends restricted/hash_only/NTU/disabled sources over the network in --live mode.
- Synchronizes candidate_sha256 in data/temporal-observations.json (preserving temporal
  rules untouched) and data/source-chain-index.json whenever candidates are updated.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.extract_candidates import limit_evidence_excerpts, make_field_evidence  # noqa: E402
from scripts.radar_metadata import known_hand_authored  # noqa: E402
from scripts.review_candidates import candidate_fingerprint  # noqa: E402
from scripts.scan_sources import Fetcher, ScanError, html_document, pdf_document  # noqa: E402
from scripts.semantic_facts import (  # noqa: E402
    DEGREE_PATTERNS,
    PLACEHOLDER,
    compact,
    degree_terms,
    discover_identity,
)
from scripts.temporal_model import source_allowed  # noqa: E402
from scripts.time_policy import validate_temporal_snapshot  # noqa: E402
from scripts.verify_candidates import verify_candidate  # noqa: E402

NEGATION_CLAUSE_RE = re.compile(r"不得|不含|不包括|排除|不適用")
DESCRIPTOR_MARKERS = ("相關計畫", "多身分約用制度", "教學助理相關制度", "研究生獎勵金相關制度")


def _positive_clauses(text: str) -> str:
    parts = [p for p in re.split(r"[，,；;。]", text or "") if not NEGATION_CLAUSE_RE.search(p)]
    return "；".join(parts)


def _blocks_support_degrees(blocks: list[dict], degrees: list[str], units: list[dict]) -> bool:
    """Ensure every inferred degree matches evidence units and no conflicting doc level exists."""
    if not degrees or not units:
        return False
    unit_text = compact("".join(b.get("text", "") for b in units))
    if not all(DEGREE_PATTERNS[d].search(unit_text) for d in degrees):
        return False
    full_pos = _positive_clauses(compact("".join(b.get("text", "") for b in blocks)))
    doc_degrees = set(degree_terms(full_pos))
    return not (doc_degrees - set(degrees))


def recover_degrees_offline(candidate: dict, *, hand_ids: set[str] | None = None) -> tuple[bool, list[str]]:
    """Recover degrees solely from already-stored eligibility identity and field_evidence."""
    hand = known_hand_authored() if hand_ids is None else set(hand_ids)
    if candidate.get("candidate_id") in hand:
        return False, []
    elig = candidate.get("eligibility") or {}
    if elig.get("degrees"):
        return False, []
    id_obj = elig.get("identity") or {}
    if id_obj.get("claim_kind") == "program_descriptor":
        return False, []
    id_text = id_obj.get("text") or ""
    if any(m in id_text for m in DESCRIPTOR_MARKERS):
        return False, []

    field_ev = candidate.get("field_evidence") or []
    elig_ev = [
        e for e in field_ev
        if (e.get("field_path") or "").startswith("eligibility.") and e.get("excerpt")
    ]
    texts = []
    if id_text and id_text != PLACEHOLDER:
        texts.append(id_text)
    texts.extend(e["excerpt"] for e in elig_ev)
    if not texts:
        return False, []

    found = degree_terms(_positive_clauses("；".join(texts)))
    if not found:
        return False, []

    meta = candidate.get("source_metadata") or {}
    sid = meta.get("source_id")
    rev_id = meta.get("revision_id")
    id_ev = [e for e in field_ev if e.get("field_path") == "eligibility.identity"]
    base_ev = id_ev or elig_ev[:1]
    if not base_ev:
        return False, []

    cand = deepcopy(candidate)
    cand["eligibility"]["degrees"] = found
    existing_deg_ev = [e for e in cand["field_evidence"] if e.get("field_path") == "eligibility.degrees"]
    if not existing_deg_ev:
        for e in base_ev:
            entry = deepcopy(e)
            entry["field_path"] = "eligibility.degrees"
            entry.setdefault("source", sid)
            entry.setdefault("revision_id", rev_id)
            cand["field_evidence"].append(entry)

    checked = verify_candidate(cand, in_memory_blocks=None)
    if checked.get("verification", {}).get("errors"):
        return False, []
    candidate.clear()
    candidate.update(cand)
    return True, found


def recover_degrees_from_blocks(candidate: dict, blocks: list[dict]) -> tuple[bool, list[str]]:
    """Run upgraded discover_identity on in-memory blocks for an allowed short_excerpt candidate."""
    if not blocks:
        return False, []
    cat = candidate.get("category") or ""
    audience = "living" if cat.startswith("living_") else "ai" if cat == "research_tools" else None
    claim = discover_identity(blocks, audience)
    if not claim or claim.get("kind") == "program_descriptor":
        return False, []
    degrees = claim.get("degrees") or []
    units = claim.get("units") or []
    if not _blocks_support_degrees(blocks, degrees, units):
        return False, []

    meta = candidate.get("source_metadata") or {}
    sid = meta.get("source_id")
    rev_id = meta.get("revision_id")
    ev_mode = meta.get("evidence_mode", "short_excerpt")
    cand = deepcopy(candidate)

    def add_evidence(path: str, src_units: list[dict]) -> list[dict]:
        for blk in src_units:
            cand["field_evidence"].append(
                make_field_evidence(path, sid, rev_id, blk, ev_mode)
            )
        return [{"source": sid, "locator": b["locator"]} for b in src_units]

    if (cand.get("eligibility") or {}).get("identity", {}).get("text") == PLACEHOLDER:
        cand["field_evidence"] = [
            e for e in cand.get("field_evidence", []) if e.get("field_path") != "eligibility.identity"
        ]
        cand["eligibility"]["identity"] = {
            "text": claim["text"],
            "claim_kind": claim["kind"],
            "refs": add_evidence("eligibility.identity", units),
        }

    cand["field_evidence"] = [
        e for e in cand.get("field_evidence", []) if e.get("field_path") != "eligibility.degrees"
    ]
    cand["eligibility"]["degrees"] = degrees
    add_evidence("eligibility.degrees", units)

    checked = verify_candidate(cand, in_memory_blocks=None)
    if checked.get("verification", {}).get("errors"):
        return False, []
    candidate.clear()
    candidate.update(cand)
    return True, degrees


def _cand_excerpt_chars(cand: dict) -> int:
    ev_len = sum(len(e.get("excerpt") or "") for e in (cand.get("field_evidence") or []))
    au_len = sum(len(a.get("quote") or "") for a in (cand.get("verification") or {}).get("audit_findings", []))
    return ev_len + au_len


def enforce_excerpt_budgets(bundle: dict, touched_cids: set[str] | None = None) -> set[str]:
    """Enforce the 120-character shared quote budget per (source_id, revision_id)."""
    touched = set(touched_cids or ())
    by_rev: dict[tuple[str | None, str | None], list[dict]] = {}
    for cand in bundle.get("candidates") or []:
        meta = cand.get("source_metadata") or {}
        by_rev.setdefault((meta.get("source_id"), meta.get("revision_id")), []).append(cand)

    trimmed: set[str] = set()
    for _rev_key, group in by_rev.items():
        total = sum(_cand_excerpt_chars(c) for c in group)
        if total <= 120:
            continue
        remaining = 120
        # Keep non-touched candidates untouched first when budget allows; trim touched ones if needed.
        ordered = sorted(group, key=lambda c: c.get("candidate_id") in touched)
        for cand in ordered:
            before = json.dumps(cand, sort_keys=True, ensure_ascii=False)
            remaining = limit_evidence_excerpts(cand, max(0, remaining))
            after = json.dumps(cand, sort_keys=True, ensure_ascii=False)
            if after != before:
                trimmed.add(cand["candidate_id"])
    return trimmed


def sync_candidate_fingerprints(
    bundle: dict,
    observations: dict,
    index_data: dict,
    updated_cids: set[str],
    *,
    previous_urls: dict[str, str],
) -> tuple[int, list[str]]:
    """Sync temporal-observations candidate_sha256 for updated records (preserving rules) and chain index sha."""
    records = observations.get("records") or {}
    synced = 0
    for cand in bundle.get("candidates") or []:
        cid = cand.get("candidate_id")
        if cid not in updated_cids or cid not in records:
            continue
        rec = records[cid]
        if rec.get("url") == previous_urls.get(cid) and rec.get("url") == (cand.get("source_metadata") or {}).get("url"):
            rec["candidate_sha256"] = candidate_fingerprint(cand)
            synced += 1
    errors = validate_temporal_snapshot(bundle, observations)
    index_data["candidate_sha256"] = hashlib.sha256(
        json.dumps(bundle, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return synced, errors


def _degree_priority_key(cand: dict) -> tuple[int, str]:
    title = cand.get("title") or ""
    has_hint = bool(degree_terms(title))
    return (0 if has_hint else 1, cand.get("candidate_id") or "")


def run_backfill(
    *,
    root: Path = ROOT,
    offline: bool = True,
    live: bool = False,
    max_sources: int = 80,
    max_requests: int = 120,
    fetcher: Fetcher | None = None,
    write: bool = True,
) -> dict:
    bundle_path = root / "data/candidates/source-review.json"
    cfg_path = root / "data/scan-sources.json"
    obs_path = root / "data/temporal-observations.json"
    idx_path = root / "data/source-chain-index.json"

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    obs = json.loads(obs_path.read_text(encoding="utf-8"))
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    profiles = {s["id"]: s for s in cfg["sources"]}
    hand_ids = known_hand_authored() if root.resolve() == ROOT.resolve() else set()

    previous_urls = {
        c["candidate_id"]: (c.get("source_metadata") or {}).get("url")
        for c in bundle.get("candidates") or []
    }
    before_empty = sum(1 for c in bundle["candidates"] if not ((c.get("eligibility") or {}).get("degrees") or []))

    offline_updated: list[str] = []
    if offline:
        for cand in bundle["candidates"]:
            ok, _ = recover_degrees_offline(cand, hand_ids=hand_ids)
            if ok:
                offline_updated.append(cand["candidate_id"])

    live_updated: list[str] = []
    live_attempted = 0
    live_blocked = 0
    live_errors: dict[str, int] = {}
    used_requests = 0

    if live:
        cfg_copy = deepcopy(cfg)
        cfg_copy["max_requests"] = max(1, int(max_requests))
        active_fetcher = fetcher or Fetcher(cfg_copy)
        eligible = []
        for cand in bundle["candidates"]:
            if cand.get("candidate_id") in hand_ids:
                continue
            if (cand.get("eligibility") or {}).get("degrees"):
                continue
            sid = (cand.get("source_metadata") or {}).get("source_id")
            prof = profiles.get(sid) if sid else None
            if not prof or not prof.get("enabled", True) or not source_allowed(cand, prof):
                live_blocked += 1
                continue
            eligible.append(cand)

        eligible.sort(key=_degree_priority_key)
        block_cache: dict[str, list[dict]] = {}

        for cand in eligible[: max(0, int(max_sources))]:
            if active_fetcher.count >= cfg_copy["max_requests"]:
                break
            meta = cand.get("source_metadata") or {}
            sid = meta.get("source_id")
            prof = profiles[sid]
            url = meta.get("url")
            live_attempted += 1
            if url in block_cache:
                blocks = block_cache[url]
            else:
                try:
                    resp = active_fetcher.get(url, {}, 2 * 1024 * 1024)
                    if resp.get("status") != 200:
                        k = f"http_{resp.get('status')}"
                        live_errors[k] = live_errors.get(k, 0) + 1
                        continue
                    ct = (resp.get("headers") or {}).get("content-type", "").lower()
                    is_pdf = (
                        prof.get("format") == "pdf"
                        or "application/pdf" in ct
                        or (resp.get("body") or b"").lstrip()[:5] == b"%PDF-"
                        or url.lower().split("?")[0].endswith(".pdf")
                    )
                    if is_pdf:
                        blocks = pdf_document(resp["body"])
                    else:
                        blocks, _ = html_document(resp["body"], prof, resp["url"], cfg_copy["allowed_hosts"])
                    block_cache[url] = blocks
                except ScanError as err:
                    k = str(err)
                    live_errors[k] = live_errors.get(k, 0) + 1
                    continue
                except Exception as err:
                    k = type(err).__name__
                    live_errors[k] = live_errors.get(k, 0) + 1
                    continue
            ok, _ = recover_degrees_from_blocks(cand, blocks)
            if ok:
                live_updated.append(cand["candidate_id"])
        used_requests = active_fetcher.count

    updated_cids = set(offline_updated) | set(live_updated)
    trimmed_cids = enforce_excerpt_budgets(bundle, touched_cids=updated_cids)
    changed_cids = updated_cids | trimmed_cids
    synced_obs = 0
    val_errors: list[str] = []
    if changed_cids:
        synced_obs, val_errors = sync_candidate_fingerprints(
            bundle, obs, idx, changed_cids, previous_urls=previous_urls
        )
        if val_errors:
            raise ValueError(f"temporal_sync_invalid:{val_errors}")
        if write:
            bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            obs_path.write_text(json.dumps(obs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            idx_path.write_text(json.dumps(idx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    after_empty = sum(1 for c in bundle["candidates"] if not ((c.get("eligibility") or {}).get("degrees") or []))
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "before_empty": before_empty,
        "after_empty": after_empty,
        "offline_updated": len(offline_updated),
        "live_attempted": live_attempted,
        "live_updated": len(live_updated),
        "live_blocked": live_blocked,
        "http_requests": used_requests,
        "synced_temporal_records": synced_obs,
        "live_errors": live_errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--max-sources", type=int, default=80)
    parser.add_argument("--max-requests", type=int, default=120)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.offline and not args.live:
        args.offline = True
    summary = run_backfill(
        offline=args.offline,
        live=args.live,
        max_sources=args.max_sources,
        max_requests=args.max_requests,
        write=not args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
