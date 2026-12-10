#!/usr/bin/env python3
"""Sample road segments at random (weighted by length) among those where OSM,
HERE, and our own inferred ("Moove") speed limit do NOT all three agree,
within a functional-class range, find the real-world posted speed limit for
each one by reading a Street View sign - walking up to a few segments in BOTH
directions of travel when the sampled segment itself has none - and report
how often OSM, HERE, and our own inferred speed limit actually match that
ground truth. Also infers each source's OVERALL precision across the FULL
domain (not just the disagreeing segments actually sampled), under an
explicit, stated assumption - see "Inferring overall precision" below.

This is a PRECISION/ACCURACY EVAL, not a mismatch-*finder* in find_bad_speed_limit.py's
sense: that module (and the Evaluator built on it) picks candidates to CHECK
by a narrower rule - HERE and OSM must already agree with EACH OTHER, and the
inferred value must then differ from that agreed value by at least a
configurable threshold (see CRITERIA_DEFS's here_osm_agree/infer_vs_here) -
tuned to surface likely model errors, not to measure a rate. This script's own
sampling frame is any pairwise disagreement among OSM/HERE/Moove (no magnitude
threshold) - a different, larger population - and within THAT population it
still samples uniformly at random, weighted by each segment's own length
(ST_LENGTH(geom), in meters) so a long highway segment isn't counted the same
as a 20m connector, rather than just taking the biggest disagreements first.

Inferring overall precision (explicit, directed design - not something this
script can verify, only assume): segments where OSM/HERE/Moove already all
three agree are NEVER sampled (there's nothing to adjudicate), so on their
own, this script's stats describe precision *conditioned on disagreement*,
not blanket network-wide accuracy. To get the latter, run_precision_sample()
also queries the domain's agree/disagree population split (population_agreement_counts())
and combines it with this run's own empirically-measured disagreement-only
precision (compute_precision_stats()'s exact_match_rate) via the law of total
probability, UNDER THE ASSUMPTION that whenever all three sources already
agree, they are in fact right:
    P(source correct) = P(all agree)*1 + P(disagree)*P(source correct | disagreement)
(see infer_overall_precision()). This assumption is a real, stated leap, not
a measured fact - it cannot detect the case where OSM/HERE/Moove are
correlated-wrong together (e.g. a shared stale upstream classification) while
still agreeing with each other. If that blind spot ever needs to be checked
directly, it needs an unconditional sample across the FULL domain (agreement
included), which would mean dropping the disagreement condition from
sample_segments_weighted_by_length()'s WHERE clause for that one run - not a
permanent change to this script's own default sampling frame.

Built on top of find_bad_speed_limit.py's existing pipeline - it does NOT
reimplement the Street View / Vision OCR mechanics:
  - _process_one_candidate() is the exact same "walk this segment's positions,
    look for a sign, OCR it" unit of work the Evaluator and Sign Checker use.
  - fetch_candidate_by_id() is the exact same "look up one here_segment_id's
    full row" used when walking to a neighboring segment in either direction.
  - The global Street View throttle (_streetview_throttle_lock) already
    serializes every worker thread's calls regardless of --concurrency, same
    as batch_evaluator.py relies on.

Walking across segments (new - nothing in this app's existing code has a
notion of segment-to-segment topology): calc_out's own speed_limits_*_details
tables have no from/to-node or adjacency column at all (confirmed live via
INFORMATION_SCHEMA). The real HERE street-network topology lives in a
DIFFERENT, currently-unused-by-this-app dataset: `maps.road_segments_<STATE>`
carries `start_node_ref`/`end_node_ref` HERE node IDs per segment (joinable to
calc_out's `here_segment_id` via its own `id` column, same
"here:cm:segment:<digits>" format - confirmed by a live round-trip lookup).

HERE's digitized line direction for a segment isn't guaranteed to match
real/legal direction of travel (see run_pipeline's own docstring in
find_bad_speed_limit.py) - so rather than assume one direction is "forward"
and only walk that way, this script checks the sampled segment itself first
(a hit there answers for both directions of travel - our sign-detection has
no way to attribute a sign found directly on the segment to one approach
direction over the other), and only if that finds nothing does it walk BOTH
directions independently, up to --max-walk-back segments each, reporting the
first sign found in each direction separately:
  - "backward": predecessor.end_node_ref = X.start_node_ref (segments that
    feed INTO X's digitized start - the approach for someone traveling in
    the segment's own digitized direction).
  - "forward": successor.start_node_ref = X.end_node_ref (segments leading
    OUT of X's digitized end - the approach for someone traveling the
    OPPOSITE of the segment's digitized direction).
These two directions can and sometimes do carry different posted limits
(the report below counts how often that happens among segments where both
were found) - that's a real property of the road, not a bug in the walk.
At a branching intersection with more than one neighbor in a given
direction, this picks the one with the same street_name as the current
segment first (continuing the same road), falling back to the one with the
same functional_class, then just the first one found - logged as a note
either way, since this is a heuristic, not a certainty.

Also note: BigQuery's RAND() has no seed parameter, so re-running this script
against the same inputs will draw a different sample each time - this is a
survey tool, not something that needs bit-for-bit reproducibility.

Usage (local pilot - this will eventually run as a script invoked from the
archimedes.moove.ai Cloud Run service, not just a laptop):
    python precision_sample.py --table speed_limits_CO_2026_08_details --state CO \\
        --functional-class-lt 3 --sample-size 50

Resuming an interrupted run (Ctrl+C, a crash, or an external quota wall -
all three really happened during testing) without re-spending on segments
already finished: every run writes an incremental checkpoint
(<out-dir>/<run>/_checkpoint.json, updated after each segment) that
--resume-from can pick back up, reusing already-done segments verbatim and
(re)processing only what's left - no new BigQuery sampling query, no
repeat Street View/Vision calls for segments that already got a real
answer:
    python precision_sample.py --resume-from precision_sample_output/CO_20261028T120000Z

Keys/credentials: same as find_bad_speed_limit.py - GOOGLE_MAPS_API_KEY from
the environment or --keys-file (default ~/Claude/MooveAI/keys.env); BigQuery
and Vision use standard Application Default Credentials.

No built-in daily cost cap (unlike the web app's Evaluator, which caps
cross-user spend) - this is a single-operator CLI tool, same as
find_bad_speed_limit.py itself. Start with a small --sample-size.
"""
from __future__ import annotations

import argparse
import csv as csv_module
import json
import os
import re
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import bq_writer
import preflight
from google.cloud import bigquery, vision

from find_bad_speed_limit import (
    DATASET_RE,
    DEFAULT_DATASET,
    DEFAULT_FOV,
    DEFAULT_HEADINGS,
    DEFAULT_KEYS_FILE,
    DEFAULT_PROJECT,
    MAX_FOV,
    MIN_FOV,
    NoUsableApiKey,
    PROJECT_RE,
    STATE_RE,
    SIDE_MODES,
    StreetViewAuthError,
    _validate_identifier,
    fetch_candidate_by_id,
    _angle_diff_deg,
    _bearing_deg,
    fetch_candidates_by_ids,
    gcs_cache_push,
    get_api_call_counts,
    line_coords_from_geojson,
    line_length_m,
    load_keys_file,
    point_at_distance,
    road_sign_row as _road_sign_row,
    parse_headings,
    reset_api_call_counts,
    safe_segment_dirname,
    _process_one_candidate,
    wait_for_gcs_uploads,
)

# calc_out's own table names are validated via find_bad_speed_limit.table_name()
# (state/year/month -> a deterministic name) - this script instead takes an
# arbitrary --table (it may be a per-state _details table or the nationwide
# one), so it needs its own identifier check before that name is ever
# interpolated into SQL (same character class as find_bad_speed_limit's
# DATASET_RE - BigQuery table names are also just [A-Za-z0-9_]).
TABLE_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")

# The HERE street-network topology dataset (see module docstring) - a fixed
# project dataset name, not user input, so it isn't validated like a
# user-supplied identifier.
MAPS_DATASET = "maps"

DEFAULT_MAX_WALK_BACK = 5
DEFAULT_CONCURRENCY = 5
MAX_CONCURRENCY = 20  # a sanity ceiling on the CLI flag, not a hard API limit
# A hard ceiling independent of what's typed on the command line, same
# instinct as batch_evaluator.MAX_SEGMENT_COUNT - each sampled segment can
# fan out into up to (1 + max_walk_back) real Street View/Vision lookups, so
# this is deliberately lower than that 1000-segment batch cap.
MAX_SAMPLE_SIZE = 500


# The four ways to draw the sample (precision card's "Sampling method"). A = weighted by segment length (a long highway segment is
# proportionally more likely than a 20 m connector), B = every segment equally likely regardless of length. 1 = pool all states
# and draw from the whole pool (a state's share follows its share of the disagreeing segments/length), 2 = every state gets the same
# number of draws (+/-1; a state with fewer disagreeing segments than its quota just gives all it has and the others fill in), drawn
# within the state by the A/B rule. The "per state" variants only differ from the pooled ones for a nationwide (US) run.
SAMPLING_METHODS = {
    "A1": "Weighted by segment length - all states pooled (states not balanced)",
    "A2": "Weighted by segment length - equal draws per state",
    "B1": "Unweighted (every segment equal) - all states pooled",
    "B2": "Unweighted (every segment equal) - equal draws per state",
}
DEFAULT_SAMPLING_METHOD = "A1"


def _sampling_sql(project: str, dataset: str, table: str, method: str, *, nationwide: bool) -> str:
    if method not in SAMPLING_METHODS:
        raise SamplingError(f"sampling method must be one of {', '.join(SAMPLING_METHODS)}.")
    weighted, per_state = method[0] == "A", method[1] == "2" and nationwide
    # Efraimidis-Spirakis key: ln(u)/w, largest keys win. w = segment length for A, 1 for B (a plain uniform draw).
    key = "LN(RAND()) / GREATEST(ST_LENGTH(geom), 1.0)" if weighted else "LN(RAND())"
    where = """functional_class < @fc_lt AND (@state = 'US' OR state = @state)
          AND NOT (
            speed_limit_osm_mph = ROUND(speed_limit_here_mph)
            AND ROUND(speed_limit_here_mph) = COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph)
          )"""
    full_row = """* EXCEPT (geom) REPLACE (ROUND(speed_limit_here_mph) AS speed_limit_here_mph),
          ST_Y(ST_CENTROID(geom)) AS centroid_lat,
          ST_X(ST_CENTROID(geom)) AS centroid_lon,
          ST_ASGEOJSON(geom) AS geom_geojson"""
    if not per_state:
        return f"""
        SELECT
          {full_row},
          {key} AS _sample_key
        FROM `{project}.{dataset}.{table}`
        WHERE {where}
        ORDER BY _sample_key DESC
        LIMIT @sample_size
    """
    # Equal draws per state: rank each state's eligible segments by the A/B key (so rank 1..k are successive A/B draws within the
    # state), then take rank 1 of every state (in random state order), then rank 2 of every state, ... until sample_size. Picks
    # only ids first (narrow rows), then reads the full rows for just those ids.
    return f"""
        WITH base AS (
          SELECT here_segment_id, state, {key} AS _sample_key
          FROM `{project}.{dataset}.{table}`
          WHERE {where}
        ),
        ranked AS (
          SELECT here_segment_id, state, ROW_NUMBER() OVER (PARTITION BY state ORDER BY _sample_key DESC) AS _rank FROM base
        ),
        state_order AS (SELECT state, RAND() AS _state_key FROM (SELECT DISTINCT state FROM base)),
        picked AS (
          SELECT r.here_segment_id, r._rank, s._state_key
          FROM ranked r JOIN state_order s USING (state)
          ORDER BY r._rank, s._state_key
          LIMIT @sample_size
        )
        SELECT
          t.{full_row},
          p._rank AS _sample_rank
        FROM `{project}.{dataset}.{table}` t JOIN picked p ON t.here_segment_id = p.here_segment_id
        ORDER BY p._rank, p._state_key
    """


