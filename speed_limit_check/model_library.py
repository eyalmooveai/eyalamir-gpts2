"""The Model Registry Compare panel: browse `calc_archive.model_registry_results`
(via BigQuery's own `calc.model_registry_list_*`/`compare_models`
procedures) by state, then one or more periods, then pick 2-3 archived
tags (from any of those periods) to compare on a shared numeric column.

Step 2 (period) is multi-select, specifically so a comparison CAN span
more than one archived period of the same state (e.g. AR 2026-09 vs.
2026-10) - the original single-select version of step 2 made that
impossible (confirmed real user report: picking a second period just
replaced the first, so step 3 could never list both months' tags at
once). `compare_models()`/`_submit_compare_pair_job()` already pass each
side's OWN state/year_num/month_num independently to
calc.model_registry_compare_models, so a cross-period pair was already
supported at that layer; the only code that assumed a single shared
period across every selected model was list_common_columns() (see its
own docstring for the two-path fix) and app.py's /models/columns and
/models/compare routes (see app.py's _resolve_models_by_keys).

Each step narrows the next so nothing ever lists the full registry table -
this matters once it grows past thousands of rows, which is exactly why
these list_states/list_periods/list_tags procedures exist (built
specifically for this panel - see calc.INFORMATION_SCHEMA.ROUTINES for
their DDL) rather than this module doing one `SELECT * FROM
model_registry_results` the way an earlier version of this panel did.

Two things worth knowing about calc.model_registry_compare_models,
confirmed live against BigQuery rather than assumed:

1. It always needs THREE model identifiers (A, B, and a "relate" pivot),
   even for a plain two-way comparison - for a pair, this module passes
   B's identifiers again as the "relate" slot and simply ignores
   `value_relate` in the response (the same workaround its own author
   documented). For 2-3 selected models, compare_models() below calls
   this procedure once per PAIR among them (one call for 2 models, three
   calls for 3), since the procedure itself only ever compares two
   models at a time.

2. Its real query is built at runtime (EXECUTE IMMEDIATE, inside
   calc.model_registry_relate_columns) - a dry run of `CALL
   model_registry_compare_models(...)` reports total_bytes_processed=0,
   confirmed live, because a dry run can't see through dynamic SQL
   constructed after the fact. That makes a cost estimate BEFORE running
   it impossible - unlike every other BigQuery call in this app
   (bq_sql_console.py's $10 dry-run/confirm gate doesn't apply here for
   that reason, not because this query is assumed cheap). Instead, this
   module runs the comparison directly and reports the ACTUAL bytes
   billed/cost from the completed job afterward - real numbers from a
   real run, just not a prediction beforehand.

Its result (one row per here_segment_id, up to tens of millions of
rows for a nationwide comparison) is also never held in memory as a
list - _collect_compare_pair_result() streams the BigQuery RowIterator's
pages and keeps only a handful of running totals (count, agreement
count, sum of absolute differences, a small fixed-size disagreement
histogram) and a CAPPED sample of disagreeing segments (_SAMPLE_CAP),
the same "aggregate, don't materialize" principle the earlier
direct-SQL version of this module applied via GROUP BY, just computed
in Python here since the procedure's own output is unaggregated
per-segment rows.

Real UI feedback drove two more additions on top of that streamed
aggregate, both read-only against the same running total, not a second
pass over the data:

1. "Cost should show live/during the run, not just at the end." A
   pre-flight dry-run estimate is impossible here (see above) - but a
   query's `total_bytes_processed` becomes available from the job's own
   statistics once BigQuery's planner has sized it, which happens early,
   well before the job finishes running - confirmed live by polling
   `job.reload()` right after submission and seeing a non-zero
   `total_bytes_processed` within the first second on a job that then
   ran for several more. compare_models()'s `on_event("bytes_update",
   ...)` callback reports that polled-in-progress number so a caller
   (app.py's background job thread) can show a running cost estimate -
   genuinely different from, and not in conflict with, the "no pre-flight
   estimate" fact: one is a number read off a job that's already running,
   the other would have to come from a dry run that reports 0 bytes here.
2. "Full report with all details, exportable" plus "the comparison
   [took] too much time" (real feedback on the first version, which
   only surfaced total_segments/agree_pct/avg_abs_diff and blocked the
   whole request until every pair finished). `_collect_compare_pair_result()`
   now also buckets every row's abs-diff into a small fixed histogram
   (`_DIFF_BUCKET_LABELS`) and keeps the first `_SAMPLE_CAP` (200)
   disagreeing segments verbatim (segment id + both values) - both are
   O(1) additions to the SAME streaming loop that already visits every
   row for agree_count/avg_abs_diff, not a second query or a second pass.
   The sampled segments then get ONE extra small lookup
   (`_lookup_sample_metadata()`, bounded to at most 200 ids) against
   entry_a's own archived_details_table for street_name/functional_class/
   a centroid lat-lon - needed because the compare procedure's own result
   only ever has `here_segment_id, value_a, value_b, value_relate`
   (confirmed via calc.INFORMATION_SCHEMA.ROUTINES's DDL for both
   model_registry_compare_models and model_registry_relate_columns - its
   dynamic SQL is a plain 3-way join on exactly those 4 columns, nothing
   else to build a Street View link or functional_class breakdown from).
   And instead of blocking the whole HTTP request until every pair's
   query finishes, compare_models() reports progress through pairs via
   the same `on_event` callback (`"start"`/`"pair_started"`/
   `"pair_done"`) - app.py's /models/compare now starts this in a
   background thread and returns a job_id immediately, the same
   poll-a-status-endpoint pattern this app already uses for the sign
   checker (JOBS) and the Quality page's own aggregate query
   (QUALITY_JOBS), rather than holding the request open for however long
   up to 3 sequential BigQuery CALLs take.
"""
from __future__ import annotations

import dataclasses
import json
import time
from typing import Optional

from google.api_core.exceptions import GoogleAPICallError
from google.cloud import bigquery

import bq_cache
from bq_sql_console import BQ_ON_DEMAND_PRICE_PER_TIB_USD, COST_CONFIRMATION_THRESHOLD_USD

