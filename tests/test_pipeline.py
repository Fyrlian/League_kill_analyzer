import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from data_collector.common import RiotClient, RiotError, cached_payload, write_json, configured_client
from data_collector.match_collector import get_matches
from data_collector.match_info_collector import download
from data_collector.build_kill_dataset import extract_kills


def fixture():
    participants = [
        {"participantId": pid, "teamId": 100 if pid <= 5 else 200,
         "championId": pid, "teamPosition": "TOP"} for pid in range(1, 11)
    ]
    match = {"metadata": {"matchId": "EUW1_123"},
             "info": {"queueId": 420, "participants": participants, "gameVersion": "test"}}
    frames = []
    for timestamp in (0, 60000, 120000, 180000, 240000):
        values = {str(pid): {"totalGold": 500, "level": 3} for pid in range(1, 11)}
        if timestamp >= 120000:
            values["1"]["totalGold"] += 300
        frames.append({"timestamp": timestamp, "participantFrames": values, "events": []})
    frames[2]["events"] = [
        {"type": "CHAMPION_KILL", "timestamp": 90000, "killerId": 1, "victimId": 6,
         "position": {"x": 3000, "y": 4000}, "assistingParticipantIds": [2]}
    ]
    return match, {"metadata": {"matchId": "EUW1_123"}, "info": {"frames": frames}}


class ClientTests(unittest.TestCase):
    def client(self, responses, retries=2):
        now = [0.0]
        def sleep(seconds):
            now[0] += seconds
        session = Mock()
        session.get.side_effect = responses
        client = RiotClient("test-only", session=session, clock=lambda: now[0],
                            sleep=sleep, retries=retries)
        return client, session, now

    def response(self, status, data=None, headers=None):
        response = Mock(status_code=status, headers=headers or {})
        response.json.return_value = data
        return response

    def test_retry_after_and_spacing(self):
        client, session, now = self.client([
            self.response(429, headers={"Retry-After": "8"}),
            self.response(200, []), self.response(200, []),
        ])
        client.get("europe", "/test")
        self.assertGreaterEqual(now[0], 8)
        previous = now[0]
        client.get("europe", "/test")
        self.assertGreaterEqual(now[0] - previous, 1.5)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(session.get.call_args.kwargs["timeout"], (10, 45))

    def test_auth_error_is_not_retried(self):
        client, session, _ = self.client([self.response(403)])
        with self.assertRaises(RiotError) as error:
            client.get("europe", "/test")
        self.assertEqual(error.exception.status, 403)
        self.assertEqual(session.get.call_count, 1)

    def test_server_errors_have_bounded_retries(self):
        client, session, _ = self.client([self.response(503)] * 3)
        with self.assertRaises(RiotError):
            client.get("europe", "/test")
        self.assertEqual(session.get.call_count, 3)

    def test_rate_header_increases_spacing(self):
        client, _, now = self.client([
            self.response(200, [], {"X-App-Rate-Limit": "1:10"}),
            self.response(200, []),
        ])
        client.get("europe", "/test")
        client.get("europe", "/test")
        self.assertGreaterEqual(now[0], 10)

    def test_error_object_cannot_become_match_ids(self):
        client = Mock()
        client.get.return_value = {"status": {"status_code": 429}}
        with self.assertRaises(ValueError):
            get_matches(client, "europe", "puuid", 20)
        self.assertEqual(client.get.call_args.args[2]["queue"], 420)


class ConfigurationTests(unittest.TestCase):
    def test_project_key_overrides_inherited_key_and_handles_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data_collector").mkdir()
            (root / "data_collector" / ".env").write_text(
                "RIOT_API_KEY=project-test-key\n", encoding="utf-8-sig",
            )
            with patch("data_collector.common.ROOT", root), patch.dict(
                os.environ, {"RIOT_API_KEY": "inherited-test-key"}, clear=True,
            ):
                client, _, _ = configured_client()
                self.assertEqual(client.session.headers["X-Riot-Token"], "project-test-key")
                self.assertEqual(os.environ["RIOT_API_KEY"], "inherited-test-key")

    def test_environment_key_is_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("data_collector.common.ROOT", Path(directory)), patch.dict(
                os.environ, {"RIOT_API_KEY": "inherited-test-key"}, clear=True,
            ):
                client, _, _ = configured_client()
                self.assertEqual(client.session.headers["X-Riot-Token"], "inherited-test-key")

    def test_empty_project_key_does_not_fall_back_to_stale_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data_collector").mkdir()
            (root / "data_collector" / ".env").write_text("RIOT_API_KEY=\n")
            with patch("data_collector.common.ROOT", root), patch.dict(
                os.environ, {"RIOT_API_KEY": "inherited-test-key"}, clear=True,
            ):
                with self.assertRaises(ValueError):
                    configured_client()