def sample_segments_weighted_by_length(
    project: str, dataset: str, table: str, *, state: str, functional_class_lt: int, sample_size: int,
    client: "bigquery.Client", method: str = DEFAULT_SAMPLING_METHOD,
) -> list[dict]:
    """Picks `sample_size` segments uniformly at random FROM AMONG THOSE WHERE
    OSM, HERE, and Moove's inferred value do NOT all three agree (any pairwise
    disagreement, no magnitude threshold - see module docstring for why this
    is a different, narrower frame than find_bad_speed_limit.py's own
    candidate criteria, and for how this combines with the "if all agree,
    assume correct" assumption to infer overall precision), weighted by each
    segment's own length - true probability-proportional-to-size sampling in
    one pass, via the Efraimidis-Spirakis weighted-reservoir-sampling trick:
    for weight w_i, draw key_i = ln(u_i) / w_i for u_i ~ Uniform(0,1) (u_i is
    RAND() here); the N rows with the LARGEST keys are a sample drawn without
    replacement with probability proportional to w_i. Since ln(u_i) < 0
    always, dividing by a larger weight (a longer segment) pushes the key
    closer to zero - i.e. larger - which is exactly "longer segments are more
    likely to win." RAND() is evaluated exactly once per row (in the SELECT
    list, aliased as `_sample_key`) and ORDER BY re-uses that same computed
    value rather than re-evaluating RAND() a second time - BigQuery (like
    standard SQL) resolves an ORDER BY name against the SELECT list first.
    speed_limit_here_mph is rounded here for the same reason every other
    query in this app rounds it (see CLAUDE.md) - it's stored as a precise,
    noisy km/h->mph conversion, not a clean posted-sign value; the agreement
    check uses that same rounded value so a segment isn't counted as
    "disagreeing" purely from HERE's km/h->mph conversion noise. Moove's own
    value prefers speed_limit_infer_mph_corrected, falling back to
    speed_limit_infer_mph when the corrected column is null - the same
    precedence _source_value(..., None) uses for the "model" column
    everywhere else in this module, kept in sync deliberately. A segment
    missing any of the three values can't be said to agree OR disagree (SQL's
    NULL comparisons are NULL, not TRUE/FALSE) and so is naturally excluded -
    same population population_agreement_counts() reports as "missing".

    Returns plain dicts, not bigquery.table.Row - a Row isn't JSON-serializable,
    and the sampled set needs to round-trip through the JSON checkpoint file
    (see _write_checkpoint/load_checkpoint) so a --resume-from run doesn't
    need to re-draw/re-query BigQuery for the segments a prior, interrupted
    run already picked.

    Takes an already-constructed `client` rather than making its own - see
    run_precision_sample()'s own note on why: this module can issue dozens
    of BigQuery calls per sampled segment across several concurrent worker
    threads, and a fresh bigquery.Client() per call was confirmed (a real
    macOS crash, "multi-threaded process forked ... crashed on child side
    of fork pre-exec") to multiply how often a concurrent credential/mTLS
    subprocess check races against gRPC's own background threads - one
    shared, reused client cuts that down by roughly the same factor."""
    query = _sampling_sql(project, dataset, table, method, nationwide=state.upper() == NATIONWIDE)
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("fc_lt", "INT64", functional_class_lt),
        bigquery.ScalarQueryParameter("state", "STRING", state.upper()),
        bigquery.ScalarQueryParameter("sample_size", "INT64", sample_size),
    ])
    return [dict(row.items()) for row in client.query(query, job_config=job_config).result()]