REGISTRY_TABLE = "calc_archive.model_registry_results"
_BYTES_PER_GB = 1024 ** 3
_BYTES_PER_TIB = 1024 ** 4

MAX_COMPARE_MODELS = 3

# speed_limit_here_mph is stored as an unrounded km/h->mph conversion
# (e.g. 24.860161591050343) while every other speed column here is
# already a clean value - comparing it unrounded reads as spurious
# mismatch noise. Same fix this app already applies everywhere else this
# column is used (quality_metrics.py/find_bad_speed_limit.py) - see
# CLAUDE.md for the real-numbers confirmation of why this matters.
_NEEDS_ROUNDING = {"speed_limit_here_mph"}

# Only these BigQuery column types support "agree %"/"avg abs diff" -
# excludes identifiers (STRING, e.g. here_segment_id itself),
# GEOGRAPHY/BOOL, and anything else that isn't a plain number.
_COMPARABLE_DATA_TYPES = {"INT64", "FLOAT64", "NUMERIC", "BIGNUMERIC"}

# A numeric-typed common column still isn't necessarily something worth
# comparing - an archived_details_table also carries columns like
# functional_class/judgement_over_osm/t12_sp/t3_sp/t40m_sp/t60p_sp
# (internal thresholds/classifications, not speed metrics), which made
# the "Column to compare" picker cluttered and confusing in practice
# (real user feedback on the live UI). Narrowed to the columns this app
# already treats as real comparison metrics elsewhere -
# quality_metrics.QUALITY_METRICS' own `required_columns` entries
# (speed_limit_osm_mph/speed_limit_here_mph/speed_AVG_mph/freeflow_mph)
# plus the inferred-speed and confidence columns the original
# (pre-redesign) version of this module already singled out - rather
# than a type-only filter or a newly-invented list.
_METRIC_COLUMNS = {
    "speed_limit_infer_mph_corrected", "speed_limit_infer_mph",
    "speed_limit_osm_mph", "speed_limit_here_mph",
    "speed_AVG_mph", "freeflow_mph", "confidence_pct",
}

# How many disagreeing segments compare_models() keeps verbatim (id +
# both values, later enriched with street_name/functional_class/lat-lon)
# per pair, for the "full report"'s drill-down table and CSV export -
# never the full disagreement set, which can be millions of rows for a
# nationwide comparison. An ordered (not arbitrary) sample - the first
# _SAMPLE_CAP disagreements the stream happens to visit, same as any
# LIMIT without an ORDER BY would give.
_SAMPLE_CAP = 200

# Fixed buckets for the per-pair abs-diff histogram shown in the "full
# report" - mph, since every _METRIC_COLUMNS entry is a speed in mph.
# Order matters (iterated to build each pair's histogram dict, which a
# plain Python dict preserves insertion order for).
_DIFF_BUCKET_LABELS = ["exact match", "0-1", "1-2", "2-5", "5-10", "10+"]


def _diff_bucket(d: float) -> str:
    if d == 0:
        return "exact match"
    if d <= 1:
        return "0-1"
    if d <= 2:
        return "1-2"
    if d <= 5:
        return "2-5"
    if d <= 10:
        return "5-10"
    return "10+"


def bytes_to_gb_cost(bytes_billed: int) -> tuple[float, float]:
    """The one place `_BYTES_PER_GB`/`_BYTES_PER_TIB`/`BQ_ON_DEMAND_PRICE_PER_TIB_USD`
    get combined into a (gb, cost_usd) pair - used both for compare_models()'s
    own final total and for app.py's live in-progress estimate (summed
    bytes from completed pairs plus the in-progress pair's own polled
    total_bytes_processed), so the two numbers are always computed the
    same way."""
    gb = bytes_billed / _BYTES_PER_GB
    cost_usd = (bytes_billed / _BYTES_PER_TIB) * BQ_ON_DEMAND_PRICE_PER_TIB_USD
    return gb, cost_usd


def _call_rows(project: str, sql: str, params: Optional[list] = None) -> list:
    client = bigquery.Client(project=project)
    job_config = bigquery.QueryJobConfig(query_parameters=params or [])
    return list(client.query(sql, job_config=job_config).result())


@dataclasses.dataclass
class StateEntry:
    state: str
    run_count: int

    def to_json(self) -> dict:
        return {"state": self.state, "run_count": self.run_count}


@dataclasses.dataclass
class PeriodEntry:
    year_num: int
    month_num: int
    tag_count: int

    @property
    def key(self) -> str:
        return f"{self.year_num}-{self.month_num:02d}"

    def to_json(self) -> dict:
        return {
            "year_num": self.year_num, "month_num": self.month_num,
            "tag_count": self.tag_count, "key": self.key,
            "comparable": self.tag_count >= 2,
        }


@dataclasses.dataclass
class ModelEntry:
    tag: str
    state: str
    year_num: int
    month_num: int
    rows_total: Optional[int]
    archived_plain_table: Optional[str]
    archived_details_table: Optional[str]
    archived_at: Optional[str] = None
    predictions: Optional[int] = None
    errors: Optional[int] = None
    grievous_errors: Optional[int] = None
    is_backup: bool = False

    @property
    def key(self) -> str:
        """A stable identity string the frontend round-trips - never a
        table name. The server always re-resolves it against a fresh
        list_tags(state, year_num, month_num) call before building any
        SQL (see compare_models), so a stale/forged key just fails the
        lookup instead of ever reaching a query."""
        return f"{self.tag}|{self.state}|{self.year_num}|{self.month_num}"

    @property
    def label(self) -> str:
        return f"{self.tag} · {self.state} {self.year_num}-{self.month_num:02d}"

    @property
    def error_rate(self) -> Optional[float]:
        if not self.predictions:
            return None
        return (self.errors or 0) / self.predictions

    @property
    def grievous_rate(self) -> Optional[float]:
        if not self.predictions:
            return None
        return (self.grievous_errors or 0) / self.predictions

    def to_json(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "tag": self.tag,
            "state": self.state,
            "year_num": self.year_num,
            "month_num": self.month_num,
            "archived_at": self.archived_at,
            "rows_total": self.rows_total,
            "predictions": self.predictions,
            "errors": self.errors,
            "grievous_errors": self.grievous_errors,
            "error_rate": self.error_rate,
            "grievous_rate": self.grievous_rate,
            "has_details": bool(self.archived_details_table),
            "archived_details_table": self.archived_details_table,
            "archived_plain_table": self.archived_plain_table,
            "is_backup": self.is_backup,
        }


