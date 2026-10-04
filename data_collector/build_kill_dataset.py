"""Build an offline CSV of kill context and subsequent gold change."""
import argparse
import csv
import logging
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_collector.common import DATA, QUEUE, cached_payload, read_json, write_json

FIELDS = [
    "match_id", "event_id", "game_version", "game_start_timestamp", "queue_id",
    "source_tiers", "source_observed_at", "timestamp_ms", "minute", "x", "y",
    "killer_team_id", "killer_champion", "victim_champion", "killer_role", "victim_role",
    "assists_count", "gold_advantage_before", "killer_level_before", "victim_level_before",
    "team_level_advantage_before", "tower_advantage_before", "epic_monster_advantage_before",
    "net_kills_previous_60s", "before_timestamp_ms", "before_age_ms",
    "after_timestamp_ms", "after_delay_ms", "requested_horizon_ms", "actual_window_ms",
    "gold_advantage_after", "target_gold_change",
]


def gold_advantage(frame, participants, team):
    values = frame["participantFrames"]
    total = 0
    for pid, participant in participants.items():
        gold = values[str(pid)]["totalGold"]
        total += gold if participant["teamId"] == team else -gold
    return total


def extract_kills(match, timeline, sources=(), horizon_ms=120000, max_gap_ms=60000, stats=None):
    stats = stats if stats is not None else Counter()
    info = match["info"]
    if info["queueId"] != QUEUE:
        stats["wrong_queue_matches"] += 1
        return []
    participants = {p["participantId"]: p for p in info["participants"]}
    if len(participants) != 10 or Counter(p["teamId"] for p in participants.values()) != {100: 5, 200: 5}:
        raise ValueError("Se necesitan diez participantes de dos equipos")
    frames = sorted(timeline["info"]["frames"], key=lambda f: f["timestamp"])
    events = sorted(
        [(frame_index, event_index, event) for frame_index, frame in enumerate(frames)
         for event_index, event in enumerate(frame.get("events", []))],
        key=lambda item: item[2]["timestamp"],
    )
    rows = []
    for frame_index, event_index, event in events:
        if event["type"] != "CHAMPION_KILL":
            continue
        stats["kills_seen"] += 1
        killer = participants.get(event.get("killerId"))
        victim = participants.get(event.get("victimId"))
        if not killer or not victim or killer["teamId"] == victim["teamId"]:
            stats["non_player_or_invalid_kills"] += 1
            continue
        timestamp = event["timestamp"]
        before = next((f for f in reversed(frames) if f["timestamp"] < timestamp), None)
        after = next((f for f in frames if f["timestamp"] >= timestamp + horizon_ms), None)
        if before is None or after is None:
            stats["missing_window"] += 1
            continue
        if timestamp - before["timestamp"] > max_gap_ms or after["timestamp"] - timestamp - horizon_ms > max_gap_ms:
            stats["stale_frames"] += 1
            continue
        try:
            position = event["position"]
            team = killer["teamId"]
            prior = before["participantFrames"]
            gold_before = gold_advantage(before, participants, team)
            gold_after = gold_advantage(after, participants, team)
            levels = {pid: prior[str(pid)]["level"] for pid in participants}
            level_advantage = (
                sum(levels[pid] for pid, p in participants.items() if p["teamId"] == team)
                - sum(levels[pid] for pid, p in participants.items() if p["teamId"] != team)
            ) / 5
            towers = monsters = recent_kills = 0
            for _, _, previous in events:
                if previous["timestamp"] >= timestamp:
                    break
                kind = previous["type"]
                if kind == "BUILDING_KILL" and previous.get("buildingType") == "TOWER_BUILDING":
                    # teamId identifies the owner of the destroyed building.
                    owner = previous.get("teamId")
                    if owner in (100, 200):
                        towers += -1 if owner == team else 1
                elif kind == "ELITE_MONSTER_KILL":
                    owner = previous.get("killerTeamId")
                    if owner not in (100, 200):
                        owner = participants.get(previous.get("killerId"), {}).get("teamId")
                    if owner in (100, 200):
                        monsters += 1 if owner == team else -1
                elif kind == "CHAMPION_KILL" and previous["timestamp"] >= timestamp - 60000:
                    owner = participants.get(previous.get("killerId"), {}).get("teamId")
                    if owner in (100, 200):
                        recent_kills += 1 if owner == team else -1
            row = {
                "match_id": match["metadata"]["matchId"],
                "event_id": f"{match['metadata']['matchId']}:{frame_index}:{event_index}",
                "game_version": info.get("gameVersion", ""),
                "game_start_timestamp": info.get("gameStartTimestamp", ""),
                "queue_id": info["queueId"],
                "source_tiers": "|".join(sorted({s["tier"] for s in sources if s.get("tier")})),
                "source_observed_at": "|".join(sorted({s["observed_at"] for s in sources if s.get("observed_at")})),
                "timestamp_ms": timestamp, "minute": timestamp / 60000,
                "x": position["x"], "y": position["y"],
                "killer_team_id": team,
                "killer_champion": killer["championId"], "victim_champion": victim["championId"],
                "killer_role": killer.get("teamPosition", ""), "victim_role": victim.get("teamPosition", ""),
                "assists_count": len(event.get("assistingParticipantIds", [])),
                "gold_advantage_before": gold_before,
                "killer_level_before": levels[event["killerId"]],
                "victim_level_before": levels[event["victimId"]],
                "team_level_advantage_before": level_advantage,
                "tower_advantage_before": towers, "epic_monster_advantage_before": monsters,
                "net_kills_previous_60s": recent_kills,
                "before_timestamp_ms": before["timestamp"],
                "before_age_ms": timestamp - before["timestamp"],
                "after_timestamp_ms": after["timestamp"],
                "after_delay_ms": after["timestamp"] - timestamp - horizon_ms,
                "requested_horizon_ms": horizon_ms,
                "actual_window_ms": after["timestamp"] - before["timestamp"],
                "gold_advantage_after": gold_after,
                "target_gold_change": gold_after - gold_before,
            }
        except (KeyError, TypeError):
            stats["incomplete_context"] += 1
            continue
        rows.append(row)
        stats["rows_written"] += 1
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--horizon-seconds", type=int, default=120)
    parser.add_argument("--max-frame-gap-seconds", type=int, default=60)
    args = parser.parse_args()
    if args.horizon_seconds <= 0 or args.max_frame_gap_seconds <= 0:
        parser.error("Los intervalos deben ser positivos")
    manifest_path = args.data_dir / "manifest.json"
    manifest = read_json(manifest_path) if manifest_path.exists() else {}
    output = args.data_dir / "processed"
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / f"kills_{args.horizon_seconds}s.csv"
    temporary = csv_path.with_suffix(".csv.tmp")
    stats = Counter()
    with temporary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for path in sorted((args.data_dir / "raw_matches").glob("*.json")):
            match_id = path.stem
            match = cached_payload(path, match_id)
            timeline = cached_payload(args.data_dir / "raw_timelines" / path.name, match_id, True)
            if match is None or timeline is None:
                stats["missing_or_invalid_matches"] += 1
                continue
            try:
                rows = extract_kills(
                    match, timeline, manifest.get(match_id, {}).get("sources", []),
                    args.horizon_seconds * 1000, args.max_frame_gap_seconds * 1000, stats,
                )
                writer.writerows(rows)
                stats["matches_processed"] += 1
            except (KeyError, TypeError, ValueError) as error:
                stats["malformed_matches"] += 1
                logging.warning("%s: estructura inválida (%s)", match_id, type(error).__name__)
    temporary.replace(csv_path)
    write_json(output / f"quality_{args.horizon_seconds}s.json", dict(stats))
    logging.info("%s: %s filas; calidad: %s", csv_path, stats["rows_written"], dict(stats))
    if not stats["rows_written"]:
        raise SystemExit("No se generaron kills válidas; revisa los datos y el informe de calidad")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