def fetch_segments_by_ids(project: str, dataset: str, table: str, segment_ids: list[str], *, client: "bigquery.Client") -> list[dict]:
    """The explicit-selection counterpart to sample_segments_weighted_by_length()
    above - "generate a true quality comparison between the maps" for a
    hand-picked list of segments (the Model Registry Compare report's own
    filtered disagreements) instead of a random disagreement draw. Returns
    the IDENTICAL row shape that function does (same SELECT * EXCEPT/REPLACE
    + centroid/geojson derivations), specifically so run_precision_sample()
    below needs no changes to anything downstream of "sampled_rows" -
    _process_sampled_segment, the checkpoint format, the stats/report
    code all stay exactly the same regardless of how the segments were
    chosen. No WHERE-clause agreement/functional-class filter here - the
    caller already decided exactly which segments it wants checked, so
    there's nothing left for this query to filter by beyond the id list
    itself. Order follows `segment_ids` (via a JOIN against an ordinal
    UNNEST), so a caller's own "worst first" ordering survives into the
    report rather than coming back in arbitrary table-scan order."""
    full_row = """* EXCEPT (geom) REPLACE (ROUND(speed_limit_here_mph) AS speed_limit_here_mph),
          ST_Y(ST_CENTROID(geom)) AS centroid_lat,
          ST_X(ST_CENTROID(geom)) AS centroid_lon,
          ST_ASGEOJSON(geom) AS geom_geojson"""
    query = f"""
        WITH wanted AS (
          SELECT here_segment_id, ord
          FROM UNNEST(@p_ids) AS here_segment_id WITH OFFSET AS ord
        )
        SELECT t.{full_row}
        FROM `{project}.{dataset}.{table}` AS t
        JOIN wanted USING (here_segment_id)
        ORDER BY wanted.ord
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ArrayQueryParameter("p_ids", "STRING", segment_ids),
    ])
    return [dict(row.items()) for row in client.query(query, job_config=job_config).result()]


def _population_sql(project: str, dataset: str, table: str) -> str:
    return f"""
        SELECT
          COUNT(*) AS total_count,
          COUNTIF(speed_limit_osm_mph IS NOT NULL) AS osm_count,
          COUNTIF(speed_limit_here_mph IS NOT NULL) AS here_count,
          COUNTIF(COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph) IS NOT NULL) AS model_count,
          COUNTIF(speed_limit_osm_mph IS NULL OR speed_limit_here_mph IS NULL
                  OR COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph) IS NULL) AS missing_count,
          COUNTIF(speed_limit_osm_mph IS NOT NULL AND speed_limit_here_mph IS NOT NULL
                  AND COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph) IS NOT NULL
                  AND speed_limit_osm_mph = ROUND(speed_limit_here_mph)
                  AND ROUND(speed_limit_here_mph) = COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph)) AS agree_count,
          COUNTIF(speed_limit_osm_mph IS NOT NULL AND speed_limit_here_mph IS NOT NULL
                  AND COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph) IS NOT NULL
                  AND NOT (speed_limit_osm_mph = ROUND(speed_limit_here_mph)
                           AND ROUND(speed_limit_here_mph) = COALESCE(speed_limit_infer_mph_corrected, speed_limit_infer_mph))) AS disagree_count
        FROM `{project}.{dataset}.{table}`
        WHERE functional_class < @fc_lt AND (@state = 'US' OR state = @state)
    """


def population_agreement_counts(
    project: str, dataset: str, table: str, *, state: str, functional_class_lt: int, client: "bigquery.Client",
) -> dict:
    """One cheap COUNT query (metadata-scale, no imagery/API cost) over the
    SAME domain sample_segments_weighted_by_length() samples from
    (functional_class < fc_lt, state) - classifies every segment into
    "agree" (OSM, HERE, and Moove all three equal - same agreement check as
    the sampling query's own WHERE clause), "disagree" (the sampling query's
    actual population - at least one pairwise difference), or "missing" (any
    of the three values is null, so agreement can't be judged either way).
    This is what turns this run's own disagreement-only empirical precision
    into an inferred OVERALL-domain precision - see infer_overall_precision()
    and the module docstring's "Inferring overall precision" section for the
    formula and the explicit assumption it rests on."""
    query = _population_sql(project, dataset, table)
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("fc_lt", "INT64", functional_class_lt),
        bigquery.ScalarQueryParameter("state", "STRING", state.upper()),
    ])
    row = next(iter(client.query(query, job_config=job_config).result()))
    return {
        "missing_count": row["missing_count"], "agree_count": row["agree_count"], "disagree_count": row["disagree_count"],
        # Per-source coverage of the domain: how many of its total_count segments each source has a value for.
        "total_count": row["total_count"], "osm_count": row["osm_count"], "here_count": row["here_count"], "model_count": row["model_count"],
    }


def infer_overall_precision(population: dict, stats: dict) -> dict:
    """Combines population_agreement_counts()'s domain-wide agree/disagree
    split with this run's own empirically-measured disagreement-only
    precision (compute_precision_stats()'s per-source exact_match_rate) into
    an inferred OVERALL precision for each source across the FULL domain -
    under the explicit, stated assumption that a segment where OSM/HERE/Moove
    already all agree is in fact correct (see module docstring - this is a
    real assumption, never verified by this script itself). Law of total
    probability over the two-population split:
        P(source correct) = P(all agree)*1 + P(disagree)*P(source correct | disagreement)
    "missing" segments (can't be judged either way) are excluded from the
    denominator, same as every per-source comparison elsewhere in this module
    already excludes a missing value rather than guessing. Returns None for
    a source whose disagreement-sample exact_match_rate is itself None (no
    comparable observations found in this run)."""
    agree, disagree = population["agree_count"], population["disagree_count"]
    total = agree + disagree
    if total == 0:
        return {"osm": None, "here": None, "model": None}
    agree_frac = agree / total
    disagree_frac = disagree / total
    result = {}
    for label in ("osm", "here", "model"):
        rate = stats[label]["exact_match_rate"]
        result[label] = (agree_frac * 1.0 + disagree_frac * rate) if rate is not None else None
    return result


def infer_overall_metrics(population: dict, stats: dict) -> dict:
    """Per-source inferred OVERALL precision, recall and RMSE across the full domain, under the same stated assumption
    as infer_overall_precision (a segment where OSM/HERE/Moove all agree is correct, so it contributes a perfect hit
    and zero error). Law of total probability over the agree/disagree split:
        precision = agree + disagree * precision|disagreement
        recall    = agree + disagree * recall|disagreement      (agreeing segments always have a value)
        RMSE      = sqrt(disagree * MSE|disagreement)
    Each is None when the sample has nothing to anchor it."""
    agree, disagree = population["agree_count"], population["disagree_count"]
    total = agree + disagree
    out = {}
    for label in ("osm", "here", "model"):
        if total == 0:
            out[label] = {"precision": None, "recall": None, "rmse_mph": None}
            continue
        a, d, s = agree / total, disagree / total, stats[label]
        out[label] = {
            "precision": (a + d * s["exact_match_rate"]) if s["exact_match_rate"] is not None else None,
            "recall": (a + d * s["recall"]) if s["recall"] is not None else None,
            "rmse_mph": ((d * s["mse_mph2"]) ** 0.5) if s["mse_mph2"] is not None else None,
        }
    return out


NATIONWIDE = "US"  # the "state" value that means every state (not a real USPS code, so it can't clash)


def _segment_state(run_state: str, row: dict) -> Optional[str]:
    """The state whose topology table a sampled segment belongs to: the run's own state, or - for a nationwide run - the
    segment's own `state` column (None when a nationwide row lacks a usable one, so the caller skips the walk)."""
    if run_state.upper() != NATIONWIDE:
        return run_state.upper()
    st = (row.get("state") or "").upper()
    return st if STATE_RE.match(st) else None


_STATE_TABLE_CACHE: dict[tuple, str] = {}


def _lookup_table_for_segment(project: str, dataset: str, table: str, seg_state: Optional[str], run_state: str, *, client: "bigquery.Client") -> str:
    """The details table to look neighbors/start rows up in. A nationwide run samples from `speed_limits_US_<Y>_<M>_details`,
    but a by-id lookup there scans ~10 GB (every column, unclustered) while the state's own `speed_limits_<ST>_<Y>_<M>_details`
    is ~40x smaller - so look up in the segment's state table when it exists (checked once per state via free table metadata),
    else fall back to the table the run was given."""
    if run_state.upper() != NATIONWIDE or not seg_state or not table.startswith("speed_limits_US_"):
        return table
    key = (project, dataset, table, seg_state)
    if key not in _STATE_TABLE_CACHE:
        candidate = "speed_limits_" + seg_state + table[len("speed_limits_US"):]
        try:
            _validate_identifier(candidate, TABLE_RE, "table")
            client.get_table(f"{project}.{dataset}.{candidate}")
            _STATE_TABLE_CACHE[key] = candidate
        except Exception:  # noqa: BLE001 - missing/unreadable: keep using the nationwide table
            _STATE_TABLE_CACHE[key] = table
    return _STATE_TABLE_CACHE[key]


def _maps_table_for_state(state: str) -> str:
    table = f"road_segments_{state.upper()}"
    _validate_identifier(table, TABLE_RE, "maps table")
    return table


def _lookup_segment_topology(project: str, state: str, segment_ids: list[str], *, client: "bigquery.Client") -> dict[str, dict]:
    """start_node_ref/end_node_ref/street_name/functional_class for a batch
    of here_segment_id values, from maps.road_segments_<STATE> - the HERE
    street-network topology table calc_out itself doesn't carry (see module
    docstring). Returns {segment_id: row_dict}; a segment_id not present in
    the result just wasn't found in this state's topology table (e.g. it's
    right at a state border, or the two datasets' coverage doesn't line up
    perfectly) - callers treat that as "can't walk back from here," not an
    error. Takes an already-constructed `client` - see
    sample_segments_weighted_by_length's docstring for why."""
    if not segment_ids:
        return {}
    table = _maps_table_for_state(state)
    query = f"""
        SELECT id AS here_segment_id, start_node_ref, end_node_ref, street_name, functional_class,
               ramp, frontage, controlled_access, orientation_raw
        FROM `{project}.{MAPS_DATASET}.{table}`
        WHERE id IN UNNEST(@ids)
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("ids", "STRING", segment_ids)])
    rows = client.query(query, job_config=job_config).result()
    return {r["here_segment_id"]: dict(r.items()) for r in rows}


def _find_neighbor_segments(
    project: str, state: str, node_ref: Optional[str], *, exclude_segment_id: str, match_column: str, client: "bigquery.Client",
) -> list[dict]:
    """Segments adjacent to `node_ref` in the direction `match_column`
    implies: match_column="end_node_ref" finds PREDECESSORS (segments that
    feed INTO node_ref - the "backward" direction below); match_column=
    "start_node_ref" finds SUCCESSORS (segments leading OUT of node_ref -
    "forward"). match_column is always one of those two fixed literals from
    this module's own code, never user input, so it's safe to interpolate.
    Takes an already-constructed `client` - see
    sample_segments_weighted_by_length's docstring for why."""
    if not node_ref:
        return []
    assert match_column in ("start_node_ref", "end_node_ref")
    table = _maps_table_for_state(state)
    query = f"""
        SELECT id AS here_segment_id, start_node_ref, end_node_ref, street_name, functional_class,
               ramp, frontage, controlled_access, orientation_raw
        FROM `{project}.{MAPS_DATASET}.{table}`
        WHERE {match_column} = @node AND id != @exclude_id
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("node", "STRING", node_ref),
        bigquery.ScalarQueryParameter("exclude_id", "STRING", exclude_segment_id),
    ])
    return [dict(r.items()) for r in client.query(query, job_config=job_config).result()]


MAX_TURN_DEG = 45.0  # a neighbor that is not the same named road must continue within this turn angle


def _end_bearing(coords, span_m: float = 30.0) -> Optional[float]:
    """Bearing the line is heading in over its last `span_m`, in its own digitized direction."""
    if len(coords) < 2:
        return None
    length = line_length_m(coords)
    lat, lon, _ = point_at_distance(coords, max(0.0, length - span_m))
    return _bearing_deg((lon, lat), coords[-1]) if length > 0 else None


def _start_bearing(coords, span_m: float = 30.0) -> Optional[float]:
    """Bearing the line is heading in over its first `span_m`, in its own digitized direction."""
    if len(coords) < 2:
        return None
    length = line_length_m(coords)
    lat, lon, _ = point_at_distance(coords, min(length, span_m))
    return _bearing_deg(coords[0], (lon, lat)) if length > 0 else None


def _allows_travel(orientation_raw: Optional[str], flip: bool) -> bool:
    """Can a driver travel this segment along its digitized direction (flip=False) or against it (flip=True)?
    HERE's orientation_raw: BOTH (two-way), FORWARD (one-way with the digitized direction), BACKWARD (one-way against it).
    Unknown counts as two-way."""
    o = (orientation_raw or "BOTH").upper()
    return o == "BOTH" or o == ("BACKWARD" if flip else "FORWARD")


def _pick_neighbor(
    neighbors: list[dict], *, current: dict, direction: str, travel_flip: bool, current_coords=None,
) -> Optional[dict]:
    """The neighbor that is the LOGICAL CONTINUATION of `current` for this walk, or None to end the walk (a dead end
    or a fork we can't honestly follow) rather than drift onto some other road. Candidates are first filtered:
      - a driver must be able to travel it in the sense this walk follows (one-way aware: _allows_travel);
      - no ramp unless we are already on one, no frontage road unless we are on one;
      - from a controlled-access road (freeway), stay on controlled-access road.
    Then ranked: same named road (name present and equal), same functional class, smaller turn angle, input order.
    A candidate with a different (or no) name that turns more than MAX_TURN_DEG is dropped, so a T-junction onto a
    cross street ends the walk instead of following it. The turn angle needs geometry: a neighbor carries its
    details row under "_row" (and `current_coords` is the current segment's line); without geometry the turn can't be
    judged and the candidate just ranks last."""
    kept = []
    for cand in neighbors:
        if not _allows_travel(cand.get("orientation_raw"), travel_flip):
            continue
        if cand.get("ramp") and not current.get("ramp"):
            continue
        if cand.get("frontage") and not current.get("frontage"):
            continue
        if current.get("controlled_access") and not current.get("ramp") and not cand.get("controlled_access"):
            continue
        turn = None
        row = cand.get("_row")
        cand_coords = line_coords_from_geojson(row.get("geom_geojson")) if row and row.get("geom_geojson") else []
        if current_coords and len(current_coords) >= 2 and len(cand_coords) >= 2:
            if direction == "forward":   # successor: leave current's end, enter the candidate's start
                a, b = _end_bearing(current_coords), _start_bearing(cand_coords)
            else:                        # predecessor: leave the candidate's end, enter current's start
                a, b = _end_bearing(cand_coords), _start_bearing(current_coords)
            if a is not None and b is not None:
                turn = _angle_diff_deg(a, b)
        same_name = bool(current.get("street_name")) and cand.get("street_name") == current.get("street_name")
        if turn is not None and turn > MAX_TURN_DEG and not same_name:
            continue
        kept.append((cand, same_name, turn))
    if not kept:
        return None
    fc = current.get("functional_class")
    kept.sort(key=lambda t: (not t[1], t[0].get("functional_class") != fc, t[2] if t[2] is not None else 999.0))
    return kept[0][0]


# direction -> (which node field of the CURRENT segment to branch from, which
# column of a CANDIDATE neighbor must match that node). "backward" walks
# against the segment's own digitized direction (predecessors); "forward"
# walks with it (successors). See module docstring for why both are walked
# rather than assuming one is the real direction of travel.
_DIRECTION_NODE_FIELDS = {
    "backward": ("start_node_ref", "end_node_ref"),
    "forward": ("end_node_ref", "start_node_ref"),
}


def _travel_flips(orientation_raw: Optional[str]) -> dict[str, bool]:
    """Per walk direction, whether the driver travel direction the sign we look for governs is OPPOSITE to the segment's
    digitized direction (True) or along it (False) - which is also where the camera must look (heading = travel direction):
      two-way (BOTH):  backward walk -> signs for drivers heading along the digitized direction; forward walk -> signs for
                       drivers coming back the other way (so on the forward walk we look back toward the segment).
      one-way FORWARD: both walks look along the digitized direction (approach signs upstream, follow-up signs downstream).
      one-way BACKWARD: both walks look against it."""
    o = (orientation_raw or "BOTH").upper()
    return {"backward": o == "BACKWARD", "forward": o != "FORWARD"}


def _walk_chain(
    project: str, state: str, start_topo: dict, max_steps: int, direction: str, *, client: "bigquery.Client",
    dataset: Optional[str] = None, table: Optional[str] = None, start_row: Optional[dict] = None, travel_flip: bool = False,
) -> list[dict]:
    """Up to `max_steps` neighbor topology rows in `direction`, NOT including start_topo itself, each a logical
    continuation of the previous one (see _pick_neighbor). Stops early at a dead end, when no neighbor is a logical
    continuation (off-ramps, side streets), or if a segment already walked would be revisited. When `dataset`/`table`
    are given, the candidates' details rows are fetched in ONE query per step (needed to judge the turn) and the chosen
    one's row rides along as chain[i]["_row"] so the caller doesn't fetch it again. Takes an already-constructed
    `client` - see sample_segments_weighted_by_length's docstring for why."""
    own_node_field, neighbor_match_column = _DIRECTION_NODE_FIELDS[direction]
    chain: list[dict] = []
    visited = {start_topo["here_segment_id"]}
    current = start_topo
    current_row = start_row
    while len(chain) < max_steps:
        neighbors = _find_neighbor_segments(
            project, state, current.get(own_node_field), exclude_segment_id=current["here_segment_id"], match_column=neighbor_match_column,
            client=client,
        )
        neighbors = [n for n in neighbors if n["here_segment_id"] not in visited]
        if dataset and table and neighbors:
            rows = fetch_candidates_by_ids(project, dataset, table, [n["here_segment_id"] for n in neighbors], client=client)
            for n in neighbors:
                n["_row"] = rows.get(n["here_segment_id"])
        current_coords = line_coords_from_geojson(current_row.get("geom_geojson")) if current_row and current_row.get("geom_geojson") else []
        nxt = _pick_neighbor(neighbors, current=current, direction=direction, travel_flip=travel_flip, current_coords=current_coords)
        if not nxt:
            break
        chain.append(nxt)
        visited.add(nxt["here_segment_id"])
        current, current_row = nxt, nxt.get("_row")
    return chain


MAX_NEIGHBOR_CONTEXT_N = 10  # a Quality Checker row's "show context" is one user click, not a batch op - still worth a sane cap


def _summarize_neighbor_chain(chain: list[dict]) -> list[dict]:
    out = []
    for c in chain:
        r = c.get("_row") or {}
        model = r.get("speed_limit_infer_mph_corrected")
        if model is None:
            model = r.get("speed_limit_infer_mph")
        out.append({
            "segment_id": c.get("here_segment_id"), "street_name": c.get("street_name"),
            "osm": r.get("speed_limit_osm_mph"), "here": r.get("speed_limit_here_mph"), "model": model,
        })
    return out


def fetch_city_state(lat: Optional[float], lon: Optional[float], *, client: Optional["bigquery.Client"] = None, project: Optional[str] = None) -> dict:
    """City/state for one point, via the SAME public zip-code boundary table
    this app's own zip/county filter already uses
    (`find_bad_speed_limit.build_geo_filter_sql`) - confirmed live: ~0.35 GB
    per lookup, well under a cent, fine for an on-demand single-segment
    click (never run eagerly for a whole batch of segments)."""
    if lat is None or lon is None:
        return {"city": None, "state": None}
    client = client or bigquery.Client(project=project)
    query = """
        SELECT city, state_code
        FROM `bigquery-public-data.geo_us_boundaries.zip_codes`
        WHERE ST_CONTAINS(zip_code_geom, ST_GEOGPOINT(@lon, @lat))
        LIMIT 1
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("lat", "FLOAT64", lat),
        bigquery.ScalarQueryParameter("lon", "FLOAT64", lon),
    ])
    rows = list(client.query(query, job_config=job_config).result())
    if not rows:
        return {"city": None, "state": None}
    return {"city": rows[0]["city"], "state": rows[0]["state_code"]}


def fetch_segment_neighbor_context(
    project: str, dataset: str, table: str, run_state: str, segment_id: str, row: dict, n: int, *, client: Optional["bigquery.Client"] = None,
) -> dict:
    """On-demand context for ONE segment in the Quality Checker's live
    table - "enable the comparison with forward-and-backward subsequent/
    previous segments... speed-limits on previous and subsequent road
    segments (+-N)" (explicit). Reuses the SAME topology walk
    (_walk_chain/_pick_neighbor) the sign-finding walk already does, but
    purely to READ each neighbor's own osm/here/model values - no Street
    View/Vision spend, a handful of small BigQuery calls. Only ever run
    when a user clicks one segment's own "context" link (never eagerly
    for a whole batch - that would be segments x BigQuery-calls-per-step,
    real money for data most rows will never need). "next"/"previous"
    here mean the segment's own digitized direction (successor/
    predecessor) - a display convenience, not the driver-travel-direction
    logic the sign-finding walk needs to get exactly right."""
    n = max(1, min(int(n), MAX_NEIGHBOR_CONTEXT_N))
    client = client or bigquery.Client(project=project)
    seg_state = _segment_state(run_state, row)
    if not seg_state:
        return {"error": "No road topology available for this segment's state."}
    walk_table = _lookup_table_for_segment(project, dataset, table, seg_state, run_state, client=client)
    topo = _lookup_segment_topology(project, seg_state, [segment_id], client=client).get(segment_id)
    if not topo:
        return {"error": "Segment not found in this state's road-network topology."}
    start_row = fetch_candidates_by_ids(project, dataset, walk_table, [segment_id], client=client).get(segment_id) or row
    forward = _walk_chain(project, seg_state, topo, n, "forward", client=client, dataset=dataset, table=walk_table, start_row=start_row)
    backward = _walk_chain(project, seg_state, topo, n, "backward", client=client, dataset=dataset, table=walk_table, start_row=start_row)
    city_state = fetch_city_state(row.get("centroid_lat"), row.get("centroid_lon"), client=client)
    return {
        "city": city_state["city"], "state": city_state["state"],
        "next": _summarize_neighbor_chain(forward), "previous": _summarize_neighbor_chain(backward),
    }


def _check_segment_for_sign(
    step_index: int, n: int, row, *, api_key: str, vision_client, bq_client: "bigquery.Client", project: str, sample_out_root: Path,
    walk_segment: bool, walk_segment_spacing_m: float, side_mode: str, side_offset_m: float, auto_side_offset: bool,
    headings: tuple[int, ...], headings_relative: bool, fov: int, log,
    bearing_offset_deg: float = 0.0, walk_reverse: bool = False,
):
    """Thin, shared wrapper around _process_one_candidate - the exact same
    "walk this segment's positions, look for a sign, OCR it" logic the
    Evaluator/Sign Checker use, reused unchanged for every segment this
    script ever checks (the sampled one or a walked neighbor). Passes the
    same shared bq_client this whole run already uses through to
    _process_one_candidate's own record_sign_detection call - never a
    fresh bigquery.Client() per segment."""
    return _process_one_candidate(
        step_index, n, row, api_key=api_key, vision_client=vision_client, bq_client=bq_client, project=project, out_root=sample_out_root,
        walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
        side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
        headings=headings, headings_relative=headings_relative, fov=fov,
        log=log, progress=lambda fraction, message: None,
        bearing_offset_deg=bearing_offset_deg, walk_reverse=walk_reverse,
    )


def _empty_direction_result(note: str, steps_available: int) -> dict:
    return {
        "sign_id": None, "traversed": [],
        "found": False, "ground_truth_mph": None, "sign_lat": None, "sign_lon": None,
        "sign_evidence": None, "streetview_capture_date": None, "annotated_image": None,
        "matched_segment_id": None, "steps_walked": steps_available, "note": note,
    }


def _walk_direction_for_sign(
    chain: list[dict], *, project: str, dataset: str, table: str, direction: str, tag: str,
    api_key: str, vision_client, bq_client: "bigquery.Client", sample_out_root: Path,
    walk_segment: bool, walk_segment_spacing_m: float, side_mode: str, side_offset_m: float, auto_side_offset: bool,
    headings: tuple[int, ...], headings_relative: bool, fov: int, log, flip: bool = False,
) -> dict:
    """Walks one direction's chain of neighbor segments, stopping at the
    first readable sign. Returns a dict shaped for this script's own result/
    CSV - never the raw CandidateAttempt/Match objects find_bad_speed_limit.py
    uses internally, since a direction's outcome here also needs to carry
    which segment actually had the sign and how many steps it took."""
    if not chain:
        return _empty_direction_result(f"no {direction} neighbor segments found", 0)
    traversed: list[tuple[str, dict, Optional[str]]] = []  # (segment id, its row, sign id found on it) in walk order
    for step_index, step_topo in enumerate(chain, start=1):
        step_seg_id = step_topo["here_segment_id"]
        rows = [step_topo["_row"]] if step_topo.get("_row") else fetch_candidate_by_id(project, dataset, table, step_seg_id)
        if not rows:
            log(f"{tag} [{direction}] step {step_index} ({step_seg_id}): not found in {dataset}.{table} - skipping.")
            continue
        attempt, match = _check_segment_for_sign(
            step_index, len(chain), rows[0], api_key=api_key, vision_client=vision_client, bq_client=bq_client, project=project, sample_out_root=sample_out_root,
            walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
            side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
            headings=headings, headings_relative=headings_relative, fov=fov, log=log,
            bearing_offset_deg=180.0 if flip else 0.0, walk_reverse=(direction == "backward"),
        )
        traversed.append((step_seg_id, rows[0], match.sign_id if match else None))
        if match:
            sign = match.image_details[match.matched_image_index]
            return {
                "sign_id": match.sign_id, "traversed": traversed,
                "sign_heading": sign.heading, "segment_geojson": rows[0].get("geom_geojson"),
                "found": True, "ground_truth_mph": match.reading.speed_mph,
                "sign_lat": sign.lat, "sign_lon": sign.lon, "sign_evidence": match.reading.evidence,
                "streetview_capture_date": sign.capture_date, "annotated_image": str(match.annotated_image),
                "matched_segment_id": step_seg_id, "steps_walked": step_index, "note": "", "flip": flip,
            }
    result = _empty_direction_result(f"no readable sign in {len(chain)} {direction} segment(s)", len(chain))
    result["traversed"] = traversed
    result["flip"] = flip
    return result


def _process_sampled_segment(
    i: int, n: int, sampled_row: dict, *,
    project: str, dataset: str, table: str, state: str, max_walk_back: int,
    api_key: str, vision_client, bq_client: "bigquery.Client", out_root: Path,
    walk_segment: bool, walk_segment_spacing_m: float,
    side_mode: str, side_offset_m: float, auto_side_offset: bool,
    headings: tuple[int, ...], headings_relative: bool, fov: int,
    log=lambda msg: None, cancel_event=None,
) -> dict:
    """Runs the full per-sample pipeline. First checks the sampled segment
    itself - a hit there answers for BOTH directions of travel, since this
    app's sign-detection can't attribute a sign found directly on a segment
    to one approach direction over the other. Only if that finds nothing
    does it walk forward and backward independently (see module docstring
    for why both, not one assumed "forward"), up to max_walk_back segments
    each, reporting the first sign found in each direction separately.
    Never raises for an ordinary "no sign anywhere" outcome, only for a
    real error (the caller decides how to handle that).

    `cancel_event` (a threading.Event, same mechanism batch_evaluator's own
    _worker already uses) - "always offer a stop button for any process
    expected to be longer than 1 minute" (explicit). Checked only at the
    very top, before any Street View/Vision spend for this segment - same
    "don't start new paid work after cancel, but don't abort work already
    in flight" posture _worker already has. A segment already in progress
    when cancel fires still finishes normally; only ones that hadn't
    started yet short-circuit."""
    seg_id = sampled_row["here_segment_id"]
    tag = f"[{i + 1}/{n}] {seg_id}"
    if cancel_event is not None and cancel_event.is_set():
        return {
            "segment_id": seg_id, "street_name": sampled_row.get("street_name"),
            "functional_class": sampled_row.get("functional_class"),
            "centroid_lat": sampled_row.get("centroid_lat"), "centroid_lon": sampled_row.get("centroid_lon"),
            "status": "cancelled", "found_on_segment": False, "forward": None, "backward": None,
            "ground_truth_mph": None, "note": "Cancelled before this segment started.",
        }
    sample_out_root = out_root / safe_segment_dirname(seg_id)

    base_result = {
        "segment_id": seg_id,
        "state": (sampled_row.get("state") or state).upper() if state.upper() == NATIONWIDE else state.upper(),
        "street_name": sampled_row.get("street_name"),
        "functional_class": sampled_row.get("functional_class"),
        "segment_geojson": sampled_row.get("geom_geojson"),
        "centroid_lat": sampled_row.get("centroid_lat"),
        "centroid_lon": sampled_row.get("centroid_lon"),
        "speed_limit_osm_mph": sampled_row.get("speed_limit_osm_mph"),
        "speed_limit_here_mph": sampled_row.get("speed_limit_here_mph"),
        "speed_limit_infer_mph": sampled_row.get("speed_limit_infer_mph"),
        "speed_limit_infer_mph_corrected": sampled_row.get("speed_limit_infer_mph_corrected"),
        "speed_AVG_mph": sampled_row.get("speed_AVG_mph"),
        "freeflow_mph": sampled_row.get("freeflow_mph"),
    }

    attempt0, match0 = _check_segment_for_sign(
        0, 1, sampled_row, api_key=api_key, vision_client=vision_client, bq_client=bq_client, project=project, sample_out_root=sample_out_root,
        walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
        side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
        headings=headings, headings_relative=headings_relative, fov=fov, log=log,
    )
    if match0:
        sign = match0.image_details[match0.matched_image_index]
        log(f"{tag}: sign found directly on the sampled segment - {match0.reading.speed_mph} mph (applies to both directions).")
        return {
            **base_result,
            "road_sign_rows": [_road_sign_row(seg_id, sampled_row, sign_dir_1=match0.sign_id, sign_dir_2=match0.sign_id)],
            "found_on_segment": True, "ground_truth_mph": match0.reading.speed_mph, "sign_heading": sign.heading,
            "sign_lat": sign.lat, "sign_lon": sign.lon, "sign_evidence": match0.reading.evidence,
            "streetview_capture_date": sign.capture_date, "annotated_image": str(match0.annotated_image),
            "forward": None, "backward": None,
            "segments_tried": [seg_id], "status": "match_on_segment", "note": "",
        }

    seg_state = _segment_state(state, sampled_row)   # nationwide runs walk in each segment's OWN state's topology
    topo_by_id = _lookup_segment_topology(project, seg_state, [seg_id], client=bq_client) if seg_state else {}
    start_topo = topo_by_id.get(seg_id)
    segments_tried = [seg_id]
    if start_topo is None:
        log(f"{tag}: no sign on the segment itself, and not found in maps.road_segments_{(seg_state or '?')} - cannot walk either direction.")
        directions = {d: _empty_direction_result("no topology row - could not walk", 0) for d in ("forward", "backward")}
    else:
        directions = {}
        flips = _travel_flips(start_topo.get("orientation_raw"))
        walk_table = _lookup_table_for_segment(project, dataset, table, seg_state, state, client=bq_client)
        start_row = (fetch_candidates_by_ids(project, dataset, walk_table, [seg_id], client=bq_client).get(seg_id) or sampled_row)
        for direction in ("forward", "backward"):
            chain = _walk_chain(
                project, seg_state, start_topo, max_walk_back, direction, client=bq_client,
                dataset=dataset, table=walk_table, start_row=start_row, travel_flip=flips[direction],
            )
            log(f"{tag} [{direction}]: {len(chain)} neighbor segment(s) to check"
                + (f" ({', '.join(s['here_segment_id'] for s in chain)})" if chain else ""))
            directions[direction] = _walk_direction_for_sign(
                chain, project=project, dataset=dataset, table=walk_table, direction=direction, tag=tag,
                api_key=api_key, vision_client=vision_client, bq_client=bq_client, sample_out_root=sample_out_root,
                walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
                side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
                headings=headings, headings_relative=headings_relative, fov=fov, log=log,
                flip=flips[direction],
            )
            segments_tried.extend(s["here_segment_id"] for s in chain)

    found_forward = directions["forward"]["found"]
    found_backward = directions["backward"]["found"]
    status = (
        "match_both" if found_forward and found_backward else
        "match_forward_only" if found_forward else
        "match_backward_only" if found_backward else
        "no_sign"
    )
    # calc_out.road_signs: the sampled segment itself (backward = approach in its digitized direction -> dir_1, forward =
    # the opposite direction -> dir_2, same mapping the report uses), then every segment traversed in each walk - a sign
    # found on a traversed segment serves that segment's own dir_1 (backward chain) or dir_2 (forward chain).
    def _slot(direction: str) -> str:
        flip = directions[direction].get("flip")
        if flip is None:
            return "sign_dir_1" if direction == "backward" else "sign_dir_2"
        return "sign_dir_2" if flip else "sign_dir_1"

    own = {"sign_dir_1": None, "sign_dir_2": None}
    for direction in ("backward", "forward"):  # backward chain preferred when both land in one slot
        sid = directions[direction].get("sign_id")
        if sid and not own[_slot(direction)]:
            own[_slot(direction)] = sid
    road_sign_rows = [_road_sign_row(seg_id, sampled_row, **own)]
    for direction in ("backward", "forward"):
        slot = _slot(direction)
        for t_seg_id, t_row, t_sign_id in directions[direction].get("traversed", []):
            road_sign_rows.append(_road_sign_row(t_seg_id, t_row, origin="traversed", **{slot: t_sign_id}))
    return {
        **base_result,
        "road_sign_rows": road_sign_rows,
        "found_on_segment": False, "ground_truth_mph": None,
        "sign_lat": None, "sign_lon": None, "sign_evidence": None, "streetview_capture_date": None, "annotated_image": None,
        "forward": directions["forward"], "backward": directions["backward"],
        "segments_tried": segments_tried, "status": status,
        "note": f"on-segment attempt: {attempt0.status}",
    }


def _streetview_url(lat, lon) -> str:
    return f"https://www.google.com/maps?q=&layer=c&cbll={lat},{lon}" if lat is not None and lon is not None else ""


CSV_FIELDNAMES = [
    "segment_id", "state", "street_name", "functional_class", "status",
    "speed_limit_osm_mph", "speed_limit_here_mph", "speed_limit_infer_mph", "speed_limit_infer_mph_corrected",
    "speed_AVG_mph", "freeflow_mph", "centroid_lat", "centroid_lon",
    "found_on_segment", "ground_truth_mph", "sign_lat", "sign_lon", "streetview_url",
    "forward_found", "forward_ground_truth_mph", "forward_matched_segment_id", "forward_steps_walked",
    "backward_found", "backward_ground_truth_mph", "backward_matched_segment_id", "backward_steps_walked",
    "segments_tried", "note",
]


def _result_row_for_export(r: dict) -> dict:
    """Flat, export-ready view of one segment's result, keyed exactly by
    CSV_FIELDNAMES - the single source of truth for how the nested
    forward/backward dicts become their own columns, shared by
    write_results_csv() (CSV for a human) and save_results_to_bigquery()
    (JSON rows for the calc_tmp archive table), so the two never drift."""
    fwd = r.get("forward") or {}
    bwd = r.get("backward") or {}
    row = dict(r)
    row["streetview_url"] = _streetview_url(r.get("sign_lat") or r.get("centroid_lat"), r.get("sign_lon") or r.get("centroid_lon"))
    row["segments_tried"] = ",".join(r.get("segments_tried") or [])
    row["forward_found"] = fwd.get("found")
    row["forward_ground_truth_mph"] = fwd.get("ground_truth_mph")
    row["forward_matched_segment_id"] = fwd.get("matched_segment_id")
    row["forward_steps_walked"] = fwd.get("steps_walked")
    row["backward_found"] = bwd.get("found")
    row["backward_ground_truth_mph"] = bwd.get("ground_truth_mph")
    row["backward_matched_segment_id"] = bwd.get("matched_segment_id")
    row["backward_steps_walked"] = bwd.get("steps_walked")
    return {k: row.get(k) for k in CSV_FIELDNAMES}


def write_results_csv(path: Path, results: list[dict]) -> None:
    """One row per sampled segment - forward/backward readings flattened
    into their own columns rather than one row per direction, so the CSV
    stays easy to skim; the JSON alongside it has the full per-direction
    detail (sign_evidence, annotated_image, etc.) for anything deeper."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv_module.DictWriter(f, fieldnames=CSV_FIELDNAMES, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            writer.writerow(_result_row_for_export(r))


def _source_value(result: dict, column: Optional[str]) -> Optional[float]:
    if column is None:  # "model" - prefer the corrected inference, fall back to the base one
        value = result.get("speed_limit_infer_mph_corrected")
        return value if value is not None else result.get("speed_limit_infer_mph")
    return result.get(column)


def _source_stats(found_results: list[dict], column: Optional[str], tolerance_mph: float) -> dict:
    diffs = []
    exact = 0
    within_tolerance = 0
    n_truth = 0  # every observation with a real sign reading, whether or not this source had a value for it
    for r in found_results:
        truth = r.get("ground_truth_mph")
        value = _source_value(r, column)
        if truth is not None:
            n_truth += 1
        if truth is None or value is None:
            continue
        diff = abs(value - truth)
        diffs.append(diff)
        if diff == 0:
            exact += 1
        if diff <= tolerance_mph:
            within_tolerance += 1
    n = len(diffs)
    mse = (sum(d * d for d in diffs) / n) if n else None
    return {
        "n_compared": n,
        "n_observations": n_truth,
        "exact_match_count": exact,
        # Precision = exact matches / observations where the source gave a value; recall = exact matches / ALL
        # observations with a real sign (a source that has no value there counts as a miss). RMSE is over the compared ones.
        "exact_match_rate": (exact / n) if n else None,
        "recall": (exact / n_truth) if n_truth else None,
        "mse_mph2": mse,
        "rmse_mph": (mse ** 0.5) if mse is not None else None,
        "within_tolerance_mph": tolerance_mph,
        "within_tolerance_count": within_tolerance,
        "within_tolerance_rate": (within_tolerance / n) if n else None,
        "mean_abs_error_mph": (sum(diffs) / n) if n else None,
        "median_abs_error_mph": statistics.median(diffs) if diffs else None,
    }


def _observation_row(r: dict, *, direction: str, ground_truth_mph: float, matched_segment_id, steps_walked, sign_lat, sign_lon, display: Optional[dict] = None) -> dict:
    """One self-contained segment-direction row - every source's value
    alongside the real sign reading, suitable for direct display/export
    (print_observations_table/write_observations_csv) as well as the
    precision stats (_source_stats only ever reads ground_truth_mph plus
    the speed_limit_* columns, all present here)."""
    return {
        "segment_id": r["segment_id"], "direction": direction,
        "street_name": r.get("street_name"), "functional_class": r.get("functional_class"),
        "ground_truth_mph": ground_truth_mph,
        "matched_segment_id": matched_segment_id, "steps_walked": steps_walked,
        "sign_lat": sign_lat, "sign_lon": sign_lon,
        "speed_limit_osm_mph": r.get("speed_limit_osm_mph"),
        "speed_limit_here_mph": r.get("speed_limit_here_mph"),
        "speed_limit_infer_mph": r.get("speed_limit_infer_mph"),
        "speed_limit_infer_mph_corrected": r.get("speed_limit_infer_mph_corrected"),
        "speed_AVG_mph": r.get("speed_AVG_mph"), "freeflow_mph": r.get("freeflow_mph"),
        # Display-only (the web page's snippet/map columns) - not in OBSERVATION_CSV_FIELDNAMES, so never exported:
        # annotated_image, sign_heading (camera heading), segment_geojson (sampled segment), matched_segment_geojson.
        **(display or {}),
    }


def _observations(results: list[dict]) -> list[dict]:
    """Flattens each sampled segment into 0-2 ground-truth observations:
    ONE shared observation (direction="both") when the sign was found
    directly on the sampled segment (our detection can't attribute that to
    one approach direction, so it answers for both and isn't double-
    counted), or up to one observation per direction (forward/backward)
    when the segment itself had none and a walk in that direction found
    something. This is the actual table the precision stats are computed
    from - also what print_observations_table()/write_observations_csv()
    show/export directly, one row per segment-direction with a real sign."""
    obs = []
    for r in results:
        if r.get("found_on_segment"):
            obs.append(_observation_row(
                r, direction="both", ground_truth_mph=r["ground_truth_mph"],
                matched_segment_id=r["segment_id"], steps_walked=0, sign_lat=r.get("sign_lat"), sign_lon=r.get("sign_lon"),
                display={"annotated_image": r.get("annotated_image"), "sign_heading": r.get("sign_heading"),
                         "segment_geojson": r.get("segment_geojson"), "matched_segment_geojson": r.get("segment_geojson")},
            ))
            continue
        for direction in ("forward", "backward"):
            d = r.get(direction) or {}
            if d.get("found"):
                obs.append(_observation_row(
                    r, direction=direction, ground_truth_mph=d["ground_truth_mph"],
                    matched_segment_id=d.get("matched_segment_id"), steps_walked=d.get("steps_walked"),
                    sign_lat=d.get("sign_lat"), sign_lon=d.get("sign_lon"),
                    display={"annotated_image": d.get("annotated_image"), "sign_heading": d.get("sign_heading"),
                             "segment_geojson": r.get("segment_geojson"), "matched_segment_geojson": d.get("segment_geojson")},
                ))
    return obs


def summarize_segment_result(r: dict) -> list[dict]:
    """A lightweight, JSON-small summary of one segment's full result - for
    a LIVE table that grows as a run progresses ("show the segments
    compared and table created with ground-truth-GSV-based quality for
    each of the tables as it evolves" - explicit), not the full result
    dict (which carries road_sign_rows/segments_tried/geometry and can be
    large). One row per ground truth actually found - a segment can
    contribute 0 (no sign anywhere), 1 (found_on_segment, or just one
    walked direction), or 2 (both directions) rows, same granularity
    _observations() already uses for the final stats - plus one row with
    no ground truth when none was found at all, so a live viewer can see
    every segment attempted, not just the ones with a hit."""
    base = {
        "segment_id": r.get("segment_id"), "street_name": r.get("street_name"),
        "lat": r.get("centroid_lat"), "lon": r.get("centroid_lon"),
        "status": r.get("status"), "note": r.get("note"),
        "osm": r.get("speed_limit_osm_mph"), "here": r.get("speed_limit_here_mph"),
        "model": r.get("speed_limit_infer_mph_corrected") if r.get("speed_limit_infer_mph_corrected") is not None else r.get("speed_limit_infer_mph"),
    }
    rows = []
    if r.get("found_on_segment"):
        rows.append({**base, "direction": "both", "ground_truth_mph": r.get("ground_truth_mph")})
    else:
        for direction in ("forward", "backward"):
            d = r.get(direction) or {}
            if d.get("found"):
                rows.append({**base, "direction": direction, "ground_truth_mph": d.get("ground_truth_mph")})
    if not rows:
        rows.append({**base, "direction": None, "ground_truth_mph": None})
    return rows


def compute_precision_stats(results: list[dict], obs: list[dict], tolerance_mph: float) -> dict:
    segments_with_any = [
        r for r in results
        if r.get("found_on_segment") or (r.get("forward") or {}).get("found") or (r.get("backward") or {}).get("found")
    ]
    both_found = [
        r for r in results
        if not r.get("found_on_segment") and (r.get("forward") or {}).get("found") and (r.get("backward") or {}).get("found")
    ]
    disagreeing = [r for r in both_found if r["forward"]["ground_truth_mph"] != r["backward"]["ground_truth_mph"]]
    return {
        "sample_size": len(results),
        "segments_with_any_sign": len(segments_with_any),
        "segment_sign_find_rate": (len(segments_with_any) / len(results)) if results else None,
        "observations": len(obs),
        "segments_with_both_directions_found": len(both_found),
        "direction_disagreement_count": len(disagreeing),
        "direction_disagreement_rate": (len(disagreeing) / len(both_found)) if both_found else None,
        "osm": _source_stats(obs, "speed_limit_osm_mph", tolerance_mph),
        "here": _source_stats(obs, "speed_limit_here_mph", tolerance_mph),
        "model": _source_stats(obs, None, tolerance_mph),
    }


def print_report(stats: dict, api_calls: dict, population: Optional[dict] = None, inferred_precision: Optional[dict] = None, population_error: Optional[str] = None, inferred_metrics: Optional[dict] = None) -> None:
    print("\n=== Precision sample report ===")
    print(f"Sample size: {stats['sample_size']} segment(s)")
    if stats["segment_sign_find_rate"] is not None:
        print(f"Segments with at least one sign found: {stats['segments_with_any_sign']} ({stats['segment_sign_find_rate'] * 100:.1f}%)")
    print(f"Directional observations compared below: {stats['observations']}")
    if stats["segments_with_both_directions_found"]:
        print(f"Segments where BOTH directions were found: {stats['segments_with_both_directions_found']} "
              f"(disagreed on the posted limit: {stats['direction_disagreement_count']}, "
              f"{stats['direction_disagreement_rate'] * 100:.1f}%)")
    print(f"Street View calls: {api_calls['streetview']}  Vision OCR calls: {api_calls['vision']}")
    print(f"\n{'Source':<8}{'n':>6}{'Precision':>11}{'Recall':>9}{'RMSE':>8}{'Within tol.':>13}{'Mean |err|':>12}{'Median |err|':>14}")
    for label in ("osm", "here", "model"):
        s = stats[label]
        exact_pct = f"{s['exact_match_rate'] * 100:.1f}%" if s["exact_match_rate"] is not None else "n/a"
        tol_pct = f"{s['within_tolerance_rate'] * 100:.1f}%" if s["within_tolerance_rate"] is not None else "n/a"
        mean_err = f"{s['mean_abs_error_mph']:.2f}" if s["mean_abs_error_mph"] is not None else "n/a"
        median_err = f"{s['median_abs_error_mph']:.2f}" if s["median_abs_error_mph"] is not None else "n/a"
        recall_pct = f"{s['recall'] * 100:.1f}%" if s["recall"] is not None else "n/a"
        rmse = f"{s['rmse_mph']:.2f}" if s["rmse_mph"] is not None else "n/a"
        print(f"{label:<8}{s['n_compared']:>6}{exact_pct:>11}{recall_pct:>9}{rmse:>8}{tol_pct:>13}{mean_err:>12}{median_err:>14}")

    print("\n=== Inferred overall precision (assumes agreement = correct) ===")
    if population_error:
        print(f"Could not compute: {population_error}")
    elif population and inferred_precision:
        total = population["agree_count"] + population["disagree_count"]
        agree_pct = (population["agree_count"] / total * 100) if total else 0.0
        print(f"Domain: {total} segment(s) with all 3 values present ({population['agree_count']} agree, "
              f"{population['disagree_count']} disagree, {agree_pct:.1f}% agree) "
              f"- {population['missing_count']} more missing a value, excluded.")
        print("Assumes a segment where OSM/HERE/Moove already agree is in fact correct - see module docstring.")
        for label in ("osm", "here", "model"):
            pct = f"{inferred_precision[label] * 100:.1f}%" if inferred_precision[label] is not None else "n/a (no disagreement observations to anchor the estimate)"
            m = (inferred_metrics or {}).get(label) or {}
            rec = f"{m['recall'] * 100:.1f}%" if m.get("recall") is not None else "n/a"
            rmse = f"{m['rmse_mph']:.2f} mph" if m.get("rmse_mph") is not None else "n/a"
            print(f"  {label:<8}precision {pct:<8} recall {rec:<8} RMSE {rmse}")
    else:
        print("Not computed.")


def _fmt_mph(value: Optional[float]) -> str:
    return f"{value:.0f}" if value is not None else "n/a"


def print_observations_table(observations: list[dict]) -> None:
    """The detail table behind the summary stats above - one row per
    segment-direction that actually found a real sign, with all three
    sources' values side by side so each can be eyeballed directly rather
    than only seen as an aggregate percentage."""
    if not observations:
        print("\n(no segment-direction observations with a real sign found)")
        return
    print(f"\n{'Segment':<28}{'Dir':<9}{'Truth':>6}{'OSM':>6}{'HERE':>6}{'Model':>6}")
    for o in observations:
        model_mph = _source_value(o, None)
        print(
            f"{o['segment_id']:<28}{o['direction']:<9}"
            f"{_fmt_mph(o['ground_truth_mph']):>6}{_fmt_mph(o.get('speed_limit_osm_mph')):>6}"
            f"{_fmt_mph(o.get('speed_limit_here_mph')):>6}{_fmt_mph(model_mph):>6}"
        )


OBSERVATION_CSV_FIELDNAMES = [
    "segment_id", "direction", "street_name", "functional_class",
    "ground_truth_mph", "speed_limit_osm_mph", "speed_limit_here_mph", "model_mph",
    "osm_abs_diff", "here_abs_diff", "model_abs_diff",
    "matched_segment_id", "steps_walked", "sign_lat", "sign_lon", "streetview_url",
]


def _observation_row_for_export(o: dict) -> dict:
    """Flat, export-ready view of one observation, keyed exactly by
    OBSERVATION_CSV_FIELDNAMES - shared by write_observations_csv() and
    save_results_to_bigquery() for the same one-source-of-truth reason as
    _result_row_for_export() above."""
    truth = o["ground_truth_mph"]
    model_mph = _source_value(o, None)
    row = dict(o)
    row["model_mph"] = model_mph
    row["osm_abs_diff"] = abs(o["speed_limit_osm_mph"] - truth) if o.get("speed_limit_osm_mph") is not None else None
    row["here_abs_diff"] = abs(o["speed_limit_here_mph"] - truth) if o.get("speed_limit_here_mph") is not None else None
    row["model_abs_diff"] = abs(model_mph - truth) if model_mph is not None else None
    row["streetview_url"] = _streetview_url(o.get("sign_lat"), o.get("sign_lon"))
    return {k: row.get(k) for k in OBSERVATION_CSV_FIELDNAMES}


def write_observations_csv(path: Path, observations: list[dict]) -> None:
    """One row per segment-direction that actually found a real sign - the
    exact table _source_stats() computes its numbers from, made directly
    inspectable (every source's value AND its abs-diff from the real sign,
    side by side) instead of needing to reconstruct it from the per-segment
    CSV's separate forward_/backward_ columns by hand."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv_module.DictWriter(f, fieldnames=OBSERVATION_CSV_FIELDNAMES, extrasaction="ignore")
        writer.writeheader()
        for o in observations:
            row = _observation_row_for_export(o)
            # CSV wants "" for a missing abs-diff, not a literal "None" string.
            for key in ("osm_abs_diff", "here_abs_diff", "model_abs_diff"):
                if row[key] is None:
                    row[key] = ""
            writer.writerow(row)


def save_results_to_bigquery(
    project: str, run_id: str, config: dict, results: list[dict], observations: list[dict], *,
    client: "bigquery.Client", log=lambda msg: None,
) -> None:
    """Always called at the end of a run (CLI or web) - appends this run's
    segment-level results and segment-direction observations into two
    fixed, cross-run tables in `calc_tmp` (a scratch/staging dataset, not
    this app's own calc_out/calc_archive): calc_tmp.precision_sample_results
    and calc_tmp.precision_sample_observations. Every row carries run_id
    (the same <STATE>_<timestamp> label the output directory/filenames use)
    plus this run's config, so multiple runs over time accumulate into one
    queryable history instead of each run living in its own table.

    Both row shapes are already flat (see _result_row_for_export/
    _observation_row_for_export - the exact same shape as the CSV exports),
    so there's no nested-STRUCT schema-drift risk across appends. Schema is
    autodetected from the first load to each table (CREATE_IF_NEEDED) and
    ALLOW_FIELD_ADDITION is set so a future new column doesn't break the
    append - but autodetect from JSON can still misjudge a column's type if
    every row in a given batch happens to have it null; this is a scratch
    dataset, so that's an accepted, documented limitation rather than
    something this function works around with an explicit schema. Takes an
    already-constructed `client` - see
    sample_segments_weighted_by_length's docstring for why."""
    meta = {
        "run_id": run_id, "generated_at": config["generated_at"],
        "project": config["project"], "dataset": config["dataset"], "table": config["table"],
        "state": config["state"], "functional_class_lt": config["functional_class_lt"],
        "sample_size_requested": config["sample_size_requested"], "sample_size_actual": config["sample_size_actual"],
    }
    result_rows = [{**meta, **_result_row_for_export(r)} for r in results]
    bq_writer.submit(project, f"{project}.calc_tmp.precision_sample_results", result_rows, log=log)
    observation_rows = [{**meta, **_observation_row_for_export(o)} for o in observations]
    bq_writer.submit(project, f"{project}.calc_tmp.precision_sample_observations", observation_rows, log=log)
    road_sign_rows = [row for r in results for row in (r.get("road_sign_rows") or [])]
    bq_writer.submit(project, f"{project}.calc_out.road_signs", road_sign_rows, log=log)


def _append_rows_to_bigquery(client: "bigquery.Client", table_ref: str, rows: list[dict], log=lambda msg: None) -> None:
    if not rows:
        log(f"  No rows to append to {table_ref} - skipping.")
        return
    job_config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        autodetect=True,
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        create_disposition=bigquery.CreateDisposition.CREATE_IF_NEEDED,
        schema_update_options=[bigquery.SchemaUpdateOption.ALLOW_FIELD_ADDITION],
    )
    job = client.load_table_from_json(rows, table_ref, job_config=job_config)
    job.result()
    log(f"  Appended {len(rows)} row(s) to {table_ref}.")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--table", default=None, help="Table name (not dataset-qualified), e.g. speed_limits_CO_2026_08_details - "
                   "required unless --resume-from is given")
    p.add_argument("--state", default=None, help="Two-letter state code, e.g. CO - scopes the sample's domain AND "
                   "selects which maps.road_segments_<STATE> topology table to walk back through - "
                   "required unless --resume-from is given")
    p.add_argument("--functional-class-lt", type=int, default=None,
                   help="Only sample segments with functional_class < this value, e.g. 3 - required unless --resume-from is given")
    p.add_argument("--sample-size", type=int, default=None,
                   help=f"How many segments to sample (hard ceiling: {MAX_SAMPLE_SIZE}) - required unless --resume-from is given")
    p.add_argument("--sampling-method", choices=sorted(SAMPLING_METHODS), default=DEFAULT_SAMPLING_METHOD,
                   help="; ".join(f"{k} = {v}" for k, v in SAMPLING_METHODS.items()) + " (the per-state ones only matter with --state US)")
    p.add_argument("--resume-from", default=None, type=Path,
                   help="Continue a prior run that was interrupted (Ctrl+C, a crash, or an external quota wall) "
                        "instead of starting over: point this at that prior run's own output directory (or its "
                        "_checkpoint.json file directly). Already-finished segments are reused with zero new "
                        "Street View/Vision calls; only the remaining and previously-errored ones are "
                        "(re)processed. --table/--state/--functional-class-lt/--sample-size are read from the "
                        "prior run's own saved config and don't need to be given again.")
    p.add_argument("--max-walk-back", type=int, default=DEFAULT_MAX_WALK_BACK,
                   help=f"If a sampled segment has no sign of its own, how many segments to walk in EACH direction "
                        f"(forward and backward - see module docstring for why both) looking for one, before "
                        f"giving up on that direction (default: {DEFAULT_MAX_WALK_BACK})")
    p.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY,
                   help=f"How many sampled segments to process concurrently (default: {DEFAULT_CONCURRENCY}, max {MAX_CONCURRENCY}) "
                        f"- Street View calls are still globally throttled regardless of this value")
    p.add_argument("--tolerance-mph", type=float, default=0.0,
                   help="In addition to the exact-match rate (always reported), also report the rate each source "
                        "is within this many mph of the real sign (default: 0, i.e. same as exact)")
    p.add_argument("--project", default=DEFAULT_PROJECT, help=f"BigQuery project (default: {DEFAULT_PROJECT})")
    p.add_argument("--dataset", default=DEFAULT_DATASET, help=f"BigQuery dataset holding --table (default: {DEFAULT_DATASET})")
    p.add_argument("--out-dir", default="precision_sample_output", help="Directory to write Street View images and results into (default: ./precision_sample_output)")
    p.add_argument("--out-json", default=None, type=Path, help="Path for the full JSON results+stats file (default: <out-dir>/<run>/results.json)")
    p.add_argument("--out-csv", default=None, type=Path, help="Path for the flat per-segment CSV (default: <out-dir>/<run>/results.csv)")
    p.add_argument("--out-observations-csv", default=None, type=Path,
                   help="Path for the one-row-per-segment-direction CSV (every source's value + abs-diff from the "
                        "real sign, for just the observations with a sign found) - default: <out-dir>/<run>/observations.csv")
    p.add_argument("--walk-segment", action="store_true",
                   help="At each segment checked (sampled or walked-back), sample several positions along its full "
                        "length instead of just its centroid - same flag/meaning as find_bad_speed_limit.py")
    p.add_argument("--walk-segment-spacing-m", type=float, default=15.0, help="See find_bad_speed_limit.py --walk-segment-spacing-m (default: 15)")
    p.add_argument("--side-mode", choices=SIDE_MODES, default="center", help="See find_bad_speed_limit.py --side-mode (default: center)")
    p.add_argument("--side-offset-m", type=float, default=20.0, help="See find_bad_speed_limit.py --side-offset-m (default: 20)")
    p.add_argument("--auto-side-offset", action="store_true", help="See find_bad_speed_limit.py --auto-side-offset")
    p.add_argument("--headings", type=parse_headings, default=DEFAULT_HEADINGS,
                   help=f"Comma-separated headings to capture per position (default: {','.join(str(h) for h in DEFAULT_HEADINGS)})")
    p.add_argument("--headings-relative", action="store_true", help="See find_bad_speed_limit.py --headings-relative")
    p.add_argument("--fov", type=int, default=DEFAULT_FOV, help=f"Street View field of view, {MIN_FOV}-{MAX_FOV} (default: {DEFAULT_FOV})")
    p.add_argument("--keys-file", default=DEFAULT_KEYS_FILE, type=Path, help=f"KEY=VALUE file for API keys (default: {DEFAULT_KEYS_FILE})")
    return p.parse_args()


class SamplingError(ValueError):
    """Raised for any ordinary "bad input/no results" condition in
    run_precision_sample() - a caller (the CLI's main() or a Flask route)
    can catch this one type for a clean user-facing message, same as the
    pre-existing StreetViewAuthError/NoUsableApiKey for the auth case."""


_CHECKPOINT_FILENAME = "_checkpoint.json"


def _write_checkpoint(path: Path, *, config: dict, sampled_rows: list[dict], results: list[dict]) -> None:
    """Atomically overwrites the run's checkpoint file with the current
    sampled_rows + results-so-far (see load_checkpoint()/--resume-from
    below) - a write-to-a-temp-file-then-rename swap, so killing the
    process mid-write (exactly the scenario this exists to recover from)
    can never leave a half-written, unparseable checkpoint behind for the
    next run to choke on. Called after every segment finishes, not just
    once at the end - a run that's interrupted or hits an external quota
    wall partway through should never lose the real Street View/Vision
    work it already paid for and completed."""
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps({"config": config, "sampled_rows": sampled_rows, "results": results}, default=str))
    tmp_path.replace(path)
    gcs_cache_push(path)  # async mirror, so a run on an instance that gets replaced can still be resumed from GCS