def list_states(project: str) -> list[StateEntry]:
    """Step 1 - CALL calc.model_registry_list_states(), grouped+counted
    server-side already, never a per-row scan of the registry."""
    rows = _call_rows(project, "CALL calc.model_registry_list_states()")
    return [StateEntry(state=r.state, run_count=r.run_count) for r in rows]


def list_periods(project: str, state: str) -> list[PeriodEntry]:
    """Step 2 - CALL calc.model_registry_list_periods(@p_state), scoped
    to one state. tag_count < 2 means nothing to compare for that
    period - the UI disables it rather than hiding it, so it's obvious
    why."""
    rows = _call_rows(
        project, "CALL calc.model_registry_list_periods(@p_state)",
        [bigquery.ScalarQueryParameter("p_state", "STRING", state)],
    )
    return [PeriodEntry(year_num=r.year_num, month_num=r.month_num, tag_count=r.tag_count) for r in rows]


def list_tags(project: str, state: str, year_num: int, month_num: int) -> list[ModelEntry]:
    """Step 3 - which tags exist for this state+period, and the one
    CURRENTLY USABLE row for each - "usable" meaning its
    archived_details_table still actually exists in BigQuery, not just
    that a registry row claims it does.

    `calc.model_registry_list_tags` is a plain SELECT with no DISTINCT/
    QUALIFY, so it returns one row per REGISTRY ROW, not one per tag -
    and `calc_archive.model_registry_results` is append-only
    (`calc.model_registry_insert_result` does a plain INSERT, confirmed
    by reading its DDL; nothing in this registry's design enforces
    uniqueness on tag/state/year/month). Re-archiving the same
    tag/period a second time - confirmed live for CO 2026-08's
    `avgspeed_only`, which has two rows with different `archived_at`
    but the IDENTICAL `archived_details_table` (the table name is
    deterministic, so a re-archive overwrites the same physical table,
    not a new one) - means the procedure can and does hand back the
    same tag twice. That duplicate showed up directly in the live UI as
    two identical "avgspeed_only" checkboxes, and indirectly broke
    /models/columns and /models/compare: both re-resolve the client's
    selected tags against a fresh list_tags() call and reject the
    request if the resolved count doesn't match the number of tags
    asked for - which a duplicate tag always triggers (2 tags selected,
    3 entries resolved) - though that failure was invisible in the UI
    too, see _model_library_sidebar.html's loadColumns()/runModelCompare()
    docstrings for the matching frontend-side fix.

    Explicit follow-up instruction: "if a registry [row] is of an older
    version, then we should also include the current (backed up)
    location if it exists. Otherwise, there's no way to use this model,
    so listing it is useless to the user." So this doesn't just trust
    `ORDER BY archived_at DESC LIMIT 1` the way
    calc.model_registry_resolve_table does - a registry row is a claim,
    not a guarantee, and these are BigQuery table SNAPSHOTs (confirmed
    via INFORMATION_SCHEMA.TABLES - table_type='SNAPSHOT', not a plain
    TABLE), which can expire or be cleaned up independently of the
    registry row that still names them. For every tag this fetches
    EVERY candidate row (newest archived_at first), checks which
    candidates' archived_details_table actually still exists
    (_existing_tables(), one INFORMATION_SCHEMA.TABLES query covering
    every candidate across every tag at once), and picks the first
    (most recent) one that does - `is_backup=True` on the ModelEntry
    whenever that's NOT the newest candidate, so the UI can say so
    rather than silently presenting an older archive as if it were
    current. A tag with NO existing candidate at all is dropped from
    the list entirely - exactly the "otherwise listing it is useless"
    case."""
    tag_rows = _call_rows(
        project, "CALL calc.model_registry_list_tags(@p_state, @p_year_num, @p_month_num)",
        [
            bigquery.ScalarQueryParameter("p_state", "STRING", state),
            bigquery.ScalarQueryParameter("p_year_num", "INT64", year_num),
            bigquery.ScalarQueryParameter("p_month_num", "INT64", month_num),
        ],
    )
    tags = {r.tag for r in tag_rows}
    if not tags:
        return []

    client = bigquery.Client(project=project)
    rows = list(client.query(
        f"""
        SELECT tag, archived_at, predictions, errors, grievous_errors,
               rows_total, archived_plain_table, archived_details_table
        FROM `{project}.{REGISTRY_TABLE}`
        WHERE state = @p_state AND year_num = @p_year_num AND month_num = @p_month_num
        ORDER BY tag, archived_at DESC
        """,
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("p_state", "STRING", state),
            bigquery.ScalarQueryParameter("p_year_num", "INT64", year_num),
            bigquery.ScalarQueryParameter("p_month_num", "INT64", month_num),
        ]),
    ).result())

    candidates_by_tag: dict[str, list] = {}
    for r in rows:
        if r.tag in tags:
            candidates_by_tag.setdefault(r.tag, []).append(r)

    all_tables = {r.archived_details_table for r in rows if r.archived_details_table}
    existing = _existing_tables(project, all_tables)

    entries = []
    for tag, candidates in candidates_by_tag.items():
        usable = next((i for i, r in enumerate(candidates) if r.archived_details_table in existing), None)
        if usable is None:
            continue  # not one candidate's table still exists - nothing usable to list
        r = candidates[usable]
        entries.append(ModelEntry(
            tag=tag, state=state, year_num=year_num, month_num=month_num,
            rows_total=r.rows_total, archived_plain_table=r.archived_plain_table,
            archived_details_table=r.archived_details_table,
            archived_at=r.archived_at.isoformat() if r.archived_at else None,
            predictions=r.predictions, errors=r.errors, grievous_errors=r.grievous_errors,
            is_backup=usable > 0,
        ))
    return entries


