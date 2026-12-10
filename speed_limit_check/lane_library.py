"""Lanes model support for the Model Registry Compare sidebar and the new
/lanes page - "turn on the Lanes model... compare lanes models for July
and October 2026, visualize a selected model (fc/state), and visualize
differences between models" (explicit ask, after the sidebar's existing
speed-limits cross-period compare feature was built).

Unlike speed limits, there is NO lanes model registry - no
calc_archive-style archive table, no calc.model_registry_* procedures
(confirmed via calc.INFORMATION_SCHEMA.ROUTINES: every "lane" routine
that exists is part of the lanes PRODUCTION PIPELINE itself -
calc.detect_lanes*/calc.prod_lanes*/calc.lanes_full_pipeline/etc - not a
registry or compare API). Archival here is just plain dated table-name
suffixes in `calc_out`, confirmed live via INFORMATION_SCHEMA.TABLES:
`lanes_features_<ST>` (the live/current table) plus
`lanes_features_<ST>_<YYYY>_<MM>` snapshots. States covered today: CO,
IL, NC, ND (not nationwide) - and only CO (2026-06 + 2026-07) and ND
(2026-07 + 2026-10) currently have two dated periods to actually compare;
IL and NC have one snapshot each so far, nothing to diff yet.

`lanes_features_<ST>[_<YYYY>_<MM>]` is the one table this module
compares/visualizes - one row per (here_segment_id, direction) carrying
the model's headline output, `number_of_lanes`. Confirmed live: exactly
matches the row counts given for ND (105,580 Jul / 120,186 Oct), no NULL
number_of_lanes, direction is 0/1. Per explicit instruction, this is the
only comparable metric wired up here - the other 5 lanes table families
(`lanes_feature_details_*` with per-lane `lane_geom` geometry,
`lanes_feature(s)_static(_details)_*` with daily traffic-count/speed
aggregates, `lanes_feature(s)_dynamic(_details)_*` with a 17M-row, for ND
alone, 15-min time series) aren't wired into compare/visualize here -
extend this module's own functions (not a parallel copy) if that's ever
needed, and update this docstring.

`here_segment_id` joins 1:1 to `maps.road_segments_<ST>.id` - confirmed
live (every lanes_features_ND row matched) - that table, not any lanes
table, is where `functional_class`/`shape_geom`/`street_name` live, so
every fc-filtered or mapped query here joins it in.

Reuses model_library.py's ModelEntry/PairResult/ModelComparisonResult/
StateEntry/PeriodEntry shapes directly rather than inventing lanes-
specific ones - a lanes "model" is just a ModelEntry with a fixed tag
(LANES_TAG - there's no per-period variant the way speed limits has
multiple archived tags per period) and archived_details_table pointed at
the resolved lanes_features table. This is what lets the EXISTING
sidebar frontend (state -> period(s) -> 2-3 models -> column -> compare,
plus the per-pair "plot on map" feature) work for lanes with no frontend
change beyond a model_type picker - see app.py's /models/* routes for the
dispatch and _model_library_sidebar.html for the picker.

Every real query this module runs is a plain JOIN it builds itself
(never an opaque stored procedure the way speed limits' compare_models()
has to work around) - which means, unlike that one, a pre-flight dry-run
cost estimate IS always possible here, gated the same $10-confirm way
every other real ad-hoc query in this app is
(bq_sql_console.COST_CONFIRMATION_THRESHOLD_USD, reused rather than a
second threshold)."""
from __future__ import annotations

import dataclasses
import json
import re
import time
from typing import Optional

from google.api_core.exceptions import GoogleAPICallError
from google.cloud import bigquery

import bq_cache
from bq_sql_console import COST_CONFIRMATION_THRESHOLD_USD
from model_library import (
    ModelComparisonResult,
    ModelEntry,
    PairResult,
    PeriodEntry,
    StateEntry,
    job_progress_fraction,
    bytes_to_gb_cost,
)

LANES_DATASET = "calc_out"
MAPS_DATASET = "maps"
LANES_TAG = "lanes"  # the one synthetic ModelEntry.tag every lanes "model" uses - see module docstring
LANES_METRIC_COLUMN = "number_of_lanes"

_LANES_LIVE_RE = re.compile(r"^lanes_features_([A-Z]{2})$")
_LANES_DATED_RE = re.compile(r"^lanes_features_([A-Z]{2})_(\d{4})_(\d{2})$")

