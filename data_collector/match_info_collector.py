"""Download and resume match summaries and timelines."""
import argparse
import logging
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_collector.common import (
    DATA, MATCH_ID, QUEUE, ROOT, RiotError, cached_payload, configured_client,
    read_json, valid_payload, write_json,
)


def download(client, routing, match_id, path, timeline=False):
    cached = cached_payload(path, match_id, timeline)
    if cached is not None:
        return cached
    suffix = "/timeline" if timeline else ""
    data = client.get(routing, f"/lol/match/v5/matches/{match_id}{suffix}")
    if not valid_payload(data, match_id, timeline):
        raise ValueError("Respuesta de partida/timeline inválida")
    write_json(path, data)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--matches-file", type=Path, help="Importar un matches.txt antiguo")
    parser.add_argument("--limit", type=int, default=100, help="Máximo de partidas pendientes por ejecución")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("limit debe ser positivo")
    client, _, routing = configured_client()
    manifest_path = args.data_dir / "manifest.json"
    manifest = read_json(manifest_path) if manifest_path.exists() else {}
    legacy_paths = [args.matches_file] if args.matches_file else [ROOT / "matches.txt", ROOT / "data_collector" / "matches.txt"]
    for path in legacy_paths:
        if path.exists():
            for match_id in path.read_text(encoding="utf-8").splitlines():
                match_id = match_id.strip()
                if MATCH_ID.fullmatch(match_id):
                    manifest.setdefault(match_id, {"routing": routing, "sources": []})
    if not manifest:
        raise SystemExit("No hay partidas. Ejecuta primero match_collector.py")
    write_json(manifest_path, manifest)
    errors_path = args.data_dir / "download_errors.json"
    errors = read_json(errors_path) if errors_path.exists() else {}
    attempted = 0
    for match_id, record in manifest.items():
        if not MATCH_ID.fullmatch(match_id):
            raise ValueError("El manifiesto contiene un ID inválido")
        summary_path = args.data_dir / "raw_matches" / f"{match_id}.json"
        timeline_path = args.data_dir / "raw_timelines" / f"{match_id}.json"
        summary = cached_payload(summary_path, match_id)
        if summary and (summary["info"]["queueId"] != QUEUE or cached_payload(timeline_path, match_id, True)):
            if match_id in errors:
                errors.pop(match_id)
                write_json(errors_path, errors)
            continue
        if attempted >= args.limit:
            break
        attempted += 1
        try:
            summary = download(client, record.get("routing", routing), match_id, summary_path)
            if summary["info"]["queueId"] == QUEUE:
                download(client, record.get("routing", routing), match_id, timeline_path, True)
            else:
                logging.info("%s: descartada cola %s", match_id, summary["info"]["queueId"])
            errors.pop(match_id, None)
            logging.info("%s: procesada", match_id)
        except (RiotError, ValueError) as error:
            errors[match_id] = {"error": str(error), "observed_at": datetime.now(timezone.utc).isoformat()}
            logging.error("%s: %s", match_id, error)
            if isinstance(error, RiotError) and error.status in (400, 401, 403):
                write_json(errors_path, errors)
                raise
        write_json(errors_path, errors)
    if errors:
        raise SystemExit(f"{len(errors)} partidas con errores registrados en {errors_path}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        main()
    except (RiotError, ValueError) as error:
        raise SystemExit(str(error)) from None