def _existing_tables(project: str, table_refs: set[str]) -> set[str]:
    """Which of these `dataset.table` names currently exist (as either a
    live TABLE or a SNAPSHOT - confirmed both surface in
    INFORMATION_SCHEMA.TABLES, e.g. model_registry_results itself is
    BASE TABLE while every archived_details_table is SNAPSHOT). Grouped
    by dataset since INFORMATION_SCHEMA.TABLES is a per-dataset view -
    in practice everything here is `calc_archive`, but this doesn't
    assume that."""
    if not table_refs:
        return set()
    client = bigquery.Client(project=project)
    by_dataset: dict[str, list[str]] = {}
    for ref in table_refs:
        dataset_id, table_id = ref.split(".", 1)
        by_dataset.setdefault(dataset_id, []).append(table_id)
    existing = set()
    for dataset_id, table_ids in by_dataset.items():
        rows = client.query(
            f"SELECT table_name FROM `{project}.{dataset_id}`.INFORMATION_SCHEMA.TABLES "
            f"WHERE table_name IN UNNEST(@p_tables)",
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ArrayQueryParameter("p_tables", "STRING", table_ids),
            ]),
        ).result()
        existing.update(f"{dataset_id}.{r.table_name}" for r in rows)
    return existing


def find_model(models: list[ModelEntry], key: str) -> Optional[ModelEntry]:
    return next((m for m in models if m.key == key), None)


def list_common_columns(project: str, entries: list[ModelEntry]) -> list[str]:
    """Step 4's options - numeric columns common to every given model's
    archived_details_table.

    Two paths, because `calc.model_registry_list_common_columns`'s own
    signature (@p_state, @p_year_num, @p_month_num, @p_tags) takes a
    SINGLE scalar state+period, not one per tag - it was built (like
    list_tags) around this panel's original state -> ONE period -> tags
    design, from back when step 2 only ever let you pick one period at
    a time. That assumption broke a real, explicitly reported case:
    comparing two different months of the SAME state (e.g. AR 2026-09
    vs. 2026-10) - step 2 was a single-select, so step 3 could only ever
    list one period's tags, and there was no way to get both months'
    models into one 2-3-model selection at all. Step 2 is multi-select
    now (see _model_library_sidebar.html), so `entries` here can
    legitimately span more than one (state, year_num, month_num) - this
    function has to handle that, not just the single-period case the
    procedure call was written for.

    - **Same period (the common case, and everything before this fix)**:
      unchanged - still calls the deployed procedure for the raw
      common-column-name intersection (confirmed live via
      calc.INFORMATION_SCHEMA.ROUTINES; an earlier version of this
      module computed that intersection itself before the procedure
      existed - don't revert to that for this path, the procedure stays
      the source of truth here), narrowed to numeric types via one
      INFORMATION_SCHEMA.COLUMNS query against a single resolved table
      (every archived_details_table in the same pipeline family shares
      the same column types, so checking just one is enough).
    - **Cross-period** (entries don't all share one (state, year_num,
      month_num)): the procedure can't be called meaningfully at all
      (which single period's tags would it even check?), so this
      instead computes the numeric-common-column intersection directly -
      one INFORMATION_SCHEMA.COLUMNS query per distinct dataset (grouped
      by table_name, filtered to _COMPARABLE_DATA_TYPES, keeping only
      columns present in literally every one of entries' own distinct
      archived_details_table), then the exact same final
      _METRIC_COLUMNS filter either path applies. Metadata-only, so this
      is cheap regardless of how many distinct tables/periods are
      involved - same INFORMATION_SCHEMA.COLUMNS this module already
      queries for the same-period path's own type check, just over more
      than one table at once."""
    if not entries:
        return []
    same_period = len({(e.state, e.year_num, e.month_num) for e in entries}) == 1
    if same_period:
        return _list_common_columns_same_period(project, entries)
    return _list_common_columns_cross_period(project, entries)


def _list_common_columns_same_period(project: str, entries: list[ModelEntry]) -> list[str]:
    state, year_num, month_num = entries[0].state, entries[0].year_num, entries[0].month_num
    tags = [e.tag for e in entries]
    rows = _call_rows(
        project,
        "CALL calc.model_registry_list_common_columns(@p_state, @p_year_num, @p_month_num, @p_tags, TRUE)",
        [
            bigquery.ScalarQueryParameter("p_state", "STRING", state),
            bigquery.ScalarQueryParameter("p_year_num", "INT64", year_num),
            bigquery.ScalarQueryParameter("p_month_num", "INT64", month_num),
            bigquery.ArrayQueryParameter("p_tags", "STRING", tags),
        ],
    )
    common_names = {r.column_name for r in rows}
    if not common_names:
        return []

    dataset_id, table_id = entries[0].archived_details_table.split(".", 1)
    client = bigquery.Client(project=project)
    type_rows = client.query(
        f"SELECT column_name, data_type FROM `{project}.{dataset_id}`.INFORMATION_SCHEMA.COLUMNS "
        f"WHERE table_name = @p_table",
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("p_table", "STRING", table_id),
        ]),
    ).result()
    return sorted(
        r.column_name for r in type_rows
        if r.column_name in common_names and r.data_type in _COMPARABLE_DATA_TYPES
        and r.column_name in _METRIC_COLUMNS
    )