MAP_POINTS_DEFAULT_LIMIT = 1000
VISUALIZE_DEFAULT_LIMIT = 500
# A hard technical ceiling even when the caller asks for "uncapped" - same
# rationale as model_library.MAP_POINTS_HARD_CAP (Leaflet markers aren't
# clustered here, so tens of thousands would hang the browser regardless
# of query cost).
MAP_POINTS_HARD_CAP = 20000

# number_of_lanes differences are small integers in practice - a fixed
# "0/1/2/3+" bucket reads better here than speed limits' mph-sized
# buckets (_DIFF_BUCKET_LABELS in model_library.py) would.
_DIFF_BUCKET_LABELS = ["0", "1", "2", "3+"]


def _diff_bucket(d: int) -> str:
    if d <= 0:
        return "0"
    if d == 1:
        return "1"
    if d == 2:
        return "2"
    return "3+"


@dataclasses.dataclass
class _LanesTableRef:
    state: str
    year_num: Optional[int]  # None means the live/undated table
    month_num: Optional[int]
    table_name: str


def _list_lanes_feature_tables(project: str) -> list[_LanesTableRef]:
    """Every lanes_features_<ST>[_<YYYY>_<MM>] table that currently
    exists - fetches every table name in calc_out (one cheap metadata
    query, same INFORMATION_SCHEMA.TABLES pattern quality_metrics.py
    already uses for its own live table discovery) rather than a LIKE
    filter, so there's no SQL-escaping footgun to get the exact
    "lanes_features_<ST>" prefix (not "lanes_features_static_<ST>"/
    "lanes_features_dynamic_<ST>", which share the same string prefix)
    right - the regexes below are the real, precise filter."""
    rows = list(bigquery.Client(project=project).query(
        f"SELECT table_name FROM `{project}.{LANES_DATASET}`.INFORMATION_SCHEMA.TABLES",
    ).result())
    out = []
    for r in rows:
        name = r.table_name
        if not name.startswith("lanes_features_"):
            continue
        m = _LANES_DATED_RE.match(name)
        if m:
            out.append(_LanesTableRef(state=m.group(1), year_num=int(m.group(2)), month_num=int(m.group(3)), table_name=name))
            continue
        m = _LANES_LIVE_RE.match(name)
        if m:
            out.append(_LanesTableRef(state=m.group(1), year_num=None, month_num=None, table_name=name))
    return out


def list_lanes_states(project: str) -> list[StateEntry]:
    """Step 1 for lanes - every state with at least one DATED snapshot to
    compare. A state with only a live table and no snapshot yet has
    nothing for step 2 to list, so it's excluded here rather than shown
    with 0 periods - same "don't list something useless" principle
    model_library.list_tags() already applies for speed limits."""
    refs = _list_lanes_feature_tables(project)
    counts: dict[str, int] = {}
    for ref in refs:
        if ref.year_num is not None:
            counts[ref.state] = counts.get(ref.state, 0) + 1
    return [StateEntry(state=s, run_count=n) for s, n in sorted(counts.items())]


def list_lanes_periods(project: str, state: str) -> list[PeriodEntry]:
    """Step 2 for lanes - every dated snapshot for one state.
    PeriodEntry.tag_count is always 1 here (lanes has no per-period tag/
    variant dimension the way speed limits does) - kept only so
    PeriodEntry.to_json()'s existing shape needs no special-casing; the
    frontend no longer gates on tag_count>=2 anyway (see
    _model_library_sidebar.html's own cross-period-compare history)."""
    refs = _list_lanes_feature_tables(project)
    periods = sorted({(r.year_num, r.month_num) for r in refs if r.state == state and r.year_num is not None})
    return [PeriodEntry(year_num=y, month_num=m, tag_count=1) for y, m in periods]