def load_checkpoint(path: Path) -> dict:
    """Loads a prior (possibly partial) run's checkpoint - written
    incrementally by run_precision_sample() as `out_root/_checkpoint.json`
    (see _write_checkpoint) - so --resume-from can pick up where that run
    left off: the exact segments it sampled (no new BigQuery sampling
    query needed - re-running one would draw a different random sample),
    the config it ran with, and whatever results finished before it
    stopped (Ctrl+C, a crash, or an external quota wall). `path` may be
    the checkpoint file itself or that run's own output directory."""
    if path.is_dir():
        path = path / _CHECKPOINT_FILENAME
    return json.loads(path.read_text())


def run_precision_sample(
    *, project: str = DEFAULT_PROJECT, dataset: str = DEFAULT_DATASET,
    table: Optional[str] = None, state: Optional[str] = None,
    functional_class_lt: Optional[int] = None, sample_size: Optional[int] = None, sampling_method: str = DEFAULT_SAMPLING_METHOD,
    segment_ids: Optional[list[str]] = None, source_context: Optional[dict] = None,
    max_walk_back: int = DEFAULT_MAX_WALK_BACK, concurrency: int = DEFAULT_CONCURRENCY,
    tolerance_mph: float = 0.0,
    walk_segment: bool = False, walk_segment_spacing_m: float = 15.0,
    side_mode: str = "center", side_offset_m: float = 20.0, auto_side_offset: bool = False,
    headings: tuple[int, ...] = DEFAULT_HEADINGS, headings_relative: bool = False, fov: int = DEFAULT_FOV,
    api_key: str, out_root: Path, resume_from: Optional[Path] = None,
    out_json_path: Optional[Path] = None, out_csv_path: Optional[Path] = None, out_observations_csv_path: Optional[Path] = None,
    on_event=lambda event, **kw: None, log=lambda msg: None, cancel_event=None,
) -> dict:
    """The full pipeline (sample -> walk/check every segment -> stats ->
    write outputs -> always save to BigQuery), factored out of main() so
    both the CLI and a Flask background job can call it directly instead
    of main() being the only entry point. Raises SamplingError for a bad/
    empty-result input, and StreetViewAuthError/NoUsableApiKey unchanged
    for a broken key/billing (the caller decides how each should surface -
    main() turns both into a clean stderr message + exit code; a web job
    records the message on the job's own status instead).

    Pass `resume_from` (a prior run's output directory or its
    _checkpoint.json directly) to continue a run that was interrupted
    (Ctrl+C, a crash like the real macOS fork-safety one documented
    elsewhere in this module, or an external quota wall) instead of
    starting over: `table`/`state`/`functional_class_lt`/`sample_size`
    (and the rest of that prior run's config) are then read from the
    checkpoint itself - no need to pass them again - and NO new BigQuery
    sampling query runs at all, since re-running one would draw a
    different random sample (BigQuery's RAND() has no seed). Segments the
    prior run already finished with a real (non-"error") outcome are
    reused as-is, with zero new Street View/Vision calls; only the
    remaining and previously-errored segments are (re)processed. Explicit
    `table=`/`state=`/etc. arguments are ignored when resuming (a warning
    is logged if any were given) - the checkpoint is always authoritative,
    so a resumed run can't silently drift from what it's actually
    continuing.

    Pass `segment_ids` (and no `functional_class_lt`/`sample_size`) to
    check an EXPLICIT, caller-chosen list of segments instead of a random
    weighted draw - "generate a true quality comparison between the maps"
    for exactly a Model Registry Compare report's own filtered
    disagreements (see app.py's /models/compare/precision-check). Uses
    fetch_segments_by_ids() instead of sample_segments_weighted_by_length()
    for the one "sampling" step; every downstream step (walk/check each
    segment, stats, checkpoint/resume, BigQuery save) is unchanged, since
    both functions return the identical row shape. `source_context` is an
    arbitrary small dict (e.g. the originating compare pair's key_a/
    key_b/column) carried into `config`/the checkpoint purely for display -
    this function never interprets it.

    Pass `cancel_event` (a threading.Event) to let a caller stop the run
    early - "always offer a stop button for any process expected to be
    longer than 1 minute" (explicit), same mechanism
    batch_evaluator.run_batch's own _worker already uses. Checked only at
    the top of each segment's own processing (_process_sampled_segment) -
    a segment already being walked when cancel fires still finishes
    normally; only ones that hadn't started yet short-circuit into a
    cheap "cancelled" stub. Those stubs are excluded from
    prior_results_by_id on a later resume (same as "error") so they're
    actually retried, not silently treated as done.

    on_event(event, **kwargs) is called for progress reporting, same shape
    model_library.compare_models()'s own callback convention uses:
      - "resuming", resume_from=str, already_done=int, remaining=int: only
        when `resume_from` was given, before "start"
      - "sampling": about to run the sampling query (skipped when resuming)
      - "start", total=n: n segments sampled, about to start checking them
      - "segment_done", index=i, total=n, result=dict: one segment finished
        (fired once for each already-done segment carried over from a
        checkpoint too, so a resumed run's progress reporting still shows
        the full picture, not just newly-processed segments)
      - "population": about to compute the domain agree/disagree split
      - "saving_to_bigquery": about to append to calc_tmp
      - "done", payload=dict: the full return value, right before returning
    log(msg) is passed straight through to _process_sampled_segment() for
    its own internal per-step tracing (silent by default, same as before -
    main() passes log=print to preserve the CLI's old verbose output)."""
    if resume_from is not None:
        resume_checkpoint_path = resume_from if resume_from.name == _CHECKPOINT_FILENAME else resume_from / _CHECKPOINT_FILENAME
        checkpoint = load_checkpoint(resume_checkpoint_path)
        prior_config = checkpoint["config"]
        if table is not None or state is not None or functional_class_lt is not None or sample_size is not None or segment_ids is not None:
            log("Resuming: ignoring explicit table/state/functional_class_lt/sample_size/segment_ids - using the checkpoint's own config instead.")
        project, dataset, table = prior_config["project"], prior_config["dataset"], prior_config["table"]
        state, functional_class_lt = prior_config["state"], prior_config["functional_class_lt"]
        sample_size = prior_config["sample_size_requested"]
        sampling_method = prior_config.get("sampling_method", DEFAULT_SAMPLING_METHOD)   # runs saved before the option were pooled + length-weighted (A1)
        source_context = prior_config.get("source_context")
        segment_ids = None  # the checkpoint's own sampled_rows is authoritative - no re-fetch needed either way
        max_walk_back, tolerance_mph, concurrency = prior_config["max_walk_back"], prior_config["tolerance_mph"], prior_config["concurrency"]
        walk_segment, walk_segment_spacing_m = prior_config["walk_segment"], prior_config["walk_segment_spacing_m"]
        side_mode, side_offset_m, auto_side_offset = prior_config["side_mode"], prior_config["side_offset_m"], prior_config["auto_side_offset"]
        headings, headings_relative, fov = tuple(prior_config["headings"]), prior_config["headings_relative"], prior_config["fov"]
    elif segment_ids is not None:
        if table is None or state is None:
            raise SamplingError("table and state are required.")
        if not segment_ids:
            raise SamplingError("segment_ids must be a non-empty list.")
        segment_ids = segment_ids[:MAX_SAMPLE_SIZE]
        sample_size = len(segment_ids)
        functional_class_lt = None
        sampling_method = "explicit_ids"
    else:
        if table is None or state is None or functional_class_lt is None or sample_size is None:
            raise SamplingError("table, state, functional_class_lt, and sample_size are required unless resume_from or segment_ids is given.")

    _validate_identifier(project, PROJECT_RE, "project")
    _validate_identifier(dataset, DATASET_RE, "dataset")
    _validate_identifier(table, TABLE_RE, "table")
    _validate_identifier(state.upper(), STATE_RE, "state")
    if not (MIN_FOV <= fov <= MAX_FOV):
        raise SamplingError(f"fov must be between {MIN_FOV} and {MAX_FOV}.")
    if sample_size < 1:
        raise SamplingError("sample_size must be at least 1.")
    sample_size = min(sample_size, MAX_SAMPLE_SIZE)
    concurrency = max(1, min(concurrency, MAX_CONCURRENCY))
    max_walk_back = max(0, max_walk_back)
    out_root.mkdir(parents=True, exist_ok=True)

    # Before anything is sampled or paid for: GCS and BigQuery (read + write) must actually work.
    preflight.preflight(project, log=log, on_step=lambda msg: on_event("preflight", message=msg))

    # One shared BigQuery client for the whole run - NOT one per call. This
    # script can issue dozens of BigQuery calls per sampled segment
    # (topology lookup + up to 2 directions * max_walk_back neighbor
    # lookups), across `concurrency` worker threads at once; a fresh
    # bigquery.Client() per call was confirmed (via a real crash report) to
    # multiply how often a concurrent credential/mTLS subprocess check
    # races against gRPC's own background threads into a macOS fork-safety
    # crash ("multi-threaded process forked ... crashed on child side of
    # fork pre-exec"). bigquery.Client is documented safe for concurrent
    # use from multiple threads, so sharing one here is not a correctness
    # risk, just far fewer client/channel constructions.
    bq_client = bigquery.Client(project=project)

    if resume_from is not None:
        sampled_rows = checkpoint["sampled_rows"]
        # "error" (a real failure) and "cancelled" (never actually
        # attempted - see _process_sampled_segment's own cancel_event
        # short-circuit) both need to be retried on resume, never treated
        # as a legitimate finished result.
        prior_results_by_id = {r["segment_id"]: r for r in checkpoint["results"] if r.get("status") not in ("error", "cancelled")}
        on_event("resuming", resume_from=str(resume_checkpoint_path), already_done=len(prior_results_by_id), remaining=len(sampled_rows) - len(prior_results_by_id))
    elif segment_ids is not None:
        on_event("sampling")
        try:
            sampled_rows = fetch_segments_by_ids(project, dataset, table, segment_ids, client=bq_client)
        except Exception as e:
            raise SamplingError(f"Segment lookup query failed: {type(e).__name__}: {e}") from e
        if not sampled_rows:
            raise SamplingError("None of the given segment ids were found in that table.")
        prior_results_by_id = {}
    else:
        on_event("sampling")
        try:
            sampled_rows = sample_segments_weighted_by_length(
                project, dataset, table, state=state, functional_class_lt=functional_class_lt, sample_size=sample_size,
                client=bq_client, method=sampling_method,
            )
        except Exception as e:
            raise SamplingError(f"Sampling query failed: {type(e).__name__}: {e}") from e
        if not sampled_rows:
            raise SamplingError("No segments matched the sampling criteria (check state/functional_class_lt/table).")
        prior_results_by_id = {}

    vision_client = vision.ImageAnnotatorClient()
    reset_api_call_counts()
    n = len(sampled_rows)
    on_event("start", total=n)

    run_id = f"{state.upper()}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    config = {
        "project": project, "dataset": dataset, "table": table, "state": state.upper(),
        "functional_class_lt": functional_class_lt,
        "sample_size_requested": sample_size, "sample_size_actual": len(sampled_rows), "sampling_method": sampling_method,
        "source_context": source_context,  # e.g. {"origin": "compare", "key_a":..., "key_b":..., "column":...} - display only, see this function's own docstring
        "max_walk_back": max_walk_back, "tolerance_mph": tolerance_mph, "concurrency": concurrency,
        "walk_segment": walk_segment, "walk_segment_spacing_m": walk_segment_spacing_m,
        "side_mode": side_mode, "side_offset_m": side_offset_m, "auto_side_offset": auto_side_offset,
        "headings": list(headings), "headings_relative": headings_relative, "fov": fov,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    checkpoint_path = out_root / _CHECKPOINT_FILENAME

    # Replay already-done results first (carried over from a checkpoint),
    # in original sample order, before any newly-finished one - so a
    # resumed run's own on_event progress reporting (and the checkpoint
    # this invocation writes) reflects the full picture immediately, not
    # just whatever gets (re)processed this time.
    results: list[dict] = []
    for row in sampled_rows:
        prior_result = prior_results_by_id.get(row["here_segment_id"])
        if prior_result is not None:
            results.append(prior_result)
            on_event("segment_done", index=len(results), total=n, result=prior_result)
    if results:
        _write_checkpoint(checkpoint_path, config=config, sampled_rows=sampled_rows, results=results)

    pending = [(i, row) for i, row in enumerate(sampled_rows) if row["here_segment_id"] not in prior_results_by_id]
    monitor = preflight.HealthMonitor(project, log=log).start()
    try:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {
                pool.submit(
                    _process_sampled_segment, i, n, row,
                    project=project, dataset=dataset, table=table, state=state,
                    max_walk_back=max_walk_back, api_key=api_key, vision_client=vision_client, bq_client=bq_client, out_root=out_root,
                    walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
                    side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
                    headings=headings, headings_relative=headings_relative, fov=fov,
                    log=log, cancel_event=cancel_event,
                ): (i, row)
                for i, row in pending
            }
            for fut in as_completed(futures):
                i, row = futures[fut]
                try:
                    result = fut.result()
                except (StreetViewAuthError, NoUsableApiKey):
                    # A broken API key/billing/auth error isn't specific to
                    # this one segment - every other worker is about to hit
                    # the exact same thing. Cancel whatever hasn't started
                    # yet and re-raise to the caller instead of quietly
                    # logging up to `sample_size` identical "error" results
                    # while burning through the rest of the sample. Whatever
                    # already finished (this segment's own siblings, plus
                    # anything carried over from a checkpoint) is still safely
                    # on disk via the checkpoint written after each one below,
                    # so --resume-from can pick this exact point back up.
                    for other_fut in futures:
                        other_fut.cancel()
                    wait_for_gcs_uploads()
                    raise
                except Exception as e:
                    result = {
                        "segment_id": row["here_segment_id"], "status": "error",
                        "found_on_segment": False, "forward": None, "backward": None, "ground_truth_mph": None,
                        "note": f"{type(e).__name__}: {e}",
                    }
                results.append(result)
                on_event("segment_done", index=len(results), total=n, result=result)
                _write_checkpoint(checkpoint_path, config=config, sampled_rows=sampled_rows, results=results)
            if monitor.stop_event.is_set():
                # GCS or BigQuery went away mid-run: stop spending. This result and everything before it is already in
                # the checkpoint just written; segments still in flight finish on their own and are simply not recorded.
                for other_fut in futures:
                    other_fut.cancel()
                wait_for_gcs_uploads()
                raise preflight.RunPaused(f"Paused after {len(results)}/{n} segments: {monitor.reason}")
    finally:
        monitor.stop()

    # Drain every still-in-flight async GCS image upload (gcs_cache_push
    # inside _process_one_candidate) before computing/writing final
    # outputs - "async" means not blocking the per-segment hot path, never
    # "may still be running when this function returns its results".
    wait_for_gcs_uploads()

    obs = _observations(results)
    stats = compute_precision_stats(results, obs, tolerance_mph=tolerance_mph)
    api_calls = get_api_call_counts()

    on_event("population")
    try:
        population = population_agreement_counts(project, dataset, table, state=state, functional_class_lt=functional_class_lt, client=bq_client)
        inferred_precision = infer_overall_precision(population, stats)
        inferred_metrics = infer_overall_metrics(population, stats)
        population_error = None
    except Exception as e:
        population = None
        inferred_precision = None
        inferred_metrics = None
        population_error = f"{type(e).__name__}: {e}"
        log(f"WARNING: could not compute the domain agree/disagree population split: {population_error}")

    payload = {
        "run_id": run_id, "config": config, "api_calls": api_calls, "results": results, "observations": obs, "stats": stats,
        "population": population, "inferred_precision": inferred_precision, "inferred_metrics": inferred_metrics,
        "population_error": population_error,
    }

    out_json_path = out_json_path or (out_root / "results.json")
    out_csv_path = out_csv_path or (out_root / "results.csv")
    out_observations_csv_path = out_observations_csv_path or (out_root / "observations.csv")
    out_json_path.write_text(json.dumps(payload, indent=2, default=str))
    write_results_csv(out_csv_path, results)
    write_observations_csv(out_observations_csv_path, obs)
    payload["output_files"] = {"json": str(out_json_path), "csv": str(out_csv_path), "observations_csv": str(out_observations_csv_path)}

    on_event("saving_to_bigquery")
    try:
        save_results_to_bigquery(project, run_id, config, results, obs, client=bq_client, log=log)
        payload["bigquery_saved"] = True  # queued: the load itself runs in the background and is retried on the next start if it fails
    except Exception as e:
        log(f"WARNING: failed to queue results for BigQuery: {type(e).__name__}: {e}")
        payload["bigquery_saved"] = False
        payload["bigquery_error"] = f"{type(e).__name__}: {e}"

    on_event("done", payload=payload)
    return payload