def _list_common_columns_cross_period(project: str, entries: list[ModelEntry]) -> list[str]:
    table_refs = {e.archived_details_table for e in entries if e.archived_details_table}
    if not table_refs:
        return []
    by_dataset: dict[str, set[str]] = {}
    for ref in table_refs:
        dataset_id, table_id = ref.split(".", 1)
        by_dataset.setdefault(dataset_id, set()).add(table_id)

    client = bigquery.Client(project=project)
    # A column only counts once it's shown up (with a comparable type) in
    # EVERY dataset group - HAVING COUNT(DISTINCT table_name) = the
    # number of tables queried already enforces "every table within this
    # dataset"; col_dataset_hits then enforces "every dataset group too"
    # (in practice there's only ever one, calc_archive, but this doesn't
    # assume that).
    col_dataset_hits: dict[str, int] = {}
    for dataset_id, table_ids in by_dataset.items():
        rows = client.query(
            f"""
            SELECT column_name
            FROM `{project}.{dataset_id}`.INFORMATION_SCHEMA.COLUMNS
            WHERE table_name IN UNNEST(@p_tables) AND data_type IN UNNEST(@p_types)
            GROUP BY column_name
            HAVING COUNT(DISTINCT table_name) = @p_table_count
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ArrayQueryParameter("p_tables", "STRING", sorted(table_ids)),
                bigquery.ArrayQueryParameter("p_types", "STRING", sorted(_COMPARABLE_DATA_TYPES)),
                bigquery.ScalarQueryParameter("p_table_count", "INT64", len(table_ids)),
            ]),
        ).result()
        for r in rows:
            col_dataset_hits[r.column_name] = col_dataset_hits.get(r.column_name, 0) + 1

    common = {c for c, hits in col_dataset_hits.items() if hits == len(by_dataset)}
    return sorted(c for c in common if c in _METRIC_COLUMNS)


@dataclasses.dataclass
class PairResult:
    tag_a: str
    tag_b: str
    total_segments: int
    agree_count: int
    avg_abs_diff: Optional[float]
    bytes_billed: int
    # The "full report" detail beyond the summary row - a fixed abs-diff
    # histogram (free: computed in the same streaming loop as
    # agree_count/avg_abs_diff) and a capped (_SAMPLE_CAP) sample of
    # disagreeing segments, enriched with street_name/functional_class/
    # lat-lon via one small extra lookup - see _collect_compare_pair_result.
    histogram: dict = dataclasses.field(default_factory=dict)
    sample: list = dataclasses.field(default_factory=list)
    # The two models' own stable identities (see ModelEntry.key) - not
    # needed for the summary row/histogram/sample above, but the "plot on
    # a map" feature (fetch_pair_disagreement_map, below) needs to know
    # exactly which two models to re-query once the user picks filters
    # for THIS pair specifically, without the frontend having to guess it
    # back out of tag_a/tag_b (ambiguous once two periods can share a tag
    # name - see the cross-period fix elsewhere in this module).
    key_a: Optional[str] = None
    key_b: Optional[str] = None

    def to_json(self) -> dict:
        agree_pct = (self.agree_count / self.total_segments) if self.total_segments else None
        return {
            "tag_a": self.tag_a, "tag_b": self.tag_b, "total_segments": self.total_segments,
            "agree_count": self.agree_count, "agree_pct": agree_pct,
            "avg_abs_diff": self.avg_abs_diff,
            "histogram": self.histogram,
            "sample": self.sample,
            "key_a": self.key_a, "key_b": self.key_b,
        }

    @classmethod
    def from_cached_json(cls, d: dict) -> "PairResult":
        """Reconstructs a PairResult from its own to_json() shape, for a
        cache hit (see _cached_pair_result below) - bytes_billed is always
        0 here since no new BigQuery job ran for this pair; agree_pct
        isn't stored (to_json() derives it from agree_count/total_segments
        on the way out, so there's nothing to restore)."""
        return cls(
            tag_a=d["tag_a"], tag_b=d["tag_b"], total_segments=d["total_segments"],
            agree_count=d["agree_count"], avg_abs_diff=d["avg_abs_diff"], bytes_billed=0,
            histogram=d.get("histogram", {}), sample=d.get("sample", []),
            key_a=d.get("key_a"), key_b=d.get("key_b"),
        )


@dataclasses.dataclass
class ModelComparisonResult:
    kind: str  # "results" | "error"
    gb: Optional[float] = None
    cost_usd: Optional[float] = None
    pairs: Optional[list[PairResult]] = None
    bq_error: Optional[str] = None


def _submit_compare_pair_job(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> bigquery.QueryJob:
    """Submits (does NOT wait for) the calc.model_registry_compare_models
    CALL for one pair - B's identifiers doubled into the required third
    "relate" slot (ignoring value_relate in the response), per the
    module docstring. Returns the QueryJob immediately so a caller can
    poll its in-progress total_bytes_processed before it's done (see
    compare_models())."""
    params = [
        bigquery.ScalarQueryParameter("p_tag_a", "STRING", entry_a.tag),
        bigquery.ScalarQueryParameter("p_state_a", "STRING", entry_a.state),
        bigquery.ScalarQueryParameter("p_year_a", "INT64", entry_a.year_num),
        bigquery.ScalarQueryParameter("p_month_a", "INT64", entry_a.month_num),
        bigquery.ScalarQueryParameter("p_column_a", "STRING", column),
        bigquery.ScalarQueryParameter("p_use_details_a", "BOOL", True),
        bigquery.ScalarQueryParameter("p_tag_b", "STRING", entry_b.tag),
        bigquery.ScalarQueryParameter("p_state_b", "STRING", entry_b.state),
        bigquery.ScalarQueryParameter("p_year_b", "INT64", entry_b.year_num),
        bigquery.ScalarQueryParameter("p_month_b", "INT64", entry_b.month_num),
        bigquery.ScalarQueryParameter("p_column_b", "STRING", column),
        bigquery.ScalarQueryParameter("p_use_details_b", "BOOL", True),
        bigquery.ScalarQueryParameter("p_relate_tag", "STRING", entry_b.tag),
        bigquery.ScalarQueryParameter("p_relate_state", "STRING", entry_b.state),
        bigquery.ScalarQueryParameter("p_relate_year", "INT64", entry_b.year_num),
        bigquery.ScalarQueryParameter("p_relate_month", "INT64", entry_b.month_num),
        bigquery.ScalarQueryParameter("p_relate_column", "STRING", column),
        bigquery.ScalarQueryParameter("p_use_details_relate", "BOOL", True),
    ]
    sql = """CALL calc.model_registry_compare_models(
        @p_tag_a, @p_state_a, @p_year_a, @p_month_a, @p_column_a, @p_use_details_a,
        @p_tag_b, @p_state_b, @p_year_b, @p_month_b, @p_column_b, @p_use_details_b,
        @p_relate_tag, @p_relate_state, @p_relate_year, @p_relate_month, @p_relate_column, @p_use_details_relate)"""
    client = bigquery.Client(project=project)
    return client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))