class StorageTests(unittest.TestCase):
    def test_valid_cache_skips_request_corrupt_cache_is_replaced(self):
        match, _ = fixture()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "EUW1_123.json"
            write_json(path, match)
            client = Mock()
            self.assertEqual(download(client, "europe", "EUW1_123", path), match)
            client.get.assert_not_called()
            path.write_text("{broken", encoding="utf-8")
            client.get.return_value = match
            download(client, "europe", "EUW1_123", path)
            self.assertEqual(cached_payload(path, "EUW1_123"), match)

    def test_wrong_match_is_not_saved(self):
        match, _ = fixture()
        client = Mock()
        client.get.return_value = match
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "EUW1_999.json"
            with self.assertRaises(ValueError):
                download(client, "europe", "EUW1_999", path)
            self.assertFalse(path.exists())


class EndToEndTests(unittest.TestCase):
    def test_offline_cli_writes_csv_and_quality_report(self):
        match, timeline = fixture()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / "raw_matches" / "EUW1_123.json", match)
            write_json(root / "raw_timelines" / "EUW1_123.json", timeline)
            script = Path(__file__).resolve().parents[1] / "data_collector" / "build_kill_dataset.py"
            result = subprocess.run(
                [sys.executable, str(script), "--data-dir", str(root)],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "processed" / "quality_120s.json").read_text())
            self.assertEqual(report["rows_written"], 1)
            self.assertIn("target_gold_change", (root / "processed" / "kills_120s.csv").read_text())


class DatasetTests(unittest.TestCase):
    def test_uses_strictly_prior_frame_and_records_actual_window(self):
        match, timeline = fixture()
        row = extract_kills(match, timeline)[0]
        self.assertEqual(row["before_timestamp_ms"], 60000)
        self.assertEqual(row["after_timestamp_ms"], 240000)
        self.assertEqual(row["actual_window_ms"], 180000)
        self.assertEqual(row["after_delay_ms"], 30000)
        self.assertEqual(row["gold_advantage_before"], 0)
        self.assertEqual(row["target_gold_change"], 300)

    def test_same_timestamp_frame_is_not_used_as_prior(self):
        match, timeline = fixture()
        timeline["info"]["frames"][2]["events"][0]["timestamp"] = 120000
        self.assertEqual(extract_kills(match, timeline)[0]["before_timestamp_ms"], 60000)

    def test_incomplete_horizon_is_excluded(self):
        match, timeline = fixture()
        timeline["info"]["frames"].pop()
        stats = Counter()
        self.assertEqual(extract_kills(match, timeline, stats=stats), [])
        self.assertEqual(stats["missing_window"], 1)

    def test_killer_perspective_changes_sign(self):
        match, timeline = fixture()
        event = timeline["info"]["frames"][2]["events"][0]
        event.update(killerId=6, victimId=1)
        self.assertEqual(extract_kills(match, timeline)[0]["target_gold_change"], -300)

    def test_missing_gold_is_not_imputed_as_zero(self):
        match, timeline = fixture()
        del timeline["info"]["frames"][1]["participantFrames"]["1"]["totalGold"]
        stats = Counter()
        self.assertEqual(extract_kills(match, timeline, stats=stats), [])
        self.assertEqual(stats["incomplete_context"], 1)

    def test_environment_kill_is_excluded(self):
        match, timeline = fixture()
        timeline["info"]["frames"][2]["events"][0]["killerId"] = 0
        self.assertEqual(extract_kills(match, timeline), [])

    def test_provenance_keeps_multiple_tiers_without_labelling_match(self):
        match, timeline = fixture()
        sources = [{"tier": "MASTER", "observed_at": "today"}, {"tier": "DIAMOND", "observed_at": "yesterday"}]
        row = extract_kills(match, timeline, sources)[0]
        self.assertEqual(row["source_tiers"], "DIAMOND|MASTER")

    def test_future_objectives_do_not_leak_into_context(self):
        match, timeline = fixture()
        timeline["info"]["frames"][2]["events"].extend([
            {"type": "BUILDING_KILL", "timestamp": 80000, "teamId": 200, "buildingType": "TOWER_BUILDING"},
            {"type": "BUILDING_KILL", "timestamp": 100000, "teamId": 200, "buildingType": "TOWER_BUILDING"},
        ])
        self.assertEqual(extract_kills(match, timeline)[0]["tower_advantage_before"], 1)


if __name__ == "__main__":
    unittest.main()