def _format_segment_outcome(result: dict) -> str:
    """The same per-segment one-line detail main() has always printed -
    factored out so the CLI's on_event callback can reuse it verbatim."""
    if result["status"] == "error":
        # A worker actually raised - don't let this read as an ordinary
        # "checked thoroughly, found nothing" outcome (real bug caught in
        # practice: this used to fall through to the "no sign" branch
        # below, silently hiding the real exception message that's still
        # saved in result["note"] either way).
        return result.get("note", "unknown error")
    if result.get("found_on_segment"):
        return f"{result['ground_truth_mph']} mph (both directions)"
    fwd, bwd = result.get("forward") or {}, result.get("backward") or {}
    bits = []
    if fwd.get("found"):
        bits.append(f"forward={fwd['ground_truth_mph']} mph")
    if bwd.get("found"):
        bits.append(f"backward={bwd['ground_truth_mph']} mph")
    return ", ".join(bits) if bits else "no sign"


def main() -> int:
    args = parse_args()
    bq_writer.replay_pending(print)

    load_keys_file(args.keys_file)
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not api_key or api_key == "your-key-here":
        print(f"ERROR: No usable GOOGLE_MAPS_API_KEY. Set it in the environment, or add a line "
              f"GOOGLE_MAPS_API_KEY=... to {args.keys_file}.", file=sys.stderr)
        return 1

    if args.resume_from is None:
        missing = [flag for flag, val in [
            ("--table", args.table), ("--state", args.state),
            ("--functional-class-lt", args.functional_class_lt), ("--sample-size", args.sample_size),
        ] if val is None]
        if missing:
            print(f"ERROR: {', '.join(missing)} required (or pass --resume-from to continue a prior run).", file=sys.stderr)
            return 1
        if args.sample_size > MAX_SAMPLE_SIZE:
            print(f"Note: --sample-size {args.sample_size} exceeds the hard ceiling of {MAX_SAMPLE_SIZE} - clamped.")
        run_label = f"{args.state.upper()}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    else:
        run_label = f"resume_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    out_root = Path(args.out_dir) / run_label

    def on_event(event, **kw):
        if event == "resuming":
            print(f"Resuming from {kw['resume_from']}: {kw['already_done']} segment(s) already done (reused, no new "
                  f"API calls), {kw['remaining']} remaining...")
        elif event == "sampling":
            print(f"Sampling {min(args.sample_size, MAX_SAMPLE_SIZE)} segment(s) from `{args.project}.{args.dataset}.{args.table}` "
                  f"(state={args.state.upper()}, functional_class<{args.functional_class_lt}), weighted by segment length...")
        elif event == "start":
            print(f"{kw['total']} segment(s) total. Looking for speed-limit signs "
                  f"(walking up to {max(0, args.max_walk_back)} segment(s) in each direction when a sampled segment has none)...\n")
        elif event == "segment_done":
            result = kw["result"]
            print(f"  [{kw['index']}/{kw['total']}] {result.get('segment_id')}: {result['status']} ({_format_segment_outcome(result)})")
        elif event == "population":
            print("\nComputing the domain's agree/disagree population split (for the inferred overall precision below)...")

    try:
        payload = run_precision_sample(
            project=args.project, dataset=args.dataset, table=args.table, state=args.state,
            functional_class_lt=args.functional_class_lt, sample_size=args.sample_size, sampling_method=args.sampling_method,
            max_walk_back=args.max_walk_back, concurrency=args.concurrency, tolerance_mph=args.tolerance_mph,
            walk_segment=args.walk_segment, walk_segment_spacing_m=args.walk_segment_spacing_m,
            side_mode=args.side_mode, side_offset_m=args.side_offset_m, auto_side_offset=args.auto_side_offset,
            headings=args.headings, headings_relative=args.headings_relative, fov=args.fov,
            api_key=api_key, out_root=out_root, resume_from=args.resume_from,
            out_json_path=args.out_json, out_csv_path=args.out_csv, out_observations_csv_path=args.out_observations_csv,
            on_event=on_event, log=print,
        )
    except SamplingError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except StreetViewAuthError as e:
        print(f"\nERROR: {e}\nThis means the API key/billing/API-enablement is broken, not that there's no "
              f"imagery. Check GOOGLE_MAPS_API_KEY and that billing/Street View Static API are enabled.", file=sys.stderr)
        return 1
    except NoUsableApiKey as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        return 1

    print_report(payload["stats"], payload["api_calls"], payload.get("population"), payload.get("inferred_precision"), payload.get("population_error"), payload.get("inferred_metrics"))
    print_observations_table(payload["observations"])
    print(f"\nFull results: {payload['output_files']['json']}")
    print(f"CSV (per segment): {payload['output_files']['csv']}")
    print(f"CSV (per segment-direction observation, the table above): {payload['output_files']['observations_csv']}")
    if args.resume_from is not None:
        print(f"Images (new segments only this run): {out_root}")
        print(f"Images for carried-over segments: still under wherever {args.resume_from} pointed to - unchanged.")
    else:
        print(f"Images: {out_root}")
    print(f"Checkpoint (for --resume-from, if this run itself ever needs to be continued): {out_root / _CHECKPOINT_FILENAME}")
    if payload.get("bigquery_saved"):
        print(f"Queued for BigQuery (background, retried on next start if it fails): calc_tmp.precision_sample_results / calc_tmp.precision_sample_observations (run_id={payload['run_id']})")
    else:
        print(f"WARNING: could not save to BigQuery: {payload.get('bigquery_error')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
