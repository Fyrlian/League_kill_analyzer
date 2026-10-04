# League Kill Analyzer

League Kill Analyzer is a personal projects with 2 main objectives.
The first one is creating an app which lets the users explore how effective a takedown is in differente
elos and timeframes.
The second one is teaching me how to use ML doing use of AI agents to speed up the proccess of coding.

## Installation

Requires Python 3.10 or later. From the root of the project:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## How to use

I will write this later.

## TO DO LATER (WIP)

SELECT ML AND TUNE IT.
CREATE FRONT-END TO INTERACT WITH THE DATA.
## Curated training datasets

After building the full kill CSV, run:

```powershell
python -m data_collector.curate_kill_dataset
```

This preserves `data/processed/kills_120s.csv` and generates:

- `training_kills_120s.csv`: inputs `x`, `y`, continuous `minute`, and categorical `elo_proxy`.
- `training_kills_all_elos_120s.csv`: inputs `x`, `y`, continuous `minute`; all valid events, including those with missing or ambiguous sampling tiers.
- `training_quality_120s.json`: source checksum, schema, row/match counts, tier coverage and rejection reasons.

Both CSVs have the target `target_gold_change` and audit metadata. Select only the
listed input columns when fitting a model. IDs, dates, patch, team side, provenance
and frame timestamps are metadata, not model inputs. The minute is an input to
predict gold change; it is not the predicted variable. No minute window is applied.

`elo_proxy` is the unique rank observed among the players used to discover a match.
It is NOT the historical rank of the killer or the average match MMR. If a match
has multiple observed ranks, an unknown rank or no rank, its kills are excluded
only from the elo-specific CSV. No events are duplicated to simulate an ALL tier.
The all-elos dataset represents the collected sample, not a population-balanced
mix. Additional ranks require collecting and downloading those matches, rebuilding
the full dataset, and then rerunning this command.

Curation checks finite numbers, required metadata, queue/team, nonnegative
coordinates, continuous minute consistency, horizon/frame consistency and target
arithmetic. Exact duplicate events are kept once; conflicting duplicate event IDs
are excluded. Negative and extreme finite target values are preserved. Coordinates
remain in original map orientation; no region labels or map-boundary mask is applied.
Gold change remains an observational outcome over the actual recorded frame window.

Use `--horizon-seconds` and `--max-frame-gap-seconds` to match the upstream extraction,
or `--input` to select another full CSV. The default horizon is 120 seconds.
No balancing, scaling or train/test split is applied. Split by complete `match_id`
and reserve recent matches for testing; never randomly split individual kills.
