"""Sync already-observed, 64-hex hash-verified parent -> attachment chains (0 HTTP)."""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.scan_sources import digest
from scripts.source_chains import VERSION, validate

HEX64 = re.compile(r"^[a-f0-9]{64}$")
VALID_FORMATS = {"html", "pdf", "unknown"}


def _is_hex64(value):
    return isinstance(value, str) and bool(HEX64.fullmatch(value))


def _guess_format(url, declared=None):
    if declared in VALID_FORMATS and declared != "unknown":
        return declared
    if url.lower().split("?", 1)[0].endswith(".pdf"):
        return "pdf"
    return declared if declared in VALID_FORMATS else "html"


def build_observed_attachment_bundle(observations, candidates_bundle):
    """Build a deterministic, 0-HTTP source-chain-1 bundle from hash-verified temporal observations."""
    by_id = {c["candidate_id"]: c for c in candidates_bundle.get("candidates", [])}
    records = observations.get("records", {})
    docs = {}
    relations_by_key = {}
    observed_times = []

    for cid in sorted(records):
        cand = by_id.get(cid)
        if not cand:
            continue
        record = records[cid]
        meta = cand.get("source_metadata", {})
        evidence_mode = meta.get("evidence_mode")
        if evidence_mode not in ("hash_only", "short_excerpt"):
            continue
        observed_at = record.get("observed_at")
        if not isinstance(observed_at, str) or not observed_at:
            continue
        parent_rev = meta.get("revision_id")
        if not _is_hex64(parent_rev):
            continue

        cycle_info = cand.get("cycle") or {}
        cycle = str(cycle_info.get("label") or cycle_info.get("kind") or "current")
        program_key = cand["program_key"]

        for entry in record.get("documents", []):
            child_url = entry.get("url")
            parent_url = entry.get("parent_url")
            child_rev = entry.get("revision_id")
            child_raw = entry.get("raw_sha256")
            parent_raw = entry.get("parent_raw_sha256")
            if not child_url or not parent_url or child_url == parent_url:
                continue
            if not (_is_hex64(child_rev) and _is_hex64(child_raw) and _is_hex64(parent_raw)):
                continue

            observed_times.append(observed_at)
            parent_id = "doc-" + digest(parent_url)[:24]
            child_id = "doc-" + digest(child_url)[:24]

            p_doc = docs.setdefault(
                parent_id,
                {
                    "id": parent_id,
                    "url": parent_url,
                    "format": _guess_format(parent_url),
                    "revision_id": parent_rev,
                    "raw_sha256": parent_raw,
                    "observed_at": observed_at,
                    "status": "candidate_snapshot",
                    "evidence_mode": evidence_mode,
                    "candidate_ids": [],
                    "events": [],
                    "links": [],
                },
            )
            if cid not in p_doc["candidate_ids"]:
                p_doc["candidate_ids"].append(cid)
            if evidence_mode == "hash_only":
                p_doc["evidence_mode"] = "hash_only"
            if not any(l["url"] == child_url and l["role"] == "attachment" for l in p_doc["links"]):
                p_doc["links"].append({"url": child_url, "role": "attachment"})

            c_doc = docs.get(child_id)
            if c_doc is None:
                docs[child_id] = {
                    "id": child_id,
                    "url": child_url,
                    "format": _guess_format(child_url, entry.get("format")),
                    "revision_id": child_rev,
                    "raw_sha256": child_raw,
                    "observed_at": observed_at,
                    "status": "changed",
                    "role": "attachment",
                    "evidence_mode": evidence_mode,
                    "candidate_ids": [cid],
                    "events": [],
                    "links": [],
                }
            else:
                if c_doc["status"] == "candidate_snapshot":
                    c_doc["status"] = "changed"
                    c_doc["role"] = "attachment"
                    c_doc["format"] = _guess_format(child_url, entry.get("format"))
                    c_doc["revision_id"] = child_rev
                    c_doc["raw_sha256"] = child_raw
                if cid not in c_doc["candidate_ids"]:
                    c_doc["candidate_ids"].append(cid)
                if evidence_mode == "hash_only":
                    c_doc["evidence_mode"] = "hash_only"

            rel = {
                "from": parent_id,
                "to": child_id,
                "url": child_url,
                "role": "attachment",
                "program_key": program_key,
                "scope": "general",
                "cycle": cycle,
            }
            rel_key = (parent_id, child_id, child_url, "attachment", program_key, "general", cycle)
            relations_by_key[rel_key] = rel

    for d in docs.values():
        d["candidate_ids"].sort()
        d["links"].sort(key=lambda item: (item["url"], item["role"]))

    generated_at = max(observed_times) if observed_times else str(observations.get("generated_at") or "1970-01-01T00:00:00+00:00")
    bundle = {
        "schema_version": VERSION,
        "generated_at": generated_at,
        "model_calls": 0,
        "official_data_modified": False,
        "documents": [docs[k] for k in sorted(docs)],
        "relations": [relations_by_key[k] for k in sorted(relations_by_key)],
        "scopes": [{"id": "general", "label": "全國／主辦機構"}],
        "candidate_bindings": [],
        "http_requests": 0,
        "reports": [],
    }
    validate(bundle)
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", type=Path, default=ROOT / "data/temporal-observations.json")
    parser.add_argument("--candidates", type=Path, default=ROOT / "data/candidates/source-review.json")
    parser.add_argument("--output", type=Path, default=ROOT / "data/source-chain-batches/batch-observed-attachments.json")
    args = parser.parse_args()

    observations = json.loads(args.observations.read_text(encoding="utf-8"))
    candidates_bundle = json.loads(args.candidates.read_text(encoding="utf-8"))
    bundle = build_observed_attachment_bundle(observations, candidates_bundle)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "documents": len(bundle["documents"]),
        "relations": len(bundle["relations"]),
        "http_requests": 0,
        "model_calls": 0,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