def list_lanes_tags(project: str, state: str, year_num: int, month_num: int) -> list[ModelEntry]:
    """Step 3 for lanes - always exactly one synthetic ModelEntry (tag=
    LANES_TAG) per period, since there's no per-period tag/variant
    concept the way speed limits has multiple archived tags. Mirrors
    model_library.list_tags()'s own signature/return shape exactly, so
    app.py's /models/tags and _resolve_models_by_keys can dispatch to
    either with no special-casing downstream. An empty list (not an
    error) when the dated table no longer exists - same "a registry
    entry is a claim, not a guarantee" caution list_tags() applies."""
    table_name = f"lanes_features_{state}_{year_num}_{month_num:02d}"
    client = bigquery.Client(project=project)
    try:
        table = client.get_table(f"{project}.{LANES_DATASET}.{table_name}")
    except Exception:
        return []
    return [ModelEntry(
        tag=LANES_TAG, state=state, year_num=year_num, month_num=month_num,
        rows_total=table.num_rows, archived_plain_table=None,
        archived_details_table=f"{LANES_DATASET}.{table_name}", archived_at=None,
        predictions=None, errors=None, grievous_errors=None, is_backup=False,
    )]


def list_lanes_common_columns(entries: list[ModelEntry]) -> list[str]:
    """Always just [LANES_METRIC_COLUMN] - lanes_features_<ST> has
    exactly one comparable numeric output per explicit instruction (see
    module docstring). No BigQuery call needed here, unlike the speed-
    limits version - there's nothing to discover."""
    if not entries or any(not e.archived_details_table for e in entries):
        return []
    return [LANES_METRIC_COLUMN]


def _run_cost_gated_query(project: str, sql: str, params: list, confirmed: bool):
    """Dry-run-estimates `sql` first, then (once cheap enough or
    confirmed) runs it - shared by every real query this module issues,
    so the estimate-then-maybe-run shape and the $10 threshold live in
    exactly one place. Returns (kind, gb, cost_usd, rows_or_bq_error):
      ("error", None, None, bq_error_str)
      ("cost_estimate", gb, cost_usd, None)
      ("results", gb, cost_usd, rows)
    The dry run's own bytes_processed is reported as the real cost too
    (not a second post-execution bytes_billed lookup) - valid here
    specifically because every query this module builds is a plain JOIN,
    no dynamic SQL, so a dry run of it is an exact prediction of what
    running it actually costs (same assumption
    bq_sql_console.run_sql_console() already relies on for its own plain
    SELECT/WITH queries)."""
    client = bigquery.Client(project=project)
    try:
        dry_job = client.query(sql, job_config=bigquery.QueryJobConfig(
            query_parameters=params, dry_run=True, use_query_cache=False))
    except GoogleAPICallError as e:
        return "error", None, None, str(e)
    gb, cost_usd = bytes_to_gb_cost(dry_job.total_bytes_processed or 0)
    if not confirmed and cost_usd > COST_CONFIRMATION_THRESHOLD_USD:
        return "cost_estimate", gb, cost_usd, None
    try:
        job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
        rows = list(job.result())
    except GoogleAPICallError as e:
        return "error", None, None, str(e)
    return "results", gb, cost_usd, rows


def _lanes_pair_join_sql(project: str, entry_a: ModelEntry, entry_b: ModelEntry) -> str:
    """The plain JOIN compare_lanes_pairs() needs - on (here_segment_id,
    direction), the pair's own two already-resolved table refs (never
    user-controlled strings - see ModelEntry.key's docstring), so no
    query parameters are needed here at all."""
    ds_a, tbl_a = entry_a.archived_details_table.split(".", 1)
    ds_b, tbl_b = entry_b.archived_details_table.split(".", 1)
    return f"""
        SELECT a.here_segment_id AS here_segment_id, a.direction AS direction,
               a.number_of_lanes AS value_a, b.number_of_lanes AS value_b
        FROM `{project}.{ds_a}.{tbl_a}` AS a
        JOIN `{project}.{ds_b}.{tbl_b}` AS b
          ON a.here_segment_id = b.here_segment_id AND a.direction = b.direction
    """


def _lookup_lanes_sample_metadata(project: str, state: str, segment_ids: list[str]) -> tuple[dict, int]:
    """street_name/functional_class/centroid lat-lon for a BOUNDED set of
    segment ids (the sampled disagreements only) - looked up from
    maps.road_segments_<state>, since lanes_features_<ST> itself carries
    neither (see module docstring). Same shape
    model_library._pair_sample_sql's own join-in-the-metadata-directly
    approach uses, just as a standalone lookup rather than columns
    selected alongside the join itself - lanes' own compare path still
    streams every joined row in Python (see _collect_lanes_pair_result
    below), unlike speed limits' now-SQL-side aggregate, since lanes'
    tables are small enough (hundreds of thousands of rows, not tens of
    millions) that this hasn't been the reported bottleneck."""
    if not segment_ids:
        return {}, 0
    client = bigquery.Client(project=project)
    job = client.query(
        f"""
        SELECT id AS here_segment_id, street_name, functional_class,
               ST_Y(ST_CENTROID(shape_geom)) AS lat, ST_X(ST_CENTROID(shape_geom)) AS lon
        FROM `{project}.{MAPS_DATASET}.road_segments_{state}`
        WHERE id IN UNNEST(@p_ids)
        """,
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ArrayQueryParameter("p_ids", "STRING", segment_ids),
        ]),
    )
    rows = list(job.result())
    return {r.here_segment_id: r for r in rows}, (job.total_bytes_billed or 0)


