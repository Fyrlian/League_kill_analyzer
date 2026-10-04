"""Shared configuration, validated storage and a sequential Riot API client."""
import json
import math
import os
import re
import time
from pathlib import Path

import requests
from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
MATCH_ID = re.compile(r"^[A-Z0-9]+_[0-9]+$")
QUEUE = 420


class RiotError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def read_json(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    temporary.replace(path)


def valid_payload(data, match_id, timeline=False):
    if not isinstance(data, dict) or data.get("metadata", {}).get("matchId") != match_id:
        return False
    info = data.get("info", {})
    if timeline:
        frames = info.get("frames")
        return isinstance(frames, list) and bool(frames) and all(
            isinstance(f, dict) and isinstance(f.get("timestamp"), (int, float))
            and isinstance(f.get("participantFrames"), dict)
            and isinstance(f.get("events", []), list) for f in frames
        )
    participants = info.get("participants")
    return isinstance(info.get("queueId"), int) and isinstance(participants, list) and bool(participants)


def cached_payload(path, match_id, timeline=False):
    try:
        data = read_json(path)
        return data if valid_payload(data, match_id, timeline) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


class RiotClient:
    """One sequential client per process. Do not run collectors concurrently."""
    def __init__(self, key, interval=1.5, retries=4, session=None,
                 clock=time.monotonic, sleep=time.sleep):
        if not key:
            raise ValueError("Falta RIOT_API_KEY en data_collector/.env")
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("RIOT_REQUEST_INTERVAL debe ser positivo y finito")
        self.session = session or requests.Session()
        self.session.headers.update({"X-Riot-Token": key})
        self.interval = interval
        self.retries = retries
        self.clock, self.sleep = clock, sleep
        self.next_request = 0.0

    def get(self, host, path, params=None):
        for attempt in range(self.retries + 1):
            self.sleep(max(0, self.next_request - self.clock()))
            self.next_request = self.clock() + self.interval
            try:
                response = self.session.get(
                    f"https://{host}.api.riotgames.com{path}",
                    params=params, timeout=(10, 45),
                )
            except (requests.Timeout, requests.ConnectionError):
                if attempt == self.retries:
                    raise RiotError("Se agotaron los reintentos de conexión") from None
                self.next_request = max(self.next_request, self.clock() + 2 ** attempt)
                continue
            status = response.status_code
            # Use returned limits conservatively across all calls in this process.
            for header in ("X-App-Rate-Limit", "X-Method-Rate-Limit"):
                for pair in response.headers.get(header, "").split(","):
                    try:
                        count, window = map(float, pair.split(":"))
                        if count > 0 and window > 0:
                            self.interval = max(self.interval, window / count * 1.05)
                    except ValueError:
                        pass
            self.next_request = max(self.next_request, self.clock() + self.interval)
            if status == 429 or 500 <= status < 600:
                delay = 2 ** attempt
                if status == 429:
                    try:
                        delay = float(response.headers.get("Retry-After", "120"))
                        if not math.isfinite(delay) or delay < 0:
                            delay = 120
                    except ValueError:
                        delay = 120
                self.next_request = max(self.next_request, self.clock() + delay)
                if attempt < self.retries:
                    continue
            if status in (401, 403):
                raise RiotError(
                    f"Riot rechaz? la autenticaci?n/autorizaci?n (HTTP {status}). "
                    "Revisa RIOT_API_KEY en data_collector/.env y su vigencia "
                    "en https://developer.riotgames.com/.", status,
                )
            if status != 200:
                raise RiotError(f"Riot respondió HTTP {status}", status)
            try:
                return response.json()
            except ValueError:
                raise RiotError("Riot devolvió un JSON inválido") from None


def configured_client():
    env_path = ROOT / "data_collector" / ".env"
    file_values = dotenv_values(env_path, encoding="utf-8-sig", interpolate=False)
    load_dotenv(env_path, encoding="utf-8-sig")
    # An explicit project key takes precedence over a stale inherited key.
    # An empty project key is an error, not permission to use another credential.
    key = file_values.get("RIOT_API_KEY") if "RIOT_API_KEY" in file_values else os.getenv("RIOT_API_KEY")
    return (
        RiotClient(key, float(os.getenv("RIOT_REQUEST_INTERVAL", "1.5"))),
        os.getenv("RIOT_PLATFORM", "euw1"),
        os.getenv("RIOT_ROUTING", "europe"),
    )
