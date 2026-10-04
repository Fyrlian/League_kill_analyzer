"""Discover Solo/Duo matches and retain the provenance of every sample."""
import argparse
import logging
import random
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_collector.common import DATA, MATCH_ID, QUEUE, RiotError, configured_client, read_json, write_json

TIERS = ("IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND",
         "MASTER", "GRANDMASTER", "CHALLENGER")


def get_players(client, platform, tier, division, pages):
    if tier in ("MASTER", "GRANDMASTER", "CHALLENGER"):
        data = client.get(platform, f"/lol/league/v4/{tier.lower()}leagues/by-queue/RANKED_SOLO_5x5")
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ValueError("Respuesta de liga inválida")
        return entries
    players = []
    for page in range(1, pages + 1):
        entries = client.get(platform, f"/lol/league/v4/entries/RANKED_SOLO_5x5/{tier}/{division}",
                             {"page": page})
        if not isinstance(entries, list):
            raise ValueError("Respuesta de liga inválida")
        players.extend(entries)
        if not entries:
            break
    return players


def get_matches(client, routing, puuid, count, start_time=None, end_time=None):
    params = {"queue": QUEUE, "count": count}
    if start_time is not None:
        params["startTime"] = start_time
    if end_time is not None:
        params["endTime"] = end_time
    data = client.get(routing, f"/lol/match/v5/matches/by-puuid/{puuid}/ids", params)
    if not isinstance(data, list) or not all(isinstance(m, str) and MATCH_ID.fullmatch(m) for m in data):
        raise ValueError("Respuesta de IDs inválida; no se guardará")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tiers", nargs="+", choices=TIERS, default=["MASTER"])
    parser.add_argument("--division", choices=["I", "II", "III", "IV"], default="I")
    parser.add_argument("--pages", type=int, default=1)
    parser.add_argument("--players-per-tier", type=int, default=20)
    parser.add_argument("--matches-per-player", type=int, choices=range(1, 101), default=20)
    parser.add_argument("--start-time", type=int, help="Unix timestamp, segundos")
    parser.add_argument("--end-time", type=int, help="Unix timestamp, segundos")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    args = parser.parse_args()
    if args.pages < 1 or args.players_per_tier < 1:
        parser.error("pages y players-per-tier deben ser positivos")
    if args.start_time is not None and args.end_time is not None and args.start_time >= args.end_time:
        parser.error("start-time debe ser anterior a end-time")
    client, platform, routing = configured_client()
    manifest_path = args.data_dir / "manifest.json"
    manifest = read_json(manifest_path) if manifest_path.exists() else {}
    rng = random.Random(args.seed)
    failures = 0
    iters = 0
    for tier in args.tiers:
        observed = datetime.now(timezone.utc).isoformat()
        players = get_players(client, platform, tier, args.division, args.pages)
        rng.shuffle(players)
        for player in players[:args.players_per_tier]:
            try:
                puuid = player.get("puuid")
                if not puuid:
                    raise ValueError("Entrada de liga sin PUUID")
                ids = get_matches(client, routing, puuid, args.matches_per_player,
                                  args.start_time, args.end_time)
                for match_id in ids:
                    record = manifest.setdefault(match_id, {"routing": routing, "sources": []})
                    source = {"puuid": puuid, "tier": tier, "division": player.get("rank"),
                              "observed_at": observed, "platform": platform}
                    if source not in record["sources"]:
                        record["sources"].append(source)
                write_json(manifest_path, manifest)
                iters = iters + 1
                logging.info("%s: %s partidas descubiertas; %s únicas %s iterations", tier, len(ids), len(manifest), iters)
            except RiotError as error:
                if error.status in (400, 401, 403):
                    raise
                failures += 1
                logging.error("%s: %s", tier, error)
            except ValueError as error:
                failures += 1
                logging.error("%s: %s", tier, error)
    if failures:
        raise SystemExit(f"{failures} jugadores pendientes; consulta los errores anteriores")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        main()
    except (RiotError, ValueError) as error:
        raise SystemExit(str(error)) from None
