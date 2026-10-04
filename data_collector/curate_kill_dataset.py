"""Select training features and audit metadata without changing the source CSV."""
import argparse
import csv
import hashlib
import math
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_collector.common import DATA, write_json

TIERS = set("IRON BRONZE SILVER GOLD PLATINUM EMERALD DIAMOND MASTER GRANDMASTER CHALLENGER".split())
FEATURES = ["x", "y", "minute", "elo_proxy"]
TARGET = "target_gold_change"
METADATA = [
    "match_id", "event_id", "game_start_timestamp", "game_version",
    "source_tiers", "source_observed_at", "killer_team_id",
    "timestamp_ms", "before_timestamp_ms", "before_age_ms", "after_timestamp_ms",
    "after_delay_ms", "requested_horizon_ms", "actual_window_ms",
]
FIELDS = FEATURES + [TARGET] + METADATA
NUMBERS = [
    "x", "y", "minute", TARGET, "queue_id", "game_start_timestamp", "killer_team_id",
    "timestamp_ms", "before_timestamp_ms", "before_age_ms", "after_timestamp_ms",
    "after_delay_ms", "requested_horizon_ms", "actual_window_ms",
    "gold_advantage_before", "gold_advantage_after",
]
REQUIRED = set(METADATA + NUMBERS)


def validate(row, horizon_ms, gap_ms):
    if not row.get("match_id") or not row.get("event_id") or not row.get("game_version"):
        return "missing_metadata"
    try:
        n = {key: float(row[key]) for key in NUMBERS}
    except (ValueError, TypeError, KeyError):
        return "invalid_number"
    if not all(math.isfinite(value) for value in n.values()):
        return "non_finite_number"
    if n["queue_id"] != 420 or n["killer_team_id"] not in (100, 200):
        return "invalid_queue_or_team"
    if n["x"] < 0 or n["y"] < 0 or n["minute"] < 0 or n["game_start_timestamp"] <= 0:
        return "invalid_position_or_time"
    close = lambda a, b: math.isclose(a, b, rel_tol=0, abs_tol=0.001)
    if not close(n["minute"], n["timestamp_ms"] / 60000):
        return "inconsistent_minute"
    before, event, after = (n[k] for k in ("before_timestamp_ms", "timestamp_ms", "after_timestamp_ms"))
    if n["requested_horizon_ms"] != horizon_ms:
        return "wrong_horizon"
    if not (0 <= before < event and after >= event + horizon_ms):
        return "invalid_window"
    if not (0 < event - before <= gap_ms and 0 <= after - event - horizon_ms <= gap_ms):
        return "stale_frames"
    if not all((
        close(n["before_age_ms"], event - before),
        close(n["after_delay_ms"], after - event - horizon_ms),
        close(n["actual_window_ms"], after - before),
    )):
        return "inconsistent_window"
    if not close(n[TARGET], n["gold_advantage_after"] - n["gold_advantage_before"]):
        return "inconsistent_target"
    return None


def curate(input_path, output_dir, horizon_seconds=120, max_gap_seconds=60):
    input_path, output_dir = Path(input_path), Path(output_dir)
    if horizon_seconds <= 0 or max_gap_seconds <= 0:
        raise ValueError("Time intervals must be positive")
    with input_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = REQUIRED - set(reader.fieldnames or [])
        if missing:
            raise ValueError("Missing columns: " + ", ".join(sorted(missing)))
        rows = list(reader)
    # Aggregate provenance across the match, never assign a different tier per kill.
    match_tiers = defaultdict(set)
    events = defaultdict(set)
    for row in rows:
        match_tiers[row["match_id"]].update(t.strip().upper() for t in row["source_tiers"].split("|") if t.strip())
        events[row["event_id"]].add(tuple(sorted(row.items())))
    rejected, seen = Counter(), set()
    all_rows, elo_rows = [], []
    for row in rows:
        if len(events[row["event_id"]]) > 1:
            rejected["conflicting_event_id"] += 1
            continue
        if row["event_id"] in seen:
            rejected["duplicate_event"] += 1
            continue
        seen.add(row["event_id"])
        reason = validate(row, horizon_seconds * 1000, max_gap_seconds * 1000)
        if reason:
            rejected[reason] += 1
            continue
        tiers = match_tiers[row["match_id"]]
        proxy = next(iter(tiers)) if len(tiers) == 1 and tiers <= TIERS else ""
        curated = {key: row[key] for key in FIELDS if key != "elo_proxy"}
        curated["elo_proxy"] = proxy
        all_rows.append(curated)
        if proxy:
            elo_rows.append(curated)
    output_dir.mkdir(parents=True, exist_ok=True)
    names = {
        f"training_kills_{horizon_seconds}s.csv": (elo_rows, FIELDS),
        f"training_kills_all_elos_{horizon_seconds}s.csv": (all_rows, [k for k in FIELDS if k != "elo_proxy"]),
    }
    if input_path.resolve() in {(output_dir / name).resolve() for name in names}:
        raise ValueError("The source file cannot be an output")
    for name, (selected, fields) in names.items():
        path = output_dir / name
        temporary = path.with_suffix(".csv.tmp")
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(selected)
        temporary.replace(path)
    report = {
        "schema_version": 1,
        "source": str(input_path.resolve()),
        "source_sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
        "input_rows": len(rows), "valid_all_elos_rows": len(all_rows),
        "training_with_elo_rows": len(elo_rows),
        "excluded_from_elo_only": len(all_rows) - len(elo_rows),
        "rejected_rows_by_reason": dict(rejected),
        "all_elos_matches": len({r["match_id"] for r in all_rows}),
        "elo_matches": len({r["match_id"] for r in elo_rows}),
        "rows_by_elo_proxy": dict(Counter(r["elo_proxy"] for r in elo_rows)),
        "matches_by_elo_proxy": {
            tier: len({r["match_id"] for r in elo_rows if r["elo_proxy"] == tier})
            for tier in sorted({r["elo_proxy"] for r in elo_rows})
        },
        "features_with_elo": FEATURES,
        "features_all_elos": ["x", "y", "minute"],
        "target": TARGET, "metadata_not_features": METADATA,
        "horizon_seconds": horizon_seconds, "max_frame_gap_seconds": max_gap_seconds,
        "notes": [
            "elo_proxy is the unique observed sampling tier, not historical match MMR.",
            "All-elos data retain ambiguous/unknown sampling tiers once per event.",
            "Minute is continuous. No minute bins or spatial cells are applied.",
            "Gold change is observational and measured over the recorded actual window.",
            "No target clipping, balancing, scaling, or train/test split is applied.",
            "Split by complete match_id and reserve recent matches for evaluation.",
            "Coordinates are kept in original map orientation; team side is metadata only.",
        ],
    }
    write_json(output_dir / f"training_quality_{horizon_seconds}s.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--horizon-seconds", type=int, default=120)
    parser.add_argument("--max-frame-gap-seconds", type=int, default=60)
    args = parser.parse_args()
    output_dir = args.data_dir / "processed"
    source = args.input or output_dir / f"kills_{args.horizon_seconds}s.csv"
    report = curate(source, output_dir, args.horizon_seconds, args.max_frame_gap_seconds)
    print(f"With elo: {report['training_with_elo_rows']} rows; all elos: {report['valid_all_elos_rows']} rows")
    print(f"Output: {output_dir}")
    if not report["valid_all_elos_rows"]:
        raise SystemExit("No valid rows; inspect the quality report")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