def _lookup_sample_metadata(project: str, table_ref: str, segment_ids: list[str]) -> tuple[dict, int]:
    """street_name/functional_class/centroid lat-lon for a BOUNDED set of
    segment ids (the sampled disagreements only - at most _SAMPLE_CAP,
    never the full per-pair result) - looked up from entry_a's own
    archived_details_table, since the compare procedure's own result row
    only ever has here_segment_id/value_a/value_b/value_relate (see the
    module docstring). Returns ({segment_id: Row}, bytes_billed) - the
    bytes get folded into the pair's own bytes_billed total, same as any
    other real query this feature runs."""
    if not segment_ids:
        return {}, 0
    dataset_id, table_id = table_ref.split(".", 1)
    client = bigquery.Client(project=project)
    job = client.query(
        f"""
        SELECT here_segment_id, street_name, functional_class,
               ST_Y(ST_CENTROID(geom)) AS lat, ST_X(ST_CENTROID(geom)) AS lon
        FROM `{project}.{dataset_id}.{table_id}`
        WHERE here_segment_id IN UNNEST(@p_ids)
        """,
        job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ArrayQueryParameter("p_ids", "STRING", segment_ids),
        ]),
    )
    rows = list(job.result())
    return {r.here_segment_id: r for r in rows}, (job.total_bytes_billed or 0)


def _collect_compare_pair_result(
    job: bigquery.QueryJob, project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry,
) -> PairResult:
    """Streams an already-submitted (and finished) compare job's
    RowIterator, keeping only running totals - never the full per-segment
    result set. Builds the abs-diff histogram and a capped disagreement
    sample in the same pass (see module docstring), then does one small
    extra lookup to enrich that sample."""
    needs_round = column in _NEEDS_ROUNDING
    total = 0
    agree = 0
    diff_sum = 0.0
    diff_count = 0
    histogram = {label: 0 for label in _DIFF_BUCKET_LABELS}
    disagreements: list[tuple[str, float, float]] = []

    for row in job.result():
        total += 1
        va, vb = row.value_a, row.value_b
        if va is None or vb is None:
            continue
        if needs_round:
            va, vb = round(va), round(vb)
        d = abs(va - vb)
        if va == vb:
            agree += 1
        elif len(disagreements) < _SAMPLE_CAP:
            disagreements.append((row.here_segment_id, va, vb))
        diff_sum += d
        diff_count += 1
        histogram[_diff_bucket(d)] += 1

    avg_abs_diff = round(diff_sum / diff_count, 2) if diff_count else None
    meta, meta_bytes_billed = _lookup_sample_metadata(
        project, entry_a.archived_details_table, [seg_id for seg_id, _, _ in disagreements],
    )
    sample = []
    for seg_id, va, vb in disagreements:
        m = meta.get(seg_id)
        sample.append({
            "segment_id": seg_id, "value_a": va, "value_b": vb, "abs_diff": round(abs(va - vb), 3),
            "street_name": m.street_name if m else None,
            "functional_class": m.functional_class if m else None,
            "lat": m.lat if m else None, "lon": m.lon if m else None,
        })

    return PairResult(
        tag_a=entry_a.tag, tag_b=entry_b.tag, total_segments=total, agree_count=agree,
        avg_abs_diff=avg_abs_diff, bytes_billed=(job.total_bytes_billed or 0) + meta_bytes_billed,
        histogram=histogram, sample=sample, key_a=entry_a.key, key_b=entry_b.key,
    )


