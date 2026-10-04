import csv
import tempfile
import unittest
from pathlib import Path

from data_collector.curate_kill_dataset import REQUIRED, curate


def sample(event="EUW1_1:1:1", tiers="SILVER"):
    row = {key: "" for key in REQUIRED}
    row.update(
        match_id="EUW1_1", event_id=event, game_version="test", source_tiers=tiers,
        x="1000", y="2000", minute="1.5", timestamp_ms="90000", queue_id="420",
        game_start_timestamp="1700000000000", killer_team_id="100",
        before_timestamp_ms="60000", before_age_ms="30000", after_timestamp_ms="240000",
        after_delay_ms="30000", requested_horizon_ms="120000", actual_window_ms="180000",
        gold_advantage_before="500", gold_advantage_after="200", target_gold_change="-300",
    )
    return row


class CurationTests(unittest.TestCase):
    def run_rows(self, rows):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.csv"
            with source.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=sorted(REQUIRED))
                writer.writeheader()
                writer.writerows(rows)
            original = source.read_bytes()
            report = curate(source, root)
            self.assertEqual(source.read_bytes(), original)
            with (root / "training_kills_120s.csv").open() as stream:
                elo = list(csv.DictReader(stream))
            with (root / "training_kills_all_elos_120s.csv").open() as stream:
                all_elos = list(csv.DictReader(stream))
            return report, elo, all_elos

    def test_continuous_minute_negative_target_and_no_future_features(self):
        report, rows, _ = self.run_rows([sample()])
        self.assertEqual(rows[0]["minute"], "1.5")
        self.assertEqual(rows[0]["target_gold_change"], "-300")
        self.assertNotIn("gold_advantage_after", rows[0])
        self.assertEqual(report["features_with_elo"], ["x", "y", "minute", "elo_proxy"])

    def test_ambiguous_and_missing_tiers_remain_only_in_all_elos(self):
        for tier in ("", "GOLD|SILVER", "UNKNOWN"):
            with self.subTest(tier=tier):
                report, elo, all_elos = self.run_rows([sample(tiers=tier)])
                self.assertEqual(len(elo), 0)
                self.assertEqual(len(all_elos), 1)

    def test_duplicate_event_is_counted_once(self):
        report, elo, _ = self.run_rows([sample(), sample()])
        self.assertEqual(len(elo), 1)
        self.assertEqual(report["rejected_rows_by_reason"]["duplicate_event"], 1)

    def test_conflicting_duplicate_is_excluded(self):
        other = sample()
        other["x"] = "999"
        report, elo, _ = self.run_rows([sample(), other])
        self.assertFalse(elo)
        self.assertEqual(report["rejected_rows_by_reason"]["conflicting_event_id"], 2)

    def test_provenance_is_consistent_across_match(self):
        report, elo, all_elos = self.run_rows([sample(), sample("EUW1_1:2:1", "GOLD")])
        self.assertFalse(elo)
        self.assertEqual(len(all_elos), 2)

    def test_invalid_values_are_rejected(self):
        for key, value in [
            ("x", "NaN"), ("minute", "2"), ("target_gold_change", "100"),
            ("requested_horizon_ms", "60000"), ("before_timestamp_ms", "90000"),
            ("game_start_timestamp", ""), ("x", "-1"),
        ]:
            with self.subTest(key=key):
                row = sample()
                row[key] = value
                report, elo, all_elos = self.run_rows([row])
                self.assertFalse(all_elos)
                self.assertEqual(sum(report["rejected_rows_by_reason"].values()), 1)


if __name__ == "__main__":
    unittest.main()