def _collect_lanes_pair_result(job: bigquery.QueryJob, project: str, entry_a: ModelEntry, entry_b: ModelEntry) -> PairResult:
    """Streams the join job's RowIterator, keeping only running totals -
    "aggregate, don't materialize" over Python rather than SQL-side (see
    _lookup_lanes_sample_metadata's own docstring on why this is fine for
    lanes' much smaller tables, unlike speed limits' model_library.py,
    which moved this same aggregation into SQL itself). Each row is one
    (here_segment_id, direction) - a segment can disagree in one
    direction but not the other, so the same segment_id can legitimately
    appear twice in the sample below; `direction` is carried through so
    that reads as two distinct, real observations, not a duplicate."""
    total = 0
    agree = 0
    diff_sum = 0.0
    diff_count = 0
    histogram = {label: 0 for label in _DIFF_BUCKET_LABELS}
    disagreements: list[tuple[str, int, int, int]] = []  # (here_segment_id, direction, value_a, value_b)

    for row in job.result():
        total += 1
        va, vb = row.value_a, row.value_b
        if va is None or vb is None:
            continue
        d = abs(va - vb)
        if va == vb:
            agree += 1
        elif len(disagreements) < 200:
            disagreements.append((row.here_segment_id, row.direction, va, vb))
        diff_sum += d
        diff_count += 1
        histogram[_diff_bucket(d)] += 1

    avg_abs_diff = round(diff_sum / diff_count, 2) if diff_count else None
    meta, meta_bytes_billed = _lookup_lanes_sample_metadata(
        project, entry_a.state, sorted({seg_id for seg_id, _, _, _ in disagreements}),
    )
    sample = []
    for seg_id, direction, va, vb in disagreements:
        m = meta.get(seg_id)
        sample.append({
            "segment_id": seg_id, "direction": direction, "value_a": va, "value_b": vb, "abs_diff": abs(va - vb),
            "street_name": m.street_name if m else None,
            "functional_class": m.functional_class if m else None,
            "lat": m.lat if m else None, "lon": m.lon if m else None,
        })

    return PairResult(
        tag_a=entry_a.tag, tag_b=entry_b.tag, total_segments=total, agree_count=agree,
        avg_abs_diff=avg_abs_diff, bytes_billed=(job.total_bytes_billed or 0) + meta_bytes_billed,
        histogram=histogram, sample=sample, key_a=entry_a.key, key_b=entry_b.key,
    )