def _call_compare_pair(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> PairResult:
    """Synchronous one-shot submit+wait+collect - kept for anything that
    doesn't need live in-progress byte-count updates (e.g. a unit test).
    compare_models() below calls _submit_compare_pair_job/
    _collect_compare_pair_result directly instead, polling the job in
    between so it can report live progress."""
    job = _submit_compare_pair_job(project, column, entry_a, entry_b)
    job.result()
    return _collect_compare_pair_result(job, project, column, entry_a, entry_b)


def job_progress_fraction(job: bigquery.QueryJob) -> Optional[float]:
    """Best-effort 0-1 progress fraction for a still-running job, from its
    own query plan stage progress (completed_parallel_inputs/parallel_inputs
    - the same numbers BigQuery's own Cloud Console progress bar uses),
    confirmed live against the installed google-cloud-bigquery client.
    `total_bytes_processed` (already polled for bytes_update - see
    compare_models()'s docstring) becomes known almost immediately and
    then stays FIXED for the job's whole lifetime, which is exactly why a
    real user reported "no progress seemingly" even though the number was
    correct - this fraction actually advances as the job works, and
    degrades to None (never a wrong number) whenever the plan isn't
    populated, which a CALL's parent script job may never produce if its
    real work happens in child jobs this app never sees."""
    try:
        plan = job.query_plan
    except Exception:
        return None
    total = sum(e.parallel_inputs or 0 for e in plan)
    done = sum(e.completed_parallel_inputs or 0 for e in plan)
    if not total:
        return None
    return min(1.0, done / total)


def _pair_cache_key(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> Optional[str]:
    """A cache key for one pair's comparison result, invalidated the same
    way fetch_quality_metrics() already invalidates its own cache (see
    bq_cache.py) - each side's own archived_details_table `modified`
    timestamp, not just its name. Needed because that table name is
    otherwise a stable, indefinite cache key even though the physical
    table behind it ISN'T always immutable - a re-archive of the same
    tag/period overwrites the same table name in place (see this file's
    own module docstring on model_registry_results being append-only).
    Returns None (never cache) if either table's metadata can't be read,
    rather than caching under a key that can't actually detect a
    re-archive."""
    client = bigquery.Client(project=project)
    mtimes = []
    for table_ref in (entry_a.archived_details_table, entry_b.archived_details_table):
        ds, tbl = table_ref.split(".", 1)
        try:
            mtimes.append(client.get_table(f"{project}.{ds}.{tbl}").modified.isoformat())
        except Exception:
            return None
    return bq_cache.cache_key("model_compare_pair", column, entry_a.key, entry_b.key, *mtimes)


def _cached_pair_result(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry) -> Optional[PairResult]:
    key = _pair_cache_key(project, column, entry_a, entry_b)
    if key is None:
        return None
    path = bq_cache.CACHE_ROOT / f"{key}.json"
    if not bq_cache.gcs_cache_pull(path):
        return None
    try:
        return PairResult.from_cached_json(json.loads(path.read_text()))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, KeyError):
        return None


def _store_cached_pair_result(project: str, column: str, entry_a: ModelEntry, entry_b: ModelEntry, pair: PairResult) -> None:
    key = _pair_cache_key(project, column, entry_a, entry_b)
    if key is None:
        return
    path = bq_cache.CACHE_ROOT / f"{key}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pair.to_json(), default=str))
        bq_cache.gcs_cache_push(path)
    except OSError:
        pass  # caching is an optimization - never fail the comparison over it


def compare_models(
    project: str, column: str, entries: list[ModelEntry],
    log=lambda msg: None, on_event=lambda event, **kw: None,
) -> ModelComparisonResult:
    """Runs one calc.model_registry_compare_models CALL per pair among
    2-3 selected models - no pre-flight cost estimate/confirmation (see
    the module docstring for why that isn't possible here), just the
    real cost of each call, summed and reported once every pair has run.

    A pair whose result is already cached (see _cached_pair_result -
    keyed by both tables' own `modified` timestamps, so a re-archive of
    either model invalidates it automatically) skips BigQuery entirely -
    archived snapshot tables don't change in place, so the exact same
    pair+column comparison has exactly one right answer forever, with
    the one caveat the cache key itself already accounts for.

    `on_event` reports live progress as it happens, so a caller (app.py's
    background job thread, see model_library's module docstring) can
    update a pollable status record instead of blocking a request for
    however long up to 3 sequential CALLs take:
      - "start" (pairs_total)
      - "pair_started" (index, tag_a, tag_b)
      - "pair_cached" (index) - this pair's result came from cache, no
        BigQuery job ran for it at all
      - "bytes_update" (index, bytes_processed, progress) - polled from
        the still-running job's own total_bytes_processed/query plan,
        repeatedly until done. `progress` is a 0-1 fraction (see
        job_progress_fraction) or None when it isn't knowable yet.
      - "pair_done" (index, pair) - a completed PairResult
      - "done" (gb, cost_usd) - once every pair has run
    """
    missing = [e.label for e in entries if not e.archived_details_table]
    if missing:
        return ModelComparisonResult(kind="error", bq_error=f"No archived details table for: {', '.join(missing)}.")

    pair_indices = [(i, j) for i in range(len(entries)) for j in range(i + 1, len(entries))]
    on_event("start", pairs_total=len(pair_indices))

    pairs = []
    total_bytes_billed = 0
    for idx, (i, j) in enumerate(pair_indices):
        entry_a, entry_b = entries[i], entries[j]
        on_event("pair_started", index=idx, tag_a=entry_a.tag, tag_b=entry_b.tag)
        try:
            cached = _cached_pair_result(project, column, entry_a, entry_b)
            if cached is not None:
                pair = cached
                on_event("pair_cached", index=idx)
            else:
                job = _submit_compare_pair_job(project, column, entry_a, entry_b)
                while True:
                    job.reload()
                    progress = job_progress_fraction(job)
                    on_event("bytes_update", index=idx, bytes_processed=job.total_bytes_processed or 0, progress=progress)
                    if job.done():
                        break
                    time.sleep(1.0)
                pair = _collect_compare_pair_result(job, project, column, entry_a, entry_b)
                _store_cached_pair_result(project, column, entry_a, entry_b, pair)
        except GoogleAPICallError as e:
            log(f"Model comparison failed on {entry_a.tag} vs {entry_b.tag}: {e}")
            return ModelComparisonResult(kind="error", bq_error=str(e))
        total_bytes_billed += pair.bytes_billed
        pairs.append(pair)
        on_event("pair_done", index=idx, pair=pair)

    gb, cost_usd = bytes_to_gb_cost(total_bytes_billed)
    log(f"Compared {[e.key for e in entries]} on {column} ({gb:.3f} GB, ${cost_usd:.4f} actual)")
    on_event("done", gb=gb, cost_usd=cost_usd)
    return ModelComparisonResult(kind="results", gb=gb, cost_usd=cost_usd, pairs=pairs)


# --- Per-pair disagreement map (filtered, worst-first, cost-gated) ------
# A separate feature from compare_models()'s own aggregate/histogram/
# capped-sample above - "plot the differences on a map, filtered by
# functional_class/magnitude/etc" (explicit user ask, after seeing the
# compare report's existing disagreement table). compare_models()'s own
# sample is capped at _SAMPLE_CAP (200) and ordered only by whatever order
# the compare procedure's streamed rows happened to arrive in - fine for
# "a representative taste of the disagreements" but not for "show me
# every bad one that matches these filters" the way this feature needs.
#
# Unlike compare_models() (which has to call the opaque
# calc.model_registry_compare_models procedure and therefore can't get a
# pre-flight cost estimate - its real query is built via EXECUTE IMMEDIATE,
# see the module docstring), this is a plain two-table JOIN this module
# builds itself - a literal, dry-run-able query, so it CAN be estimated
# and gated the same $10-confirm way every other real query in this app
# is (reusing bq_sql_console.COST_CONFIRMATION_THRESHOLD_USD, so the
# threshold stays in exactly one place) - and building it ourselves is
# also what lets server-side filtering (functional_class, min abs diff)
# and a worst-first ORDER BY/LIMIT happen at all, neither of which the
# opaque procedure's own output supports.

MAP_POINTS_DEFAULT_LIMIT = 1000
# A hard technical ceiling even when the caller asks for "uncapped" -
# Leaflet markers aren't virtualized/clustered here, so tens of thousands
# of them would hang the browser tab regardless of how cheap the query
# itself is. fetch_pair_disagreement_map()'s own `truncated` flag says
# plainly whenever this ceiling (or the caller's own smaller limit) cut
# the result short, never silently.
MAP_POINTS_HARD_CAP = 20000


def _pair_disagreement_map_sql(
    project: str, entry_a: ModelEntry, entry_b: ModelEntry, column: str,
    max_functional_class: Optional[float], min_abs_diff: Optional[float], row_limit: int,
) -> tuple[str, list]:
    """Builds the plain JOIN this feature needs (never the opaque compare
    procedure - see the section comment above). `column` must already be
    a validated common metric column (checked by the one caller,
    fetch_pair_disagreement_map, before this is ever built) - BigQuery
    can't parameterize a column/identifier, so this is the one place a
    column name gets string-interpolated into SQL, and it's only safe
    because that check already happened. Every actual VALUE (the
    filters, the limit) is still a real bound query parameter, never
    interpolated."""
    col_a = f"ROUND(a.{column})" if column in _NEEDS_ROUNDING else f"a.{column}"
    col_b = f"ROUND(b.{column})" if column in _NEEDS_ROUNDING else f"b.{column}"
    ds_a, tbl_a = entry_a.archived_details_table.split(".", 1)
    ds_b, tbl_b = entry_b.archived_details_table.split(".", 1)

    where = [f"{col_a} IS NOT NULL", f"{col_b} IS NOT NULL", f"{col_a} != {col_b}"]
    params = [bigquery.ScalarQueryParameter("p_limit", "INT64", row_limit)]
    if max_functional_class is not None:
        where.append("a.functional_class <= @p_max_fc")
        params.append(bigquery.ScalarQueryParameter("p_max_fc", "FLOAT64", max_functional_class))
    if min_abs_diff is not None:
        where.append(f"ABS({col_a} - {col_b}) >= @p_min_diff")
        params.append(bigquery.ScalarQueryParameter("p_min_diff", "FLOAT64", min_abs_diff))

    sql = f"""
        SELECT
            a.here_segment_id AS segment_id, a.street_name AS street_name,
            a.functional_class AS functional_class,
            ST_Y(ST_CENTROID(a.geom)) AS lat, ST_X(ST_CENTROID(a.geom)) AS lon,
            {col_a} AS value_a, {col_b} AS value_b,
            ABS({col_a} - {col_b}) AS abs_diff
        FROM `{project}.{ds_a}.{tbl_a}` AS a
        JOIN `{project}.{ds_b}.{tbl_b}` AS b USING (here_segment_id)
        WHERE {" AND ".join(where)}
        ORDER BY abs_diff DESC
        LIMIT @p_limit
    """
    return sql, params


def fetch_pair_disagreement_map(
    project: str, entry_a: ModelEntry, entry_b: ModelEntry, column: str,
    max_functional_class: Optional[float] = None, min_abs_diff: Optional[float] = None,
    limit: Optional[int] = None, confirmed: bool = False,
) -> dict:
    """Dry-run-estimates, then (once cheap enough or confirmed) runs, the
    plain JOIN query above - same estimate-then-maybe-run shape
    bq_sql_console.run_sql_console() already uses for this app's other
    real ad-hoc queries, reusing its own $10 threshold so there's one
    definition of "needs confirming", not a second copy. The dry run's
    own bytes_processed is reported as the real cost too (not a second
    post-execution bytes_billed lookup) - valid here specifically because
    this query has no dynamic SQL (unlike model_registry_compare_models),
    so a dry run of it is an exact prediction of what running it actually
    costs, same assumption run_sql_console() already relies on for its
    own plain SELECT/WITH queries.

    `limit=None` means "uncapped" from the caller's point of view, but
    MAP_POINTS_HARD_CAP still applies underneath - see that constant's
    own comment. Returns one of:
      {"kind": "error", "bq_error": str}
      {"kind": "cost_estimate", "gb": float, "cost_usd": float}
      {"kind": "results", "points": [...], "gb": float, "cost_usd": float,
       "truncated": bool, "row_limit": int}
    """
    if column not in _METRIC_COLUMNS:
        return {"kind": "error", "bq_error": f"{column!r} isn't a valid metric column to plot."}
    if not entry_a.archived_details_table or not entry_b.archived_details_table:
        return {"kind": "error", "bq_error": "Missing archived details table for one of the selected models."}

    row_limit = MAP_POINTS_HARD_CAP if limit is None else max(1, min(int(limit), MAP_POINTS_HARD_CAP))
    # Request one extra row so "was this cut off" is knowable without a
    # second COUNT(*) query - the (row_limit + 1)th row itself is never
    # shown, just used as a truncation signal.
    sql, params = _pair_disagreement_map_sql(
        project, entry_a, entry_b, column, max_functional_class, min_abs_diff, row_limit + 1,
    )

    client = bigquery.Client(project=project)
    try:
        dry_job = client.query(sql, job_config=bigquery.QueryJobConfig(
            query_parameters=params, dry_run=True, use_query_cache=False))
    except GoogleAPICallError as e:
        return {"kind": "error", "bq_error": str(e)}
    gb, cost_usd = bytes_to_gb_cost(dry_job.total_bytes_processed or 0)

    if not confirmed and cost_usd > COST_CONFIRMATION_THRESHOLD_USD:
        return {"kind": "cost_estimate", "gb": gb, "cost_usd": cost_usd}

    try:
        job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
        rows = list(job.result())
    except GoogleAPICallError as e:
        return {"kind": "error", "bq_error": str(e)}

    truncated = len(rows) > row_limit
    rows = rows[:row_limit]
    # diff_bucket reuses the exact same buckets the compare report's own
    # histogram uses (_diff_bucket/_DIFF_BUCKET_LABELS) - lets the full-
    # page map (see app.py's /models/compare-map) color markers by the
    # same discrete buckets shown in that histogram, one source of truth
    # for what a bucket means rather than a second copy of the thresholds.
    points = [{
        "segment_id": r.segment_id, "street_name": r.street_name,
        "functional_class": r.functional_class, "lat": r.lat, "lon": r.lon,
        "value_a": r.value_a, "value_b": r.value_b, "abs_diff": round(r.abs_diff, 3),
        "diff_bucket": _diff_bucket(r.abs_diff),
    } for r in rows]
    return {
        "kind": "results", "points": points, "gb": gb, "cost_usd": cost_usd,
        "truncated": truncated, "row_limit": row_limit,
    }