def _lanes_pair_cache_key(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> Optional[str]:
    """Same invalidate-on-re-archive caching strategy as
    model_library._pair_cache_key - see its own docstring. Lanes tables
    are dated snapshots the same way speed-limits archives are, so the
    same "a table name is stable but the physical table behind it isn't
    always" caveat applies here too."""
    client = bigquery.Client(project=project)
    mtimes = []
    for table_ref in (entry_a.archived_details_table, entry_b.archived_details_table):
        ds, tbl = table_ref.split(".", 1)
        try:
            mtimes.append(client.get_table(f"{project}.{ds}.{tbl}").modified.isoformat())
        except Exception:
            return None
    return bq_cache.cache_key("lanes_compare_pair", column, entry_a.key, entry_b.key, *mtimes)


def _cached_lanes_pair_result(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> Optional[PairResult]:
    key = _lanes_pair_cache_key(project, column, entry_a, entry_b)
    if key is None:
        return None
    path = bq_cache.CACHE_ROOT / f"{key}.json"
    if not bq_cache.gcs_cache_pull(path):
        return None
    try:
        return PairResult.from_cached_json(json.loads(path.read_text()))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, KeyError):
        return None


def _store_cached_lanes_pair_result(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry, pair: PairResult) -> None:
    key = _lanes_pair_cache_key(project, column, entry_a, entry_b)
    if key is None:
        return
    path = bq_cache.CACHE_ROOT / f"{key}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pair.to_json(), default=str))
        bq_cache.gcs_cache_push(path)
    except OSError:
        pass  # caching is an optimization - never fail the comparison over it


def compare_lanes_pairs(
    project: str, column: str, entries: list[ModelEntry],
    log=lambda msg: None, on_event=lambda event, **kw: None,
) -> ModelComparisonResult:
    """Lanes' own compare_models() equivalent - same on_event protocol
    (including "pair_cached" and bytes_update's "progress" field - see
    model_library.compare_models()'s own docstring) and
    ModelComparisonResult/PairResult output shape, so app.py's
    _run_compare_job and the sidebar's existing polling/rendering work
    unchanged for lanes pairs too (`column` is accepted only for that
    signature parity - it's always LANES_METRIC_COLUMN in practice,
    already enforced by list_lanes_common_columns()). Real difference
    underneath: lanes has no compare procedure to call, so this runs a
    plain JOIN per pair, polling its in-progress total_bytes_processed
    the same way compare_models() does for a live cost estimate - and,
    same as that one, checks a cache (keyed by both tables' own
    `modified` timestamps) before ever submitting that JOIN."""
    missing = [e.label for e in entries if not e.archived_details_table]
    if missing:
        return ModelComparisonResult(kind="error", bq_error=f"No archived table for: {', '.join(missing)}.")

    pair_indices = [(i, j) for i in range(len(entries)) for j in range(i + 1, len(entries))]
    on_event("start", pairs_total=len(pair_indices))

    pairs = []
    total_bytes_billed = 0
    client = bigquery.Client(project=project)
    for idx, (i, j) in enumerate(pair_indices):
        entry_a, entry_b = entries[i], entries[j]
        on_event(
            "pair_started", index=idx, tag_a=entry_a.tag, tag_b=entry_b.tag,
            year_a=entry_a.year_num, month_a=entry_a.month_num,
            year_b=entry_b.year_num, month_b=entry_b.month_num,
        )
        try:
            cached = _cached_lanes_pair_result(project, column, entry_a, entry_b)
            if cached is not None:
                pair = cached
                on_event("pair_cached", index=idx)
            else:
                sql = _lanes_pair_join_sql(project, entry_a, entry_b)
                job = client.query(sql)
                while True:
                    job.reload()
                    progress = job_progress_fraction(job)
                    on_event("bytes_update", index=idx, bytes_processed=job.total_bytes_processed or 0, progress=progress)
                    if job.done():
                        break
                    time.sleep(1.0)
                pair = _collect_lanes_pair_result(job, project, entry_a, entry_b)
                _store_cached_lanes_pair_result(project, column, entry_a, entry_b, pair)
        except GoogleAPICallError as e:
            log(f"Lanes comparison failed on {entry_a.label} vs {entry_b.label}: {e}")
            return ModelComparisonResult(kind="error", bq_error=str(e))
        total_bytes_billed += pair.bytes_billed
        pairs.append(pair)
        on_event("pair_done", index=idx, pair=pair)

    gb, cost_usd = bytes_to_gb_cost(total_bytes_billed)
    log(f"Compared lanes {[e.key for e in entries]} ({gb:.3f} GB, ${cost_usd:.4f} actual)")
    on_event("done", gb=gb, cost_usd=cost_usd)
    return ModelComparisonResult(kind="results", gb=gb, cost_usd=cost_usd, pairs=pairs)


def fetch_lanes_pair_disagreement_map(
    project: str, entry_a: ModelEntry, entry_b: ModelEntry,
    max_functional_class: Optional[float] = None, min_abs_diff: Optional[float] = None,
    direction: Optional[int] = None, limit: Optional[int] = None, confirmed: bool = False,
) -> dict:
    """Lanes' own version of model_library.fetch_pair_disagreement_map -
    "plot the differences on a map, filtered by fc/magnitude" for a
    lanes pair, same output shape so the sidebar's existing per-pair map
    UI (renderPairMapResults) needs no change to render it. Joins in
    maps.road_segments_<state> for functional_class/geometry, since
    lanes_features_<ST> itself has neither. `direction` has no speed-
    limits equivalent (that model has no per-direction dimension) - only
    the full-page Compare map's lanes mode exposes it."""
    if not entry_a.archived_details_table or not entry_b.archived_details_table:
        return {"kind": "error", "bq_error": "Missing archived table for one of the selected lanes models."}
    if entry_a.state != entry_b.state:
        return {"kind": "error", "bq_error": "Both lanes models being compared must be from the same state."}

    row_limit = MAP_POINTS_HARD_CAP if limit is None else max(1, min(int(limit), MAP_POINTS_HARD_CAP))
    ds_a, tbl_a = entry_a.archived_details_table.split(".", 1)
    ds_b, tbl_b = entry_b.archived_details_table.split(".", 1)

    where = ["a.number_of_lanes IS NOT NULL", "b.number_of_lanes IS NOT NULL", "a.number_of_lanes != b.number_of_lanes"]
    params = [bigquery.ScalarQueryParameter("p_limit", "INT64", row_limit + 1)]
    if max_functional_class is not None:
        where.append("r.functional_class <= @p_max_fc")
        params.append(bigquery.ScalarQueryParameter("p_max_fc", "FLOAT64", max_functional_class))
    if min_abs_diff is not None:
        where.append("ABS(a.number_of_lanes - b.number_of_lanes) >= @p_min_diff")
        params.append(bigquery.ScalarQueryParameter("p_min_diff", "FLOAT64", min_abs_diff))
    if direction is not None:
        where.append("a.direction = @p_direction")
        params.append(bigquery.ScalarQueryParameter("p_direction", "INT64", direction))

    sql = f"""
        SELECT
            a.here_segment_id AS segment_id, a.direction AS direction,
            r.street_name AS street_name, r.functional_class AS functional_class,
            ST_Y(ST_CENTROID(r.shape_geom)) AS lat, ST_X(ST_CENTROID(r.shape_geom)) AS lon,
            ST_ASGEOJSON(r.shape_geom) AS geom_geojson,
            a.number_of_lanes AS value_a, b.number_of_lanes AS value_b,
            ABS(a.number_of_lanes - b.number_of_lanes) AS abs_diff
        FROM `{project}.{ds_a}.{tbl_a}` AS a
        JOIN `{project}.{ds_b}.{tbl_b}` AS b
          ON a.here_segment_id = b.here_segment_id AND a.direction = b.direction
        JOIN `{project}.{MAPS_DATASET}.road_segments_{entry_a.state}` AS r ON a.here_segment_id = r.id
        WHERE {" AND ".join(where)}
        ORDER BY abs_diff DESC
        LIMIT @p_limit
    """
    kind, gb, cost_usd, rows_or_err = _run_cost_gated_query(project, sql, params, confirmed)
    if kind == "error":
        return {"kind": "error", "bq_error": rows_or_err}
    if kind == "cost_estimate":
        return {"kind": "cost_estimate", "gb": gb, "cost_usd": cost_usd}

    rows = rows_or_err
    truncated = len(rows) > row_limit
    rows = rows[:row_limit]
    # diff_bucket reuses the exact same buckets the compare report's own
    # histogram uses (_diff_bucket/_DIFF_BUCKET_LABELS) - lets the
    # full-page map (app.py's /models/compare-map) color markers by the
    # same discrete buckets, one source of truth for what a bucket means.
    points = [{
        "segment_id": r.segment_id, "direction": r.direction, "street_name": r.street_name,
        "functional_class": r.functional_class, "lat": r.lat, "lon": r.lon,
        "geom_geojson": r.geom_geojson,
        "value_a": r.value_a, "value_b": r.value_b, "abs_diff": r.abs_diff,
        "diff_bucket": _diff_bucket(r.abs_diff),
    } for r in rows]
    return {"kind": "results", "points": points, "gb": gb, "cost_usd": cost_usd, "truncated": truncated, "row_limit": row_limit}


def fetch_lanes_visualize_points(
    project: str, entry: ModelEntry,
    max_functional_class: Optional[float] = None, direction: Optional[int] = None,
    limit: Optional[int] = None, confirmed: bool = False,
) -> dict:
    """Single-model view for the /lanes page - "visualize a selected
    model (with restrictions on fc, state)," later sharpened to "we just
    see the data... width assigned to different fcs, colors assigned to
    ... number of lanes" - real line geometry (`geom_geojson`, the same
    ST_ASGEOJSON(...) conversion quality_metrics.build_network_sample_query
    and precision_sample.py's own segment_geojson already use), not just
    a centroid point, since a styled road NETWORK is the point here, not
    a point sample. There's no disagreement to rank by (only one model,
    not a pair), so results are ordered by functional_class ascending
    (major roads first) then here_segment_id - a deterministic, usually-
    most-relevant-first sample, since returning or rendering every
    segment in a state (up to ~400K rows) is impractical either way."""
    if not entry.archived_details_table:
        return {"kind": "error", "bq_error": "No table for this lanes model."}
    ds, tbl = entry.archived_details_table.split(".", 1)
    row_limit = VISUALIZE_DEFAULT_LIMIT if limit is None else max(1, min(int(limit), MAP_POINTS_HARD_CAP))

    where = ["a.number_of_lanes IS NOT NULL"]
    params = [bigquery.ScalarQueryParameter("p_limit", "INT64", row_limit + 1)]
    if max_functional_class is not None:
        where.append("r.functional_class <= @p_max_fc")
        params.append(bigquery.ScalarQueryParameter("p_max_fc", "FLOAT64", max_functional_class))
    if direction is not None:
        where.append("a.direction = @p_direction")
        params.append(bigquery.ScalarQueryParameter("p_direction", "INT64", direction))

    sql = f"""
        SELECT
            a.here_segment_id AS segment_id, a.direction AS direction, a.number_of_lanes AS number_of_lanes,
            r.street_name AS street_name, r.functional_class AS functional_class,
            ST_Y(ST_CENTROID(r.shape_geom)) AS lat, ST_X(ST_CENTROID(r.shape_geom)) AS lon,
            ST_ASGEOJSON(r.shape_geom) AS geom_geojson
        FROM `{project}.{ds}.{tbl}` AS a
        JOIN `{project}.{MAPS_DATASET}.road_segments_{entry.state}` AS r ON a.here_segment_id = r.id
        WHERE {" AND ".join(where)}
        ORDER BY r.functional_class ASC, a.here_segment_id
        LIMIT @p_limit
    """
    kind, gb, cost_usd, rows_or_err = _run_cost_gated_query(project, sql, params, confirmed)
    if kind == "error":
        return {"kind": "error", "bq_error": rows_or_err}
    if kind == "cost_estimate":
        return {"kind": "cost_estimate", "gb": gb, "cost_usd": cost_usd}

    rows = rows_or_err
    truncated = len(rows) > row_limit
    rows = rows[:row_limit]
    points = [{
        "segment_id": r.segment_id, "direction": r.direction, "number_of_lanes": r.number_of_lanes,
        "street_name": r.street_name, "functional_class": r.functional_class, "lat": r.lat, "lon": r.lon,
        "geom_geojson": r.geom_geojson,
    } for r in rows]
    return {"kind": "results", "points": points, "gb": gb, "cost_usd": cost_usd, "truncated": truncated, "row_limit": row_limit}


def fetch_lanes_functional_class_population(project: str, entry: ModelEntry) -> dict[int, int]:
    """Lanes' own version of model_library.fetch_functional_class_population()
    - the real population denominator behind "is this functional class
    over/under-represented among the plotted disagreements" (explicit).
    Lanes' own archived_details_table has no functional_class (see this
    module's docstring - that lives in maps.road_segments_<state>), so
    this counts segments there directly rather than joining through the
    lanes table at all - the population of road segments by functional
    class in this state doesn't depend on which lanes snapshot is being
    compared. Cached the same way (bq_cache, keyed by the topology
    table's own `modified` timestamp)."""
    if not entry.state:
        return {}
    client = bigquery.Client(project=project)
    table = f"road_segments_{entry.state}"
    try:
        mtime = client.get_table(f"{project}.{MAPS_DATASET}.{table}").modified.isoformat()
    except Exception:
        mtime = None
    key = bq_cache.cache_key("lanes_fc_population", entry.state, mtime)

    def _fetch():
        sql = f"SELECT functional_class, COUNT(*) AS cnt FROM `{project}.{MAPS_DATASET}.{table}` GROUP BY functional_class"
        rows = client.query(sql).result()
        return [{"functional_class": r.functional_class, "cnt": r.cnt} for r in rows]

    rows = bq_cache.cached_query(key, _fetch)
    return {r["functional_class"]: r["cnt"] for r in rows if r["functional_class"] is not None}
