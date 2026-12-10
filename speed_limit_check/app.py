#!/usr/bin/env python3
"""Web UI for Archimedes, MooveAI's platform for data science on
movement data - currently the speed limit sign checker plus the
nationwide Speed-Limits Quality dashboard, both in this one app/deployment.

Local:
    python app.py

Then open http://127.0.0.1:5050 in a browser. Runs on localhost only.

Can also run as a Cloud Run service instead (via gunicorn, see
Dockerfile) - see README.md's "Deploying to Cloud Run" section for setup,
and the API keys/credentials this needs either way.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
import os
import re
import threading
import uuid
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, render_template, request, send_from_directory, url_for

import bq_writer
import precision_recalc
import preflight
import rmse_gauges
import run_maps
import road_signs_report
from batch_evaluator import (
    DAILY_COST_CAP_USD,
    MAX_SEGMENT_COUNT,
    STREETVIEW_RATE_PER_1000,
    VISION_RATE_PER_1000,
    BatchConfig,
    breakdown_by_functional_class,
    csv_path_if_exists,
    daily_spend_for_user,
    list_batches,
    read_status,
    run_batch,
    run_history_stats,
)
from find_bad_speed_limit import (
    CRITERIA_DEFS,
    DEFAULT_DATASET,
    DEFAULT_FOV,
    DEFAULT_HEADINGS,
    DEFAULT_KEYS_FILE,
    DEFAULT_PROJECT,
    GCS_CACHE_BUCKET,
    MAX_FOV,
    MIN_FOV,
    SIDE_MODES,
    STATE_RE,
    NoUsableApiKey,
    StreetViewAuthError,
    _validate_identifier,
    fetch_candidates,
    gcs_cache_pull,
    GCS_CACHE_PREFIX,
    _gcs_bucket,
    _gcs_object_key,
    gcs_cache_push,
    get_api_call_counts,
    load_keys_file,
    parse_headings,
    run_pipeline,
    table_name,
)
from quality_metrics import (
    DEFAULT_INFER_FIELD,
    GROUP_BY_CHOICES,
    QUALITY_METRIC_KEYS,
    QUALITY_METRICS,
    US_STATE_CODES,
    QualityFilters,
    default_table_name,
    fetch_custom_metric,
    fetch_custom_sample,
    fetch_network_sample,
    fetch_quality_metrics,
    fetch_sample_mismatches,
    full_table_name,
    list_evaluable_tables,
    list_infer_fields,
    list_table_columns,
    metric_labels,
    missing_columns_report,
)
from custom_metrics import ExpressionError, resolve_custom_criterion, resolve_custom_criterion_as_expression
from bq_sql_console import run_sql_console, sql_statement_kind
from model_library import (
    MAX_COMPARE_MODELS,
    bytes_to_gb_cost,
    compare_models,
    fetch_functional_class_population,
    fetch_pair_disagreement_map,
    find_model,
    list_common_columns,
    list_periods,
    list_states,
    list_tags,
)
from lane_library import (
    compare_lanes_pairs,
    fetch_lanes_functional_class_population,
    fetch_lanes_pair_disagreement_map,
    fetch_lanes_visualize_points,
    list_lanes_common_columns,
    list_lanes_periods,
    list_lanes_states,
    list_lanes_tags,
)
from precision_sample import (
    MAX_SAMPLE_SIZE as PRECISION_MAX_SAMPLE_SIZE,
    SAMPLING_METHODS,
    SamplingError as PrecisionSamplingError,
    fetch_segment_neighbor_context,
    run_precision_sample,
    summarize_segment_result,
)

# The Archimedes hub's model catalog - "Speed Limits" and "Lanes" each have
# a built tool today (this app); the rest are placeholders naming what
# MooveAI expects to add here, so the hub is truthful about what exists
# without promising a href that 404s.
HUB_MODELS = [
    {
        "name": "Speed Limits", "href": "/speed-limits", "icon": "speed_limits.svg",
        "description": "How the inferred speed-limit model performs against OSM/HERE/observed speeds nationwide, "
                       "a per-segment Street View sign check, and a batch evaluator across up to 1000 segments at once.",
    },
    {
        "name": "Lanes", "href": "/lanes", "icon": "lanes.svg",
        "description": "Lane-count results for CO/IL/NC/ND (not yet nationwide) - visualize one model, filtered by "
                       "functional class, or compare two archived periods of the same state (e.g. Jul vs. Oct 2026).",
    },
    {
        "name": "Construction Zones", "href": None, "icon": "construction_zones.svg",
        "description": "Results and performance for construction-zone detection - not yet available in Archimedes.",
    },
    {
        "name": "Accident Prediction", "href": None, "icon": "accident_prediction.svg",
        "description": "Results and performance for predicting where accidents are likely - not yet available in Archimedes.",
    },
    {
        "name": "Accident Detection", "href": None, "icon": "accident_detection.svg",
        "description": "Results and performance for detecting accidents from movement data - not yet available in Archimedes.",
    },
]

# The top nav's own tab set now varies by which model's pages you're on
# ("the tabs will change with the model selected at the home page" -
# explicit) - previously a fixed 5 links, all Speed-Limits-specific. Each
# entry is (display name, path); "Compare" on both sets points at the
# SAME /models/compare-map route, just with a different model_type query
# param - one implementation (see models_compare_map_page()), two nav
# entries. Adding a model here means adding its own entry (and, if it's
# reached via its own path prefix rather than exact paths, a branch in
# _current_nav_model_type() below) - never hand-edit layout.html's nav
# markup directly, it just loops over whichever list this picks.
NAV_TABS = {
    "speed_limits": [
        ("Quality", "/speed-limits"),
        ("Explore", "/explore"),
        ("Agent", "/agent"),
        ("Compare", "/models/compare-map?model_type=speed_limits"),
        ("Deploy", "/deploy"),
        ("Run", "/speed-limits-evaluator"),
    ],
    "lanes": [
        ("Explore", "/lanes"),
        ("Compare", "/models/compare-map?model_type=lanes"),
    ],
}


def _current_nav_model_type() -> str:
    """Which model's nav tab set the CURRENT request belongs to - the
    hub's model cards are the only place a user explicitly "picks" a
    model (by clicking into /speed-limits or /lanes), so this infers the
    pick back from whichever path they're now on rather than needing any
    stored selection/session state. /models/compare-map is shared by both
    models (see NAV_TABS above), so there it reads the model_type query
    param that got it there instead of the path. Defaults to
    "speed_limits" for every path that isn't lanes-prefixed - the
    original (and still only non-lanes) model, same as before this
    existed."""
    if request.path == "/models/compare-map":
        model_type = (request.args.get("model_type") or "speed_limits").strip()
        return model_type if model_type in NAV_TABS else "speed_limits"
    if request.path.startswith("/lanes"):
        return "lanes"
    return "speed_limits"


# Preselected table on the Speed-Limits Quality page, if it's still in
# the live calc_out.speed_limits_US* list (falls back to the first table
# in that list otherwise - see speed_limits_quality()). Bump this when a
# newer month's nationwide _details table becomes the one worth defaulting
# to; the table selector itself always reflects what's actually there.
DEFAULT_QUALITY_YEAR = "2026"
DEFAULT_QUALITY_MONTH = "08"

OUT_DIR = Path("output")
MAX_JOBS = 20  # cap in-memory job history for this long-lived local process

# Web UI form defaults - deliberately different from find_bad_speed_limit's
# own general-purpose CLI defaults (a single heading, narrower zoom, and
# walking every candidate's full length at close spacing is a lot more API
# calls than a sensible CLI baseline, but is what this tool's actual usage
# here has converged on for reliably catching a sign). Only take effect on
# a browser with nothing remembered yet in localStorage - see the "remember
# my last values" JS in index.html, which overrides these once anything's
# been saved.
WEB_DEFAULT_HEADINGS = "10"
WEB_DEFAULT_HEADINGS_RELATIVE = True
WEB_DEFAULT_FOV = 50
WEB_DEFAULT_AUTO_SIDE_OFFSET = False
WEB_DEFAULT_WALK_ALL = True
WEB_DEFAULT_WALK_SEGMENT = True
WEB_DEFAULT_WALK_SEGMENT_SPACING_M = 2
WEB_DEFAULT_SIDE_MODE = "sides"
WEB_DEFAULT_CANDIDATES = 3

# Speed-Limits Evaluator (batch) defaults - segment count/concurrency per
# the user's own spec; walk/side/headings/fov reuse the same "what
# actually works" defaults as the single-segment sign checker above.
EVALUATOR_DEFAULT_SEGMENT_COUNT = 1000
EVALUATOR_DEFAULT_CONCURRENCY = 10
MAX_EVALUATOR_CONCURRENCY = 30  # a sanity ceiling on the form, not a hard API limit
# Hard ceiling on segments per run (see batch_evaluator.MAX_SEGMENT_COUNT,
# the single source of truth this just re-exports for readability here) -
# independent of, and on top of, DAILY_COST_CAP_USD below.
MAX_EVALUATOR_SEGMENT_COUNT = MAX_SEGMENT_COUNT
EVALUATOR_MAX_JOBS_IN_MEMORY = 20  # cap on live threading.Event registry - old ones are done, don't need one
# Cap on the "preview these candidates on a map before running" endpoints
# (evaluator_preview_candidates/sign_checker_preview_candidates) -
# independent of segment_count/candidates, which can ask for up to 1000/50
# respectively: a preview is for eyeballing what a run would cover, not
# for actually processing, so it stays cheap and the map stays responsive
# regardless of how large a real run is configured for.
PREVIEW_MAX_SEGMENTS = 300

# Cap on Explore's "Network" view (quality_network_sample) - "just see the
# data," a capped, viewport-independent sample like every other map in this
# app, not an exhaustive network render. Sized a bit larger than
# PREVIEW_MAX_SEGMENTS: these are rendered as lines, not unclustered point
# markers, so more of them stays legible, and ORDER BY functional_class ASC
# already front-loads the arterial roads a capped sample most needs to show.
NETWORK_SAMPLE_MAX_SEGMENTS = 1500

# Load once at startup (not just inside run_pipeline's background thread) so
# GOOGLE_MAPS_API_KEY is available for embedding in a page - e.g. the
# Google Maps JavaScript API script tag - even before any job has run.
load_keys_file(DEFAULT_KEYS_FILE)

app = Flask(__name__)

# Resume any BigQuery appends (calc_out.signs, calc_tmp.precision_sample_*) a previous instance/run left unfinished -
# in the background, so startup never waits on BigQuery.
threading.Thread(target=bq_writer.replay_pending, args=(print,), daemon=True, name="bq-replay").start()

# In-memory job store. A single local user, one run at a time in practice,
# so a plain dict + lock is enough - no need for a task queue/DB here.
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()

# Separate in-memory job store for the Speed-Limits Quality page's own
# BigQuery queries - same pattern as JOBS/JOBS_LOCK above, but kept apart
# since the job shape is completely different (query filters/results, not
# a segment-checking pipeline) and the two are otherwise unrelated. Runs
# every quality query - a full-table aggregate scanning tens of millions
# of rows - in a background thread instead of blocking the page load, so
# the shell (filters form, table dropdown) renders immediately and the
# stats fill in once the query (or its cache hit) actually completes.
QUALITY_JOBS: dict[str, dict] = {}
QUALITY_JOBS_LOCK = threading.Lock()
MAX_QUALITY_JOBS = 20

# Batch evaluator runs are durable (status/results live in
# output/_batch_jobs/, see batch_evaluator.py) - this registry is only
# for cancelling a batch that's actually running in *this* process, via
# its threading.Event. It's fine for this to be lost on a restart (the
# batch's own background thread would already be gone too in that case);
# it's not the source of truth for status the way JOBS/QUALITY_JOBS are.
BATCH_CANCEL_EVENTS: dict[str, threading.Event] = {}
BATCH_CANCEL_EVENTS_LOCK = threading.Lock()

# Model Registry Compare's own job store, same pattern as JOBS/QUALITY_JOBS
# above - a compare can take a while (up to 3 sequential
# calc.model_registry_compare_models CALLs, each a real nationwide join),
# so /models/compare starts it in a background thread and returns a job_id
# immediately; the sidebar polls /models/compare/status/<job_id> for live
# progress (which pair, bytes processed so far) instead of the request
# blocking until every pair finishes - real feedback ("nothing changed on
# the main page... no progress meter") on the previous blocking version.
COMPARE_JOBS: dict[str, dict] = {}
COMPARE_JOBS_LOCK = threading.Lock()
MAX_COMPARE_JOBS = 20

# Precision sample's own job store (same pattern again) - run_precision_sample()
# can take many minutes (one Street View/Vision round trip per sampled
# segment, up to 1 + 2*max_walk_back of them) and spends real money, so the
# Quality page's top-of-page card starts it in a background thread and
# polls /speed-limits/precision-sample/status/<job_id> instead of blocking
# the request. Each job's own output directory (results.json/.csv/
# observations.csv + Street View images) lives under here, named by job_id,
# so the download routes below can find it after the job completes without
# needing a second lookup table.
PRECISION_JOBS: dict[str, dict] = {}
PRECISION_JOBS_LOCK = threading.Lock()
MAX_PRECISION_JOBS = 10  # lower than the other job stores - each one is a real-money run, not a cheap query
PRECISION_OUT_DIR = OUT_DIR / "_precision_jobs"

# "Always offer a stop button for any process expected to be longer than
# 1 minute" (explicit, standing rule - see CLAUDE.md) - same
# threading.Event mechanism the Evaluator's own BATCH_CANCEL_EVENTS
# already uses (see evaluator_cancel()), just for precision-sample's own
# job ids. In-memory only (same caveat as BATCH_CANCEL_EVENTS - can't
# cancel a run started by an instance that's since been replaced; that
# case is already covered by the existing "interrupted, resumable" path).
PRECISION_CANCEL_EVENTS: dict[str, threading.Event] = {}
PRECISION_CANCEL_EVENTS_LOCK = threading.Lock()


def _image_url(path: Path) -> str:
    return "/images/" + str(Path(path).relative_to(OUT_DIR)).replace(os.sep, "/")


def _now_label_suffix() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _requester_email() -> str:
    """The signed-in user's email, from the header IAP sets on every
    forwarded request (see CLAUDE.md's IAP notes) - falls back to
    "unknown" for local dev, where there's no IAP in front of the app."""
    raw = request.headers.get("X-Goog-Authenticated-User-Email", "")
    return raw.split(":", 1)[-1] if raw else "unknown"


# A small fixed, deliberately-chosen palette (not raw random colors, which
# can land on something illegible against white text) - which one a given
# user gets is deterministic (hashed from their email), not random per
# page load, so the same person's avatar looks the same everywhere.
_AVATAR_COLORS = ["#2f6fed", "#00b5ad", "#b25a00", "#7c3aed", "#c62828", "#1d8a4a", "#0e7490", "#a3168a"]


def _user_avatar_color(email: str) -> str:
    import hashlib
    digest = hashlib.sha256(email.encode("utf-8")).digest()
    return _AVATAR_COLORS[digest[0] % len(_AVATAR_COLORS)]


def _user_initials(email: str) -> str:
    """"jane.doe@moove.ai" -> "JD"; a single-token local part -> its first
    two letters; the "unknown" placeholder (no IAP, local dev) -> "?"."""
    if not email or email == "unknown":
        return "?"
    local_part = email.split("@", 1)[0]
    tokens = [t for t in re.split(r"[.\-_+]", local_part) if t]
    if not tokens:
        return local_part[:2].upper() or "?"
    if len(tokens) == 1:
        return tokens[0][:2].upper()
    return (tokens[0][0] + tokens[1][0]).upper()


@app.context_processor
def _inject_nav_context():
    """Available in every template (layout.html's header/footer chrome
    is shared by every page) - who's signed in (per _requester_email(),
    IAP-backed in production) and a deterministic avatar (initials +
    color) for them. There's no real profile photo available here - IAP
    only forwards an email, never a picture - so a generated avatar is
    the honest choice, not an approximation of a photo we don't have.

    `nav_tabs` is the current model's own top-nav tab set (see NAV_TABS/
    _current_nav_model_type() above) - layout.html just loops over it,
    so a new model's tab set only needs adding here, never in the
    template itself."""
    from datetime import datetime, timezone
    email = _requester_email()
    return {
        "nav_user_email": email,
        "nav_user_signed_in": email != "unknown",
        "nav_user_initials": _user_initials(email),
        "nav_user_color": _user_avatar_color(email),
        "current_year": datetime.now(timezone.utc).year,
        "nav_tabs": NAV_TABS[_current_nav_model_type()],
        # Model Registry Compare's column picker (both the sidebar's pills
        # and /models/compare-map's own <select>) default-selects and
        # bolds this one when it's among the common columns offered - the
        # same column the Quality page already treats as the headline
        # inferred-speed field (see quality_metrics.DEFAULT_INFER_FIELD's
        # own comment). Lanes' only comparable column (number_of_lanes)
        # never matches this, so it's simply never preferred there.
        "preferred_compare_column": DEFAULT_INFER_FIELD,
    }


def _google_maps_js_key() -> str:
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "")
    return "" if key == "your-key-here" else key


def _read_criteria_from_form(form) -> dict[str, tuple[bool, float]]:
    criteria = {}
    for c in CRITERIA_DEFS:
        enabled = form.get(f"crit_{c['key']}_enabled") is not None
        raw_value = form.get(f"crit_{c['key']}_value", "").strip()
        try:
            value = float(raw_value) if raw_value else c["default_value"]
        except ValueError:
            value = c["default_value"]
        criteria[c["key"]] = (enabled, value)
    return criteria


def _parse_csv_field(raw: str, *, upper: bool = False) -> tuple[str, ...]:
    """A comma-separated form field ("27601, 27603" or "Wake, Durham") into
    a tuple of trimmed, non-empty values - the same shape zip_codes/
    counties (and states/functional_classes) are threaded through as.
    Actual validity (5-digit zip, real county name) is checked downstream
    by find_bad_speed_limit.build_geo_filter_sql, not here."""
    return tuple((s.strip().upper() if upper else s.strip()) for s in raw.split(",") if s.strip())


def _quality_filters_from_args(args, *, require_infer_field: bool = False) -> tuple[QualityFilters | None, tuple | None]:
    """Common table/infer_field/param1/param2/states/fc/zip_codes/counties
    parsing shared by the Quality page's on-demand JSON endpoints
    (sample-mismatches, custom-test, custom-test/sample) - returns
    (QualityFilters, None) on success or (None, (response, status)) on a
    parse error, so callers can `filters, err = ...(); if err: return err`."""
    table_option = args.get("table", "").strip()
    dataset, _, table = table_option.partition(".")
    infer_field = args.get("infer_field", "").strip()
    if not (dataset and table) or (require_infer_field and not infer_field):
        msg = "Table and inferred field are required." if require_infer_field else "Table is required."
        return None, (jsonify({"error": msg}), 400)
    try:
        param1 = float(args.get("param1", "10") or 10)
        param2 = float(args.get("param2", "80") or 80)
    except ValueError:
        return None, (jsonify({"error": "Invalid mismatch/implausible-speed threshold."}), 400)
    states = _parse_csv_field(args.get("states", ""), upper=True)
    fcs_raw = _parse_csv_field(args.get("fc", ""))
    try:
        fcs = tuple(int(v) for v in fcs_raw)
    except ValueError:
        return None, (jsonify({"error": "Functional class(es) must be whole numbers."}), 400)
    zip_codes = _parse_csv_field(args.get("zip_codes", ""))
    counties = _parse_csv_field(args.get("counties", ""))
    filters = QualityFilters(
        project=DEFAULT_PROJECT, dataset=dataset, table=table, infer_field=infer_field or DEFAULT_INFER_FIELD,
        param1=param1, param2=param2, states=states, functional_classes=fcs,
        zip_codes=zip_codes, counties=counties,
    )
    return filters, None


def _preview_candidates_response(
    project: str, dataset: str, state: str, year: str, month: str,
    criteria: dict, zip_codes: tuple[str, ...], counties: tuple[str, ...], requested_count: int,
    custom_criterion_text: str = "",
):
    """Shared body of the "preview these candidates on a map before
    running" endpoints (sign checker + Evaluator launch pages) - the same
    fetch_candidates() call a real run would make, just capped at
    PREVIEW_MAX_SEGMENTS and returning JSON instead of kicking off a job.
    Walk/side/heading/fov settings don't affect *which* segments get
    selected (only how each one is later checked), so this only needs
    state/year/month/project/dataset/criteria/zip_codes/counties/count -
    a real subset of what evaluator_start()/run() read from their forms.
    custom_criterion_text (the Custom test box's raw text, carried over
    from the Quality page or typed directly here) is re-validated fresh
    against this specific table's live columns on every call - see
    custom_metrics.py's module docstring for why that can't be skipped."""
    if not (state and year and month):
        return jsonify({"error": "State, year, and month are all required."}), 400
    preview_limit = max(1, min(requested_count, PREVIEW_MAX_SEGMENTS))
    try:
        _validate_identifier(state, STATE_RE, "state (expected 2 letters, e.g. NC)")
        table = table_name(state, year, month)
        custom_criterion_sql = None
        if custom_criterion_text.strip():
            available_columns = list_table_columns(project, dataset, table)
            validated, _source, _explanation = resolve_custom_criterion_as_expression(
                custom_criterion_text, available_columns, DEFAULT_PROJECT,
            )
            custom_criterion_sql = validated.sql
        candidates = fetch_candidates(
            project, dataset, table, criteria, preview_limit, state=state, zip_codes=zip_codes, counties=counties,
            custom_criterion_sql=custom_criterion_sql,
        )
    except ExpressionError as e:
        return jsonify({"error": f"Custom test: {e}"}), 400
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500

    points = [
        {
            "segment_id": c.get("here_segment_id"), "lat": c.get("centroid_lat"), "lon": c.get("centroid_lon"),
            "street_name": c.get("street_name"), "functional_class": c.get("functional_class"),
        }
        for c in candidates
    ]
    return jsonify({
        "points": points,
        "shown": len(points),
        "requested": requested_count,
        "truncated": requested_count > preview_limit or len(points) >= preview_limit,
    })


def _new_job(state: str, year: str, month: str, segment_id: str | None, walk_all: bool, walk_segment: bool) -> str:
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "running",  # "running" | "done" | "error"
            "progress": 0.0,
            "message": "Starting...",
            "log": [],
            "result": None,
            "error": None,
            "state": state,
            "year": year,
            "month": month,
            "segment_id": segment_id,
            "walk_all": walk_all,
            "walk_segment": walk_segment,
        }
        while len(JOBS) > MAX_JOBS:
            del JOBS[next(iter(JOBS))]
    return job_id


def _update_job(job_id: str, **kwargs) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(kwargs)


def _get_job(job_id: str) -> dict | None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return dict(job) if job else None


def _run_job(
    job_id: str,
    state: str,
    year: str,
    month: str,
    project: str,
    dataset: str,
    max_candidates: int,
    criteria: dict[str, tuple[bool, float]],
    zip_codes: tuple[str, ...],
    counties: tuple[str, ...],
    custom_criterion_sql: str | None,
    segment_id: str | None,
    walk_all: bool,
    walk_segment: bool,
    walk_segment_spacing_m: float,
    side_mode: str,
    side_offset_m: float,
    auto_side_offset: bool,
    headings: tuple[int, ...],
    headings_relative: bool,
    fov: int,
) -> None:
    def log(msg: str) -> None:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["log"].append(msg)

    def progress(fraction: float, message: str) -> None:
        _update_job(job_id, progress=max(0.0, min(1.0, fraction)), message=message)

    try:
        result = run_pipeline(
            state,
            year,
            month,
            project=project,
            dataset=dataset,
            max_candidates=max_candidates,
            criteria=criteria,
            zip_codes=zip_codes,
            counties=counties,
            custom_criterion_sql=custom_criterion_sql,
            segment_id=segment_id,
            walk_all=walk_all,
            walk_segment=walk_segment,
            walk_segment_spacing_m=walk_segment_spacing_m,
            side_mode=side_mode,
            side_offset_m=side_offset_m,
            auto_side_offset=auto_side_offset,
            headings=headings,
            headings_relative=headings_relative,
            fov=fov,
            out_dir=OUT_DIR,
            keys_file=DEFAULT_KEYS_FILE,
            log=log,
            progress=progress,
        )
        _update_job(job_id, status="done", progress=1.0, result=result)
    except NoUsableApiKey as e:
        _update_job(job_id, status="error", error=str(e))
    except StreetViewAuthError as e:
        _update_job(
            job_id,
            status="error",
            error=(
                f"{e}\n\nThis means the API key, billing, or API enablement is broken - not that "
                "there's no imagery. Check that GOOGLE_MAPS_API_KEY is a real key with the Street "
                "View Static API enabled and billing active on its project."
            ),
        )
    except ValueError as e:  # bad state/year/month/project/dataset/segment_id
        _update_job(job_id, status="error", error=str(e))
    except Exception as e:  # BigQuery/Vision auth errors etc. - surface rather than hanging the UI
        _update_job(job_id, status="error", error=f"{type(e).__name__}: {e}")
    finally:
        bq_writer.flush()  # send this run's queued calc_out.road_signs rows now (still in the background)


def _new_quality_job() -> str:
    job_id = uuid.uuid4().hex
    with QUALITY_JOBS_LOCK:
        QUALITY_JOBS[job_id] = {
            "status": "running",  # "running" | "done" | "error"
            "message": "Running BigQuery query...",
            "error": None,
            "table_name_display": None,
            "filtered": False,
            "metrics": None,
            "breakdown": None,
            "metric_defs": [],
            "group_by": "none",
        }
        while len(QUALITY_JOBS) > MAX_QUALITY_JOBS:
            del QUALITY_JOBS[next(iter(QUALITY_JOBS))]
    return job_id


def _update_quality_job(job_id: str, **kwargs) -> None:
    with QUALITY_JOBS_LOCK:
        if job_id in QUALITY_JOBS:
            QUALITY_JOBS[job_id].update(kwargs)


def _get_quality_job(job_id: str) -> dict | None:
    with QUALITY_JOBS_LOCK:
        job = QUALITY_JOBS.get(job_id)
        return dict(job) if job else None


def _run_quality_job(job_id: str, base: QualityFilters, group_by: str, param1: float, param2: float) -> None:
    try:
        labels = metric_labels(param1, param2)
        metric_defs_view = [{"key": m["key"], "label": labels[m["key"]]} for m in QUALITY_METRICS]
        table_name_display = full_table_name(base)
        filtered = bool(base.states or base.functional_classes)
        _update_quality_job(
            job_id,
            table_name_display=table_name_display,
            filtered=filtered,
            metric_defs=metric_defs_view,
            group_by=group_by,
            message=f"Querying {table_name_display}...",
        )

        metrics_rows = fetch_quality_metrics(base)
        metrics_view = metrics_rows[0] if metrics_rows else None

        breakdown_view = None
        if group_by != "none":
            _update_quality_job(job_id, message="Querying the breakdown...")
            grouped = dataclasses.replace(base, group_by=group_by)
            breakdown_view = fetch_quality_metrics(grouped)

        _update_quality_job(job_id, status="done", metrics=metrics_view, breakdown=breakdown_view)
    except ValueError as e:
        _update_quality_job(job_id, status="error", error=str(e))
    except Exception as e:
        _update_quality_job(job_id, status="error", error=f"{type(e).__name__}: {e}")


def _new_compare_job() -> str:
    job_id = uuid.uuid4().hex
    with COMPARE_JOBS_LOCK:
        COMPARE_JOBS[job_id] = {
            "status": "running",  # "running" | "done" | "error"
            "error": None,
            "column": None,
            "pairs_total": 0,
            "pairs_done": 0,
            "current_pair_label": None,
            "current_pair_bytes_processed": 0,
            "current_pair_progress": None,  # 0-1 fraction from the running job's own query plan, or None
            "current_pair_cached": False,
            "current_pair_stage": None,  # "summary" or "sample" - which of the two queries is currently running
            "bytes_so_far": 0,  # sum of COMPLETED pairs' bytes_billed only
            "pairs": [],  # completed pairs' to_json(), in order
        }
        while len(COMPARE_JOBS) > MAX_COMPARE_JOBS:
            del COMPARE_JOBS[next(iter(COMPARE_JOBS))]
    return job_id


def _update_compare_job(job_id: str, **kwargs) -> None:
    with COMPARE_JOBS_LOCK:
        if job_id in COMPARE_JOBS:
            COMPARE_JOBS[job_id].update(kwargs)


def _get_compare_job(job_id: str) -> dict | None:
    with COMPARE_JOBS_LOCK:
        job = COMPARE_JOBS.get(job_id)
        return dict(job) if job else None


def _run_compare_job(job_id: str, column: str, entries: list, compare_fn=compare_models, model_type: str = "speed_limits") -> None:
    """Runs compare_fn() (model_library.compare_models by default, or
    lane_library.compare_lanes_pairs for a lanes comparison - see
    /models/compare's own model_type dispatch) in a background thread,
    translating its on_event callback into updates on this job's
    COMPARE_JOBS record. Both compare functions share the exact same
    on_event protocol/PairResult output shape (see
    lane_library.compare_lanes_pairs's own docstring for why that's
    deliberate), so this translation layer needs no model_type branching
    of its own. Never writes the final gb/cost_usd directly: the status
    route always recomputes them from bytes_so_far (+ whatever the
    in-progress pair has processed), so there's one formula, not two
    that could drift apart (see model_library.bytes_to_gb_cost)."""
    _update_compare_job(job_id, column=column)

    def on_event(event: str, **kw) -> None:
        if event == "start":
            _update_compare_job(job_id, pairs_total=kw["pairs_total"])
        elif event == "pair_started":
            # Dates, not the tag name - "avgspeed_only vs avgspeed_only"
            # (comparing two periods of the SAME tag, this feature's own
            # original cross-period use case) read as meaningless while
            # watching a long nationwide run; the two periods being
            # compared are the useful signal here, and the tag is already
            # shown in this report's own title above the progress bar.
            period_a = f'{kw["year_a"]}-{kw["month_a"]:02d}'
            period_b = f'{kw["year_b"]}-{kw["month_b"]:02d}'
            _update_compare_job(
                job_id, current_pair_label=f'{period_a} vs {period_b}',
                current_pair_bytes_processed=0, current_pair_progress=None, current_pair_cached=False,
                current_pair_stage=None,
            )
        elif event == "bytes_update":
            _update_compare_job(
                job_id, current_pair_bytes_processed=kw["bytes_processed"], current_pair_progress=kw.get("progress"),
                current_pair_stage=kw.get("stage"),
            )
        elif event == "pair_cached":
            _update_compare_job(job_id, current_pair_cached=True)
        elif event == "pair_partial":
            # The aggregate half of this pair (summary + histogram, no
            # sample yet) - "break it into parts, show each result"
            # (explicit): written into the SAME slot "pair_done" will
            # later overwrite, so a client polling mid-run already sees a
            # real (if incomplete) report instead of nothing.
            with COMPARE_JOBS_LOCK:
                job = COMPARE_JOBS.get(job_id)
                if job is not None:
                    idx = kw["index"]
                    pair_json = kw["pair"].to_json()
                    if idx < len(job["pairs"]):
                        job["pairs"][idx] = pair_json
                    else:
                        job["pairs"].append(pair_json)
        elif event == "pair_done":
            with COMPARE_JOBS_LOCK:
                job = COMPARE_JOBS.get(job_id)
                if job is not None:
                    pair = kw["pair"]
                    idx = kw["index"]
                    pair_json = pair.to_json()
                    if idx < len(job["pairs"]):
                        job["pairs"][idx] = pair_json
                    else:
                        job["pairs"].append(pair_json)
                    job["bytes_so_far"] = job.get("bytes_so_far", 0) + pair.bytes_billed
                    job["pairs_done"] = idx + 1
                    job["current_pair_bytes_processed"] = 0

    try:
        result = compare_fn(DEFAULT_PROJECT, column, entries, log=print, on_event=on_event)
    except Exception as e:
        _update_compare_job(job_id, status="error", error=f"{type(e).__name__}: {e}")
        return
    if result.kind == "error":
        _update_compare_job(job_id, status="error", error=result.bq_error)
        return
    # The authoritative final write, not just a status flip - "pairs" was
    # already built up incrementally via on_event's "pair_done" events
    # (what the live-polling UI sees mid-run), but this overwrites it with
    # result.pairs directly so the done state is always correct even if
    # an on_event call were ever missed, rather than depending on two
    # mechanisms agreeing.
    _update_compare_job(job_id, status="done", pairs=[p.to_json() for p in result.pairs])
    for pair in result.pairs:
        try:
            _record_compare_history(model_type, column, pair)
        except Exception as e:  # noqa: BLE001 - never fail a finished comparison over its own history record
            print(f"WARNING: could not record compare history: {type(e).__name__}: {e}")


def _precision_job_file(job_id: str) -> Path:
    return PRECISION_OUT_DIR / job_id / "_job.json"


def _persist_precision_job(job_id: str, job: dict) -> None:
    """Writes the job's record to disk (mirrored to GCS, asynchronously) so
    its status/progress survives an instance restart - without this, a
    restart mid-run left the page polling a job id this process had never
    heard of ("Unknown or expired precision-sample job") with no way back."""
    try:
        path = _precision_job_file(job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, default=str))
        tmp.replace(path)
        gcs_cache_push(path)
    except Exception as e:  # noqa: BLE001 - persistence is best-effort, never fails the run
        print(f"WARNING: could not persist precision job {job_id}: {type(e).__name__}: {e}")


def _load_persisted_precision_job(job_id: str) -> dict | None:
    """The durable copy of a job this process isn't running (e.g. started
    by an instance that has since been replaced). A record still saying
    "running" can't actually be running here, so it's reported as
    "interrupted" and, when its checkpoint survived, resumable."""
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return None
    path = _precision_job_file(job_id)
    try:
        gcs_cache_pull(path)
        job = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    checkpoint = Path(job.get("out_root") or PRECISION_OUT_DIR / job_id) / "_checkpoint.json"
    gcs_cache_pull(checkpoint)
    job["resumable"] = checkpoint.exists()
    if job.get("status") == "running":
        job["status"] = "interrupted"
        job["error"] = "The server restarted while this run was in progress." + (
            " Its checkpoint was saved, so it can be resumed without repeating finished segments." if job["resumable"] else ""
        )
    elif job.get("status") == "error":
        job["resumable"] = job["resumable"]
    return job


def _new_precision_job(state: str, functional_class_lt: int, sample_size: int, sampling_method: str = "A1", table: str | None = None, dataset: str | None = None) -> str:
    job_id = uuid.uuid4().hex
    with PRECISION_JOBS_LOCK:
        PRECISION_JOBS[job_id] = {
            "status": "running",  # "running" | "done" | "cancelled" | "error"
            "error": None,
            "state": state, "table": table, "dataset": dataset or DEFAULT_DATASET, "functional_class_lt": functional_class_lt, "sample_size": sample_size, "sampling_method": sampling_method,
            "message": "Starting...",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "segments_done": 0, "segments_total": sample_size, "current_segment_id": None,
            "segments": [],  # growing live table - see summarize_segment_result(); "show the segments ... as it evolves" (explicit)
            "results_by_id": {},  # full per-segment result dicts, keyed by segment_id - see the segment-context route below
            "api_calls": {"streetview": 0, "vision": 0},
            "payload": None,
            "out_root": str(PRECISION_OUT_DIR / job_id),
        }
        while len(PRECISION_JOBS) > MAX_PRECISION_JOBS:
            del PRECISION_JOBS[next(iter(PRECISION_JOBS))]
        _persist_precision_job(job_id, PRECISION_JOBS[job_id])
    return job_id


def _update_precision_job(job_id: str, **kwargs) -> None:
    with PRECISION_JOBS_LOCK:
        if job_id in PRECISION_JOBS:
            PRECISION_JOBS[job_id].update(kwargs)
            _persist_precision_job(job_id, PRECISION_JOBS[job_id])


def _get_precision_job(job_id: str) -> dict | None:
    with PRECISION_JOBS_LOCK:
        job = PRECISION_JOBS.get(job_id)
        if job:
            return dict(job)
    return _load_persisted_precision_job(job_id)


def _register_precision_cancel_event(job_id: str) -> threading.Event:
    """"Always offer a stop button for any process expected to be longer
    than 1 minute" (explicit) - same threading.Event mechanism the
    Evaluator's own BATCH_CANCEL_EVENTS already uses. Registered right
    before run_precision_sample() starts, removed in a `finally` once it
    returns (however it returns) so this never leaks an entry for a job
    that's already finished."""
    event = threading.Event()
    with PRECISION_CANCEL_EVENTS_LOCK:
        PRECISION_CANCEL_EVENTS[job_id] = event
        while len(PRECISION_CANCEL_EVENTS) > MAX_PRECISION_JOBS:
            del PRECISION_CANCEL_EVENTS[next(iter(PRECISION_CANCEL_EVENTS))]
    return event


def _append_precision_segment_rows(job_id: str, result: dict) -> None:
    """Grows this job's live "segments compared so far" table - "show the
    segments compared and table created ... as it evolves" (explicit) -
    one write per finished segment, same cadence _update_precision_job
    already persists at for every other field, not a new high-frequency
    hook. Also remembers the FULL result (keyed by segment_id, not just
    the lightweight summarize_segment_result() row) - needed by the
    on-demand "segment context" route below (neighbor speed limits,
    city/state) while the job is still RUNNING, before the final
    payload["results"] list exists."""
    rows = summarize_segment_result(result)
    with PRECISION_JOBS_LOCK:
        job = PRECISION_JOBS.get(job_id)
        if job is not None:
            job.setdefault("segments", []).extend(rows)
            seg_id = result.get("segment_id")
            if seg_id:
                job.setdefault("results_by_id", {})[seg_id] = result
            _persist_precision_job(job_id, job)


def _run_precision_job(job_id: str, table: str, state: str, functional_class_lt: int, sample_size: int, api_key: str, resume: bool = False, sampling_method: str = "A1") -> None:
    """Runs run_precision_sample() in a background thread, translating its
    on_event callback into updates on this job's PRECISION_JOBS record -
    same pattern as _run_quality_job/_run_compare_job above. API-call
    counts are read from find_bad_speed_limit's own process-wide counters
    (get_api_call_counts) on every segment_done event - the same
    established convention batch_evaluator.py's live progress already uses
    (see this app's CLAUDE.md), not a second counting mechanism."""
    out_root = Path(PRECISION_OUT_DIR / job_id)
    cancel_event = _register_precision_cancel_event(job_id)

    def on_event(event: str, **kw) -> None:
        if event == "preflight":
            _update_precision_job(job_id, message=kw["message"])
        if event == "sampling":
            _update_precision_job(job_id, message="Sampling segments from BigQuery...")
        if event == "resuming":
            _update_precision_job(job_id, segments_done=kw["already_done"], message="Resuming from the saved checkpoint...")
        if event == "segment_done":
            result = kw["result"]
            _append_precision_segment_rows(job_id, result)
            _update_precision_job(
                job_id, segments_done=kw["index"], segments_total=kw["total"],
                current_segment_id=result.get("segment_id"), api_calls=get_api_call_counts(),
            )

    try:
        payload = run_precision_sample(
            project=DEFAULT_PROJECT, dataset=DEFAULT_DATASET, table=table, state=state,
            functional_class_lt=functional_class_lt, sample_size=sample_size, sampling_method=sampling_method,
            api_key=api_key, out_root=out_root, on_event=on_event, log=print, cancel_event=cancel_event,
            resume_from=out_root if resume else None,
            # Tuned per real pilot runs (see precision_sample.py's own CLI
            # defaults in run_precision_sample.sh) - a single camera-forward,
            # 15-degrees-right heading and 10m stepping along each segment's
            # full length, not just its centroid.
            headings=(15,), headings_relative=True, walk_segment=True, walk_segment_spacing_m=10.0,
        )
    except preflight.RunPaused as e:
        _update_precision_job(job_id, status="paused", error=str(e))
        return
    except (PrecisionSamplingError, StreetViewAuthError, NoUsableApiKey, preflight.PreflightError) as e:
        _update_precision_job(job_id, status="error", error=str(e))
        return
    except Exception as e:
        _update_precision_job(job_id, status="error", error=f"{type(e).__name__}: {e}")
        return
    finally:
        with PRECISION_CANCEL_EVENTS_LOCK:
            PRECISION_CANCEL_EVENTS.pop(job_id, None)
    final_status = "cancelled" if cancel_event.is_set() else "done"
    _update_precision_job(job_id, status=final_status, payload=payload, api_calls=payload["api_calls"])


# --- Precision-sample launched from a Model Registry Compare report -----
# "for each of the disagreements in the filtered results on that compare
# table I want to be able to create a csv ... and submit it for the
# quality checker ... to generate a true quality comparison between the
# maps" (explicit) - precision_sample.py is the right tool for "a true
# quality comparison between the maps" (it's the one feature that checks
# Street View ground truth and reports Precision/Recall/RMSE for OSM vs
# HERE vs the Model, not just "is this one value right") - this just
# gives it a second way to pick which segments to check (an explicit
# list instead of a random weighted draw), reusing every other part of
# the exact same pipeline (job store, resumability, cost posture).
#
# "Reports that take substantial time should always be saved and made
# easy to retrieve in the application right next to where they are
# generated" (explicit, standing instruction - see also this app's
# CLAUDE.md) - a precision-sample job is ALREADY durably persisted
# (_persist_precision_job, disk + GCS) and listable on the Quality page,
# but that list isn't scoped to one specific compare pair. _PRECISION_COMPARE_INDEX
# is a small, durable (disk + GCS, same mirroring as every other durable
# record here) map from (model_type, the pair's two keys sorted, column)
# to every job id ever launched from it, so the Compare report itself can
# show "previous quality checks for this pair" even after a reload or a
# new session - not just while the tab that launched it is still open.

_PRECISION_COMPARE_INDEX_FILE = PRECISION_OUT_DIR / "_compare_index.json"
_PRECISION_COMPARE_INDEX_LOCK = threading.Lock()


def _compare_pair_index_key(model_type: str, key_a: str, key_b: str, column: str) -> str:
    # Order-independent (A-vs-B and B-vs-A are the same comparison).
    return f"{model_type}:{'|'.join(sorted([key_a, key_b]))}:{column}"


def _record_precision_job_for_pair(model_type: str, key_a: str, key_b: str, column: str, job_id: str) -> None:
    with _PRECISION_COMPARE_INDEX_LOCK:
        gcs_cache_pull(_PRECISION_COMPARE_INDEX_FILE)
        try:
            index = json.loads(_PRECISION_COMPARE_INDEX_FILE.read_text())
        except (OSError, ValueError):
            index = {}
        key = _compare_pair_index_key(model_type, key_a, key_b, column)
        index.setdefault(key, [])
        if job_id not in index[key]:
            index[key].append(job_id)
        try:
            _PRECISION_COMPARE_INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = _PRECISION_COMPARE_INDEX_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(index))
            tmp.replace(_PRECISION_COMPARE_INDEX_FILE)
            gcs_cache_push(_PRECISION_COMPARE_INDEX_FILE)
        except OSError as e:
            print(f"WARNING: could not persist precision/compare index: {type(e).__name__}: {e}")


def _precision_jobs_for_pair(model_type: str, key_a: str, key_b: str, column: str) -> list[dict]:
    gcs_cache_pull(_PRECISION_COMPARE_INDEX_FILE)
    try:
        index = json.loads(_PRECISION_COMPARE_INDEX_FILE.read_text())
    except (OSError, ValueError):
        return []
    job_ids = index.get(_compare_pair_index_key(model_type, key_a, key_b, column), [])
    out = []
    for jid in reversed(job_ids):  # newest first
        job = _get_precision_job(jid)
        if job is not None:
            out.append({
                "job_id": jid, "status": job.get("status"), "error": job.get("error"),
                "created_at": job.get("created_at"),
                "segments_done": job.get("segments_done"), "segments_total": job.get("segments_total"),
                "payload": job.get("payload"),
            })
    return out


_COMPARE_HISTORY_INDEX_FILE = PRECISION_OUT_DIR.parent / "_compare_history_index.json"
_COMPARE_HISTORY_INDEX_LOCK = threading.Lock()
MAX_COMPARE_HISTORY_PER_PAIR = 20


def _compare_history_pair_key(model_type: str, key_a: str, key_b: str) -> str:
    # Order-independent (A-vs-B and B-vs-A are the same pair) - the UNION
    # across every column ever compared for this exact pair, not scoped
    # to one column, since that's what "include list of past comparisons
    # ... for all those comparing the same pair of tables" (explicit)
    # asks for.
    return f"{model_type}:{'|'.join(sorted([key_a, key_b]))}"


def _record_compare_history(model_type: str, column: str, pair) -> None:
    """Durably records one completed pair comparison (a model_library/
    lane_library PairResult) into the "past comparisons for this pair"
    list - "I don't need to ask for a new comparison to get that list"
    (explicit): the Compare page's own top card reads this list on
    arrival, before any Compare button is ever clicked. Mirrors
    _record_precision_job_for_pair's own disk+GCS pattern (this app's
    established convention), just keyed by pair alone (not pair+column -
    see _compare_history_pair_key). Called once per PAIR in a compare
    job's result (a 2-3 model selection produces more than one pair)."""
    if not pair.key_a or not pair.key_b:
        return
    gb, cost_usd = bytes_to_gb_cost(pair.bytes_billed)
    entry = {
        "column": column, "completed_at": datetime.now(timezone.utc).isoformat(),
        "total_segments": pair.total_segments, "agree_count": pair.agree_count,
        "agree_pct": (pair.agree_count / pair.total_segments) if pair.total_segments else None,
        "avg_abs_diff": pair.avg_abs_diff, "gb": gb, "cost_usd": cost_usd,
        "key_a": pair.key_a, "key_b": pair.key_b,
    }
    with _COMPARE_HISTORY_INDEX_LOCK:
        gcs_cache_pull(_COMPARE_HISTORY_INDEX_FILE)
        try:
            index = json.loads(_COMPARE_HISTORY_INDEX_FILE.read_text())
        except (OSError, ValueError):
            index = {}
        key = _compare_history_pair_key(model_type, pair.key_a, pair.key_b)
        entries = index.setdefault(key, [])
        entries.insert(0, entry)
        del entries[MAX_COMPARE_HISTORY_PER_PAIR:]
        try:
            _COMPARE_HISTORY_INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = _COMPARE_HISTORY_INDEX_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(index))
            tmp.replace(_COMPARE_HISTORY_INDEX_FILE)
            gcs_cache_push(_COMPARE_HISTORY_INDEX_FILE)
        except OSError as e:
            print(f"WARNING: could not persist compare history index: {type(e).__name__}: {e}")


def _compare_history_for_pair(model_type: str, key_a: str, key_b: str) -> list[dict]:
    gcs_cache_pull(_COMPARE_HISTORY_INDEX_FILE)
    try:
        index = json.loads(_COMPARE_HISTORY_INDEX_FILE.read_text())
    except (OSError, ValueError):
        return []
    return index.get(_compare_history_pair_key(model_type, key_a, key_b), [])


def _run_precision_job_for_segments(
    job_id: str, dataset: str, table: str, state: str, segment_ids: list[str], api_key: str, source_context: dict,
) -> None:
    """Same translation as _run_precision_job above, for a run launched
    against an explicit segment list (see run_precision_sample's own
    `segment_ids`/`source_context` params) rather than a random draw -
    kept as its own small function (not a parameterized merge of the two)
    since the two call sites differ in exactly which run_precision_sample
    kwargs they pass, matching this app's own established preference for
    a little duplication over a shared helper with several optional
    branches."""
    out_root = Path(PRECISION_OUT_DIR / job_id)
    cancel_event = _register_precision_cancel_event(job_id)

    def on_event(event: str, **kw) -> None:
        if event == "preflight":
            _update_precision_job(job_id, message=kw["message"])
        if event == "sampling":
            _update_precision_job(job_id, message="Looking up the selected segments...")
        if event == "segment_done":
            result = kw["result"]
            _append_precision_segment_rows(job_id, result)
            _update_precision_job(
                job_id, segments_done=kw["index"], segments_total=kw["total"],
                current_segment_id=result.get("segment_id"), api_calls=get_api_call_counts(),
            )

    try:
        payload = run_precision_sample(
            project=DEFAULT_PROJECT, dataset=dataset, table=table, state=state,
            segment_ids=segment_ids, source_context=source_context,
            api_key=api_key, out_root=out_root, on_event=on_event, log=print, cancel_event=cancel_event,
            # Same tuned defaults _run_precision_job uses for every other
            # precision-sample run (see that function's own comment).
            headings=(15,), headings_relative=True, walk_segment=True, walk_segment_spacing_m=10.0,
        )
    except preflight.RunPaused as e:
        _update_precision_job(job_id, status="paused", error=str(e))
        return
    except (PrecisionSamplingError, StreetViewAuthError, NoUsableApiKey, preflight.PreflightError) as e:
        _update_precision_job(job_id, status="error", error=str(e))
        return
    except Exception as e:
        _update_precision_job(job_id, status="error", error=f"{type(e).__name__}: {e}")
        return
    finally:
        with PRECISION_CANCEL_EVENTS_LOCK:
            PRECISION_CANCEL_EVENTS.pop(job_id, None)
    final_status = "cancelled" if cancel_event.is_set() else "done"
    _update_precision_job(job_id, status=final_status, payload=payload, api_calls=payload["api_calls"])


@app.route("/", methods=["GET"])
def hub():
    """The hub page: MooveAI's model catalog. Kept to just that - the
    "Explore" nav item and its live sample map live on their own page
    (see explore_page() below), not here; don't re-merge them, that was
    tried and explicitly reverted ("the main page should not have
    explore, it should have the models")."""
    return render_template("hub.html", models=HUB_MODELS)


@app.route("/explore", methods=["GET"])
def explore_page():
    """The Explore page: a live sample map, not a canned screenshot - and
    the table/metric/states/threshold it's exploring are all changeable
    from the page itself (a plain GET form, same "submit -> page reloads
    with these query params baked into the map's own auto-fetch" pattern
    as the Quality page's main filters form), not fixed to "vs. OSM"
    nationwide. Uses the same default-table logic as the Quality page
    (_table_options_and_default) and the same /speed-limits/sample-mismatches
    endpoint the Quality page's own issue map calls - no separate query
    path to keep in sync."""
    table_options, selected_table_option, sample_map_error = _table_options_and_default(
        request.args.get("table", "").strip()
    )
    sample_map_infer_field = DEFAULT_INFER_FIELD
    if not sample_map_error:
        try:
            dataset, _, table = selected_table_option.partition(".")
            infer_field_options = list_infer_fields(DEFAULT_PROJECT, dataset, table)
            sample_map_infer_field = (
                DEFAULT_INFER_FIELD if DEFAULT_INFER_FIELD in infer_field_options
                else (infer_field_options[0] if infer_field_options else DEFAULT_INFER_FIELD)
            )
        except Exception as e:
            sample_map_error = f"{type(e).__name__}: {e}"

    requested_metric = request.args.get("metric", "").strip()
    selected_metric = requested_metric if requested_metric in QUALITY_METRIC_KEYS else "diff_osm"
    try:
        selected_param1 = float(request.args.get("param1", "10") or 10)
    except ValueError:
        selected_param1 = 10.0
    if selected_param1 == int(selected_param1):
        selected_param1 = int(selected_param1)  # "10" in the form, not "10.0"
    selected_states = request.args.get("states", "").strip()
    # "Mismatches" (the original, vs. OSM/HERE/observed) or "Network" ("we
    # just see the data... width by fc, color by speed limit" - explicit) -
    # a real GET param like every other filter here, so reloading/bookmarking
    # a mode sticks, same convention this page's table/metric/states/param1
    # already follow.
    selected_mode = request.args.get("mode", "").strip()
    if selected_mode not in ("mismatches", "network"):
        selected_mode = "mismatches"

    return render_template(
        "explore.html",
        table_options=table_options,
        sample_map_table=selected_table_option,
        sample_map_infer_field=sample_map_infer_field,
        sample_map_error=sample_map_error,
        quality_metric_choices=[{"key": m["key"], "name": m["name"], "description": m["description"]} for m in QUALITY_METRICS],
        selected_metric=selected_metric,
        selected_param1=selected_param1,
        selected_states=selected_states,
        selected_mode=selected_mode,
        us_state_codes=US_STATE_CODES,
    )


@app.route("/deploy", methods=["GET"])
def deploy_info():
    """A reference page, not a live dashboard - Archimedes has no wired-up
    Cloud Run/GCP Admin API calls to report real-time revision/traffic
    status, so this deliberately only states documented, static facts
    (see speed_limit_check/CLAUDE.md's deployment notes and README.md's
    "Deploying to Cloud Run" section, which this mirrors) rather than
    implying it's monitoring anything live."""
    return render_template(
        "deploy_info.html",
        service_name="speed-limit-check",
        project_id="moove-platform-testing-data",
        region="us-central1",
        bucket_name="archimedes-control",
        service_url="https://speed-limit-check-233134271134.us-central1.run.app",
        public_domain="https://archimedes.moove.ai",
    )


def _table_options_and_default(requested_table: str = ""):
    """Live, not hardcoded - so the selector always matches whatever tables
    (calc_out's speed_limits_US* family, and archimedes_api's
    speed_limits_infer* views) actually exist, without this app needing
    to know about a new one in advance. Each option's dropdown value is
    "dataset.table" since the two sources live in different datasets.
    This is a fast, cached metadata-only query (see quality_metrics.py) -
    only the actual aggregate metrics query is slow. Shared by every page
    that needs a table selector defaulted sensibly: the Quality page, the
    standalone Agent page, and the Explore page's sample map.
    Returns (table_options, selected_option, error)."""
    try:
        table_options = [f"{t['dataset']}.{t['table']}" for t in list_evaluable_tables(DEFAULT_PROJECT)]
        error = None
    except Exception as e:
        table_options = []
        error = f"Could not list evaluable tables: {type(e).__name__}: {e}"

    default_table = f"{DEFAULT_DATASET}.{default_table_name(DEFAULT_QUALITY_YEAR, DEFAULT_QUALITY_MONTH)}"
    selected_option = requested_table or (default_table if default_table in table_options else (table_options[0] if table_options else default_table))
    return table_options, selected_option, error


@app.route("/agent", methods=["GET"])
def agent_page():
    """A standalone home for the Custom test/"Ask Archimedes" AI agent
    capability (see custom_metrics.py) - the same box also lives on the
    Speed-Limits Quality page (see _ask_archimedes.html, included by
    both). Needs its own minimal table selector since the underlying
    /speed-limits/custom-test(/sample) endpoints require a specific
    table to validate a comparison's column names against, even for a
    pure Q&A question - there's no page-independent "default table" a
    comparison could run against otherwise."""
    table_options, selected_option, error = _table_options_and_default(request.args.get("table", "").strip())
    return render_template(
        "agent.html",
        table_options=table_options,
        selected_table=selected_option,
        error=error,
        us_state_codes=US_STATE_CODES,
    )


@app.route("/speed-limits/precision-sample", methods=["POST"])
def speed_limits_precision_sample_start():
    """Starts the precision-sample pilot (precision_sample.py) as a
    background job from the card at the top of the Quality page - see
    _run_precision_job for why this can't just run inline (minutes of
    real Street View/Vision spend). Exposes exactly the 3 parameters the
    card asks for (state, functional_class_lt, sample_size); every other
    run_precision_sample() parameter uses the same tuned defaults
    run_precision_sample.sh pins for the CLI pilot."""
    data = request.get_json(silent=True) or {}
    state = (data.get("state") or "").strip().upper()
    try:
        functional_class_lt = int(data.get("functional_class_lt"))
        sample_size = int(data.get("sample_size"))
    except (TypeError, ValueError):
        return jsonify({"error": "functional_class_lt and sample_size must be integers."}), 400
    if not STATE_RE.match(state):
        return jsonify({"error": "state must be a 2-letter code, e.g. CO."}), 400
    if not (1 <= sample_size <= PRECISION_MAX_SAMPLE_SIZE):
        return jsonify({"error": f"sample_size must be between 1 and {PRECISION_MAX_SAMPLE_SIZE}."}), 400
    sampling_method = (data.get("sampling_method") or "A1").strip().upper()
    if sampling_method not in SAMPLING_METHODS:
        return jsonify({"error": f"sampling_method must be one of {', '.join(SAMPLING_METHODS)}."}), 400

    load_keys_file(DEFAULT_KEYS_FILE)
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not api_key or api_key == "your-key-here":
        return jsonify({"error": "No usable GOOGLE_MAPS_API_KEY configured on this server."}), 500

    try:
        table = table_name(state, DEFAULT_QUALITY_YEAR, DEFAULT_QUALITY_MONTH)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    job_id = _new_precision_job(state, functional_class_lt, sample_size, sampling_method, table=table)
    thread = threading.Thread(
        target=_run_precision_job, args=(job_id, table, state, functional_class_lt, sample_size, api_key), kwargs={"sampling_method": sampling_method}, daemon=True,
    )
    thread.start()
    return jsonify({"job_id": job_id}), 202


def _list_precision_runs(limit: int = 20) -> list[dict]:
    """Summaries (newest first) of every precision-sample run this app has a durable record of - this instance's disk
    plus, when the GCS cache is configured, runs started by instances that no longer exist. Each carries what the
    Previous runs list needs; the full results are fetched on demand through the normal status route."""
    stamps: dict[str, float] = {}
    if PRECISION_OUT_DIR.exists():
        for p in PRECISION_OUT_DIR.glob("*/_job.json"):
            stamps[p.parent.name] = p.stat().st_mtime
    if GCS_CACHE_BUCKET:
        try:
            for blob in _gcs_bucket().list_blobs(prefix=_gcs_object_key(PRECISION_OUT_DIR) + "/"):
                if blob.name.endswith("/_job.json"):
                    stamps.setdefault(blob.name.rsplit("/", 2)[-2], blob.updated.timestamp() if blob.updated else 0.0)
        except Exception as e:  # noqa: BLE001 - the local list is still useful
            print(f"WARNING: could not list precision runs in GCS: {type(e).__name__}: {e}")
    runs = []
    for job_id in sorted(stamps, key=lambda j: stamps[j], reverse=True)[:limit]:
        job = _get_precision_job(job_id)
        if not job:
            continue
        runs.append({
            "job_id": job_id, "status": job.get("status"), "state": job.get("state"),
            "functional_class_lt": job.get("functional_class_lt"), "sample_size": job.get("sample_size"),
            "segments_done": job.get("segments_done"), "segments_total": job.get("segments_total"),
            "created_at": job.get("created_at") or datetime.fromtimestamp(stamps[job_id], timezone.utc).isoformat(),
            "resumable": bool(job.get("resumable")),
        })
    return runs


def _run_precision_recalc(job_id: str) -> None:
    """Background thread for the "Calculate missing values" button: recomputes what an older finished run lacks (see
    precision_recalc.py - no imagery spend) and stores the result back into the job's durable record."""
    job = _get_precision_job(job_id)
    cfg = (job.get("payload") or {}).get("config") or {}
    try:
        new_payload = precision_recalc.recalculate(
            job["payload"], project=cfg["project"], dataset=cfg["dataset"], table=cfg["table"],
            on_progress=lambda msg: _update_precision_job(job_id, recalc={"status": "running", "message": msg}),
        )
        try:
            out_root = Path(job["out_root"])
            (out_root / "results.json").write_text(json.dumps(new_payload, indent=2, default=str))
            gcs_cache_push(out_root / "results.json")
        except OSError:
            pass
        _update_precision_job(job_id, payload=new_payload, recalc={"status": "done", "message": "Missing values calculated."})
    except Exception as e:  # noqa: BLE001
        _update_precision_job(job_id, recalc={"status": "error", "message": f"{type(e).__name__}: {e}"})


@app.route("/speed-limits/precision-sample/<job_id>/recalculate", methods=["POST"])
def speed_limits_precision_sample_recalculate(job_id):
    """The "Calculate missing values" button on a previous run: fills in Recall / RMSE (sample and inferred), the sign
    snippets and the map geometry an older run didn't store. No Street View/Vision/Gemini calls - only free arithmetic,
    cached files and two small read-only BigQuery SELECTs (a dry-run cost is checked first; above the usual $10
    threshold it asks for confirmation)."""
    job = _get_precision_job(job_id)
    if not job or job.get("status") != "done" or not job.get("payload"):
        return jsonify({"error": "Only a finished run can be recalculated."}), 409
    if (job.get("recalc") or {}).get("status") == "running":
        return jsonify({"job_id": job_id, "already_running": True}), 202
    cfg = job["payload"].get("config") or {}
    if not all(cfg.get(k) for k in ("project", "dataset", "table")):
        return jsonify({"error": "This run's record has no table configuration to recalculate against."}), 409
    data = request.get_json(silent=True) or {}
    try:
        estimate = precision_recalc.estimate_geometry_cost(cfg["project"], cfg["dataset"], cfg["table"], job["payload"].get("results", []), job["payload"])
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    from bq_sql_console import COST_CONFIRMATION_THRESHOLD_USD
    if estimate["cost_usd"] > COST_CONFIRMATION_THRESHOLD_USD and not data.get("confirmed"):
        return jsonify({"needs_confirmation": True, "estimate": estimate}), 200
    with PRECISION_JOBS_LOCK:
        PRECISION_JOBS[job_id] = {**job, "recalc": {"status": "running", "message": "Starting..."}}
        PRECISION_JOBS[job_id].pop("resumable", None)
        _persist_precision_job(job_id, PRECISION_JOBS[job_id])
    threading.Thread(target=_run_precision_recalc, args=(job_id,), daemon=True).start()
    return jsonify({"job_id": job_id, "estimate": estimate}), 202


RMSE_GAUGE_CACHE = OUT_DIR / "_rmse_gauges" / "gauges.json"
RMSE_JOB: dict = {"status": "idle", "method": None, "message": "", "error": None, "estimate": None}
RMSE_JOB_LOCK = threading.Lock()


def _iter_precision_payloads():
    """The stored payload of every finished precision-sample run (local disk + GCS mirror)."""
    for r in _list_precision_runs(limit=1000):
        if r.get("status") != "done":
            continue
        job = _get_precision_job(r["job_id"])
        if job and job.get("payload"):
            yield job["payload"]


def _run_rmse_job(method: str) -> None:
    """Background thread for the RMSE gauges' "Update": recomputes ONE combining method (inferred-overall RMSE from the saved
    precision-sample runs - rmse_gauges.py) and rewrites its cache entry. Reads local/GCS run files only, no BigQuery."""
    def finish(**kw):
        with RMSE_JOB_LOCK:
            RMSE_JOB.update(kw)
    try:
        finish(message="Reading the saved precision-sample runs...")
        payloads = list(_iter_precision_payloads())
        known = rmse_gauges.load_cache(RMSE_GAUGE_CACHE).get("domain_counts", {})
        missing = rmse_gauges.domains_missing_counts(payloads, known)
        if missing:   # runs saved before per-source counts existed: one small read-only COUNT per state/class, once, then cached
            from bq_sql_console import BQ_ON_DEMAND_PRICE_PER_TIB_USD, COST_CONFIRMATION_THRESHOLD_USD
            finish(message=f"Counting how many segments each source has a value for ({len(missing)} state/class domain(s), read-only BigQuery)...")
            fetched, _ = rmse_gauges.fetch_domain_counts(
                missing, max_cost_usd=COST_CONFIRMATION_THRESHOLD_USD, price_per_tib=BQ_ON_DEMAND_PRICE_PER_TIB_USD)
            rmse_gauges.save_domain_counts(RMSE_GAUGE_CACHE, fetched)
            known = {**known, **fetched}
        entry = rmse_gauges.compute_precision(payloads, method, domain_counts=known)
        rmse_gauges.save_entry(RMSE_GAUGE_CACHE, method, entry)
        finish(status="idle", message="", error=None, estimate=None)
    except Exception as e:  # noqa: BLE001
        finish(status="error", error=f"{type(e).__name__}: {e}", message="")


@app.route("/speed-limits/rmse-gauges")
def speed_limits_rmse_gauges():
    """The cached RMSE gauge values for one stats method (no BigQuery, no recomputation) plus the current update job."""
    method = request.args.get("method") or rmse_gauges.DEFAULT_METHOD
    if method not in rmse_gauges.METHODS:
        return jsonify({"error": f"method must be one of {', '.join(rmse_gauges.METHODS)}."}), 400
    with RMSE_JOB_LOCK:
        job = dict(RMSE_JOB)
    return jsonify({**rmse_gauges.payload_for_ui(rmse_gauges.load_cache(RMSE_GAUGE_CACHE), method), "job": job})


@app.route("/speed-limits/rmse-gauges/recalculate", methods=["POST"])
def speed_limits_rmse_gauges_recalculate():
    data = request.get_json(silent=True) or {}
    method = data.get("method") or rmse_gauges.DEFAULT_METHOD
    if method not in rmse_gauges.METHODS:
        return jsonify({"error": f"method must be one of {', '.join(rmse_gauges.METHODS)}."}), 400
    with RMSE_JOB_LOCK:
        if RMSE_JOB["status"] == "running":
            return jsonify({"already_running": True, "job": dict(RMSE_JOB)}), 202
        RMSE_JOB.update(status="running", method=method, message="Starting...", error=None, estimate=None)
    threading.Thread(target=_run_rmse_job, args=(method,), daemon=True).start()
    return jsonify({"started": True}), 202


US_STATES_GEOJSON = OUT_DIR / "_rmse_gauges" / "us_states.geojson"
STATE_POP_CACHE = OUT_DIR / "_rmse_gauges" / "state_populations.json"


def _precision_runs_with_payloads(run: str):
    """(run id, label, payload with image urls) for one finished precision run, or for every finished run when run == "all"."""
    if run != "all":
        if not re.fullmatch(r"[0-9a-f]{32}", run):
            raise ValueError("run must be a run id or 'all'.")
        ids = [(run, None)]
    else:
        ids = [(r["job_id"], r) for r in _list_precision_runs(limit=1000) if r.get("status") == "done"]
    for job_id, summary in ids:
        job = _get_precision_job(job_id)
        if not job or job.get("status") != "done" or not job.get("payload"):
            continue
        job = _with_sign_image_urls(job)
        s = summary or job
        when = (s.get("created_at") or "")[:10]
        yield job_id, f"{s.get('state')} FC<{s.get('functional_class_lt')} n={s.get('sample_size')} {when}", job["payload"]


@app.route("/speed-limits/run-map-data")
def speed_limits_run_map_data():
    """Points for the Quality page's samples map: every sign observation of one precision run (or all runs) with which source was closest."""
    try:
        return jsonify(run_maps.sample_points(_precision_runs_with_payloads(request.args.get("run") or "all")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/speed-limits/rmse-state-map")
def speed_limits_rmse_state_map():
    """Inferred overall RMSE of one source per state (run_maps.rmse_by_state). Nationwide runs need per-state agree/disagree counts: looked
    up once (read-only GROUP BY, dry-run priced, refused above the $10 confirmation threshold) and cached."""
    source = request.args.get("source") or "model"
    if source not in ("osm", "here", "model"):
        return jsonify({"error": "source must be osm, here or model."}), 400
    try:
        payloads = list(_iter_precision_payloads())
        pops = run_maps.load_json(STATE_POP_CACHE, {})
        needed = run_maps.needed_state_populations(payloads)
        missing = {k: v for k, v in needed.items() if k not in pops}
        if missing:
            from bq_sql_console import BQ_ON_DEMAND_PRICE_PER_TIB_USD, COST_CONFIRMATION_THRESHOLD_USD
            fetched = run_maps.fetch_state_populations(
                missing, max_cost_usd=COST_CONFIRMATION_THRESHOLD_USD, price_per_tib=BQ_ON_DEMAND_PRICE_PER_TIB_USD)
            pops = {**pops, **fetched}
            run_maps.save_json(STATE_POP_CACHE, pops)
        result = run_maps.rmse_by_state(payloads, source, pops)
        return jsonify({**result, "source": source, "runs": len(payloads)})
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.route("/speed-limits/us-states.geojson")
def speed_limits_us_states_geojson():
    try:
        return jsonify(run_maps.us_states_geojson(US_STATES_GEOJSON, DEFAULT_PROJECT))
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.route("/speed-limits/precision-sample/runs")
def speed_limits_precision_sample_runs():
    return jsonify({"runs": _list_precision_runs()})


@app.route("/speed-limits/analyzed-signs-report", methods=["POST"])
def speed_limits_analyzed_signs_report():
    """A report from signs ALREADY recorded in calc_out.road_signs/signs - no Street View/Vision/Gemini spend (see
    road_signs_report.py). Read-only BigQuery with a dry-run cost shown first; above the confirmation threshold it
    returns needs_confirmation and waits for the same request with confirmed=true."""
    data = request.get_json(silent=True) or {}
    state = (data.get("state") or "").strip().upper()
    origin = (data.get("origin") or "both").strip().lower()
    try:
        functional_class_lt = int(data.get("functional_class_lt"))
    except (TypeError, ValueError):
        return jsonify({"error": "functional_class_lt must be an integer."}), 400
    if not STATE_RE.match(state):
        return jsonify({"error": "state must be a 2-letter code, e.g. CO."}), 400
    try:
        table = table_name(state, DEFAULT_QUALITY_YEAR, DEFAULT_QUALITY_MONTH)
        report = road_signs_report.run_report(
            DEFAULT_PROJECT, DEFAULT_DATASET, table, state=state, functional_class_lt=functional_class_lt,
            origin=origin, confirmed=bool(data.get("confirmed")),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ == "NotFound":
            return jsonify({"error": "No analyzed signs are recorded yet (calc_out.road_signs / calc_out.signs don't exist) - run a precision sample, the Evaluator or the Sign Checker first."}), 404
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify(report)


@app.route("/speed-limits/precision-sample/<job_id>/resume", methods=["POST"])
def speed_limits_precision_sample_resume(job_id):
    """Continues an interrupted/failed precision-sample run from its saved
    checkpoint (same job id) - every segment already finished is reused with
    no new Street View/Vision calls. Reads only the durable record, never the
    in-memory dict, since that is empty after exactly the restart this exists
    to recover from."""
    job = _get_precision_job(job_id)
    if not job:
        return jsonify({"error": "Unknown precision-sample job."}), 404
    if job.get("status") not in ("interrupted", "paused", "error"):
        return jsonify({"error": f"This run is {job.get('status')}, not resumable."}), 409
    if not job.get("resumable"):
        return jsonify({"error": "No checkpoint was saved for this run, so it cannot be resumed."}), 409
    load_keys_file(DEFAULT_KEYS_FILE)
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not api_key or api_key == "your-key-here":
        return jsonify({"error": "No usable GOOGLE_MAPS_API_KEY configured on this server."}), 500
    try:
        table = table_name(job["state"], DEFAULT_QUALITY_YEAR, DEFAULT_QUALITY_MONTH)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    with PRECISION_JOBS_LOCK:
        PRECISION_JOBS[job_id] = {**job, "status": "running", "error": None, "payload": None}
        PRECISION_JOBS[job_id].pop("resumable", None)
        _persist_precision_job(job_id, PRECISION_JOBS[job_id])
    threading.Thread(
        target=_run_precision_job,
        args=(job_id, table, job["state"], job["functional_class_lt"], job["sample_size"], api_key, True), daemon=True,
    ).start()
    return jsonify({"job_id": job_id}), 202


def _with_sign_image_urls(job: dict) -> dict:
    """Adds image_url / snippet_url (served by images()) to each observation of a finished job's payload, for the
    results table's Sign and Map columns. Works on a copy; the stored job is untouched."""
    payload = job.get("payload")
    if not payload or not payload.get("observations"):
        return job
    obs = []
    for o in payload["observations"]:
        o = dict(o)
        if o.get("annotated_image"):
            try:
                annotated = Path(o["annotated_image"])
                o["image_url"] = _image_url(annotated)
                o["snippet_url"] = _image_url(annotated.parent / "sign_snippet.jpg")
            except ValueError:
                pass  # outside OUT_DIR - nothing servable
        obs.append(o)
    return {**job, "payload": {**payload, "observations": obs}}


@app.route("/speed-limits/precision-sample/status/<job_id>")
def speed_limits_precision_sample_status(job_id):
    job = _get_precision_job(job_id)
    if not job:
        return jsonify({"status": "error", "error": "Unknown or expired precision-sample job."}), 404
    return jsonify(_with_sign_image_urls(job))


@app.route("/speed-limits/precision-sample/<job_id>/segment-context")
def speed_limits_precision_sample_segment_context(job_id):
    """On-demand, per-row detail for the Quality Checker's live table -
    "enable the comparison with forward-and-backward subsequent/previous
    segments... add information: city, state, speed-limits on previous
    and subsequent road segments (+-N)" (explicit). Deliberately a
    separate, user-triggered GET per segment (never computed eagerly for
    the whole batch) - the underlying topology walk is a handful of real
    BigQuery calls per segment (see precision_sample.fetch_segment_neighbor_context's
    own docstring), real but small money that most rows a user is just
    skimming will never need."""
    job = _get_precision_job(job_id)
    if not job:
        return jsonify({"error": "Unknown or expired precision-sample job."}), 404
    segment_id = (request.args.get("segment_id") or "").strip()
    if not segment_id:
        return jsonify({"error": "Missing segment_id."}), 400
    row = (job.get("results_by_id") or {}).get(segment_id)
    if row is None:
        # The job finished (results_by_id is only populated live, during
        # the run) - fall back to the durable final results list.
        for r in (job.get("payload") or {}).get("results", []):
            if r.get("segment_id") == segment_id:
                row = r
                break
    if row is None:
        return jsonify({"error": "That segment isn't part of this run (or hasn't finished yet)."}), 404
    try:
        n = int(request.args.get("n", 3))
    except ValueError:
        n = 3
    table = job.get("table")
    if not table:
        return jsonify({"error": "This run has no table on record (started before this feature existed) - re-run it to get context."}), 400
    dataset = job.get("dataset") or DEFAULT_DATASET
    try:
        context = fetch_segment_neighbor_context(DEFAULT_PROJECT, dataset, table, job.get("state") or "", segment_id, row, n)
    except Exception as e:  # noqa: BLE001 - a bad/missing topology lookup shouldn't 500 the page
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify(context)


@app.route("/speed-limits/precision-sample/<job_id>/cancel", methods=["POST"])
def speed_limits_precision_sample_cancel(job_id):
    """"Always offer a stop button for any process expected to be longer
    than 1 minute" (explicit) - works for a precision-sample run launched
    either from the Quality page's own card or from a Model Registry
    Compare report (/models/compare/precision-check), since both share
    the same PRECISION_JOBS/PRECISION_CANCEL_EVENTS store. Segments
    already in flight when this fires still finish normally (same
    "don't interrupt work already in flight" posture the Evaluator's own
    cancel has) - only ones that hadn't started yet short-circuit. The
    run still ends up resumable via the existing checkpoint/resume
    mechanism, same as an interrupted run."""
    with PRECISION_CANCEL_EVENTS_LOCK:
        event = PRECISION_CANCEL_EVENTS.get(job_id)
    if event is None:
        return jsonify({"error": "This run isn't active in this process (already finished, or the server restarted) - nothing to cancel."}), 404
    event.set()
    return jsonify({"status": "cancelling"})


@app.route("/speed-limits/precision-sample/<job_id>/<kind>")
def speed_limits_precision_sample_download(job_id, kind):
    """Download one of the 3 output files for a completed precision-sample
    job - same plain Response+Content-Disposition pattern as evaluator_csv()
    above, not send_from_directory (these aren't meant to be browsed by
    raw path, and the mimetype differs per file)."""
    job = _get_precision_job(job_id)
    if not job or job["status"] != "done":
        return render_template("error.html", message="No output files available for this precision-sample run yet.", log=[])
    out_root = Path(job["out_root"])
    files = {
        "results.json": ("application/json", out_root / "results.json"),
        "results.csv": ("text/csv", out_root / "results.csv"),
        "observations.csv": ("text/csv", out_root / "observations.csv"),
    }
    if kind not in files:
        return render_template("error.html", message="Unknown output file.", log=[])
    mimetype, path = files[kind]
    if not path.exists():
        return render_template("error.html", message="Output file not found.", log=[])
    return Response(
        path.read_text(),
        mimetype=mimetype,
        headers={"Content-Disposition": f'attachment; filename="precision_sample_{job_id}_{kind}"'},
    )


@app.route("/speed-limits", methods=["GET"])
def speed_limits_quality():
    table_options, selected_option, error = _table_options_and_default(request.args.get("table", "").strip())
    selected_dataset, _, selected_table = selected_option.partition(".")

    # Which inferred-speed-limit column to evaluate - discovered live per
    # table (see list_infer_fields's docstring for why: it varies table to
    # table, e.g. speed_limit_infer_mph_corrected isn't on every one).
    # Prefers DEFAULT_INFER_FIELD when the selected table actually has it,
    # same "keep the familiar default when it's valid, else fall back to
    # whatever's actually there" pattern as the table selector above.
    infer_field_options: list[str] = []
    if not error:
        try:
            infer_field_options = list_infer_fields(DEFAULT_PROJECT, selected_dataset, selected_table)
        except Exception as e:
            error = f"Could not list inferred-speed-limit fields for {selected_option}: {type(e).__name__}: {e}"

    requested_infer_field = request.args.get("infer_field", "").strip()
    selected_infer_field = requested_infer_field or (
        DEFAULT_INFER_FIELD if DEFAULT_INFER_FIELD in infer_field_options
        else (infer_field_options[0] if infer_field_options else DEFAULT_INFER_FIELD)
    )

    # Whether the selected table actually has every column the six metrics
    # below need (they're one query, so even one missing column blocks all
    # of them) - checked up front so a table like archimedes_api's views,
    # which are missing speed_limit_here_mph/freeflow_mph, shows a plain-
    # English explanation instead of a raw BigQuery "Unrecognized name"
    # error. Same cheap cached metadata lookup as the two above - known
    # synchronously, so no background job is needed when this fires.
    warning = None
    if not error:
        try:
            available_columns = list_table_columns(DEFAULT_PROJECT, selected_dataset, selected_table)
            warning = missing_columns_report(available_columns, selected_infer_field)
        except Exception as e:
            error = f"Could not check {selected_option}'s columns: {type(e).__name__}: {e}"

    filters_echo = {
        "table": selected_option,
        "infer_field": selected_infer_field,
        "param1": request.args.get("param1", "10").strip() or "10",
        "param2": request.args.get("param2", "80").strip() or "80",
        "states": request.args.get("states", "").strip(),
        "functional_classes": request.args.get("fc", "").strip(),
        "zip_codes": request.args.get("zip_codes", "").strip(),
        "counties": request.args.get("counties", "").strip(),
        "group_by": request.args.get("group_by", "none").strip() or "none",
    }

    # The nationwide (or filtered-nationwide) summary is always kicked off
    # and shown, even on a fresh page load with no query params at all -
    # it's the headline number the page exists to answer at a glance. It
    # runs in a background job (see _run_quality_job) rather than blocking
    # this response, since it's a full-table aggregate scanning tens of
    # millions of rows - the page renders immediately with a spinner in
    # its place, and JS (in quality.html) polls/fetches the result once
    # the job (or its cache hit) completes. Only the breakdown table is
    # opt-in (group_by), computed by that same job.
    job_id = None
    if not error and not warning:
        try:
            param1 = float(filters_echo["param1"])
            param2 = float(filters_echo["param2"])
            states = tuple(s.strip().upper() for s in filters_echo["states"].split(",") if s.strip())
            fcs = tuple(int(v.strip()) for v in filters_echo["functional_classes"].split(",") if v.strip())
            zip_codes = _parse_csv_field(filters_echo["zip_codes"])
            counties = _parse_csv_field(filters_echo["counties"])
            group_by = filters_echo["group_by"] if filters_echo["group_by"] in GROUP_BY_CHOICES else "none"
            filters_echo["group_by"] = group_by

            base = QualityFilters(
                project=DEFAULT_PROJECT, dataset=selected_dataset, table=selected_table,
                infer_field=selected_infer_field, param1=param1, param2=param2,
                states=states, functional_classes=fcs, zip_codes=zip_codes, counties=counties,
            )
            job_id = _new_quality_job()
            thread = threading.Thread(target=_run_quality_job, args=(job_id, base, group_by, param1, param2), daemon=True)
            thread.start()
        except ValueError as e:
            error = str(e)

    return render_template(
        "quality.html",
        filters=filters_echo,
        job_id=job_id,
        table_options=table_options,
        infer_field_options=infer_field_options,
        group_by_choices=GROUP_BY_CHOICES,
        us_state_codes=US_STATE_CODES,
        error=error,
        warning=warning,
        quality_metric_choices=[{"key": m["key"], "name": m["name"], "description": m["description"]} for m in QUALITY_METRICS],
        preview_max_segments=PREVIEW_MAX_SEGMENTS,
        precision_max_sample_size=PRECISION_MAX_SAMPLE_SIZE,
        sampling_methods=SAMPLING_METHODS,
    )


@app.route("/speed-limits/status/<job_id>")
def quality_status(job_id):
    job = _get_quality_job(job_id)
    if not job:
        return jsonify({"status": "error", "message": "Unknown or expired job."})
    return jsonify({"status": job["status"], "message": job["message"]})


@app.route("/speed-limits/fragment/<job_id>")
def quality_fragment(job_id):
    job = _get_quality_job(job_id)
    if not job or job["status"] == "running":
        # Shouldn't normally be fetched before /status says done/error -
        # JS only calls this once polling sees a terminal state. Empty
        # body + 202 rather than an error page for the rare race.
        return "", 202
    return render_template(
        "quality_result_fragment.html",
        error=job["error"],
        table_name_display=job["table_name_display"],
        filtered=job["filtered"],
        metrics=job["metrics"],
        breakdown=job["breakdown"],
        quality_metric_defs=job["metric_defs"],
        group_by=job["group_by"],
    )


@app.route("/speed-limits/sample-mismatches")
def quality_sample_mismatches():
    """JSON for the Quality page's issue map: up to PREVIEW_MAX_SEGMENTS
    real segments failing the requested metric's own condition, worst
    offenders first (see quality_metrics.build_sample_mismatches_query).
    On-demand (a button click, not loaded with the rest of the page) -
    same filters as the main aggregate query, read straight from the
    query string rather than re-deriving them through the async-job
    machinery the main metrics use, since this is a single cheap LIMIT'd
    query, not a nationwide aggregate that needs a background job."""
    metric_key = request.args.get("metric", "").strip()
    if metric_key not in QUALITY_METRIC_KEYS:
        return jsonify({"error": f"Invalid metric {metric_key!r} - must be one of {QUALITY_METRIC_KEYS}"}), 400

    base, err = _quality_filters_from_args(request.args, require_infer_field=True)
    if err:
        return err
    try:
        rows = fetch_sample_mismatches(base, metric_key, PREVIEW_MAX_SEGMENTS)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500

    return jsonify({
        "points": [
            {
                "segment_id": r.get("here_segment_id"), "lat": r.get("lat"), "lon": r.get("lon"),
                "geom_geojson": r.get("geom_geojson"),
                "street_name": r.get("street_name"), "functional_class": r.get("functional_class"),
                "state": r.get("state"), "infer_value": r.get("infer_value"), "magnitude": r.get("magnitude"),
            }
            for r in rows
        ],
        "shown": len(rows),
        "cap": PREVIEW_MAX_SEGMENTS,
        "metric_name": next(m["name"] for m in QUALITY_METRICS if m["key"] == metric_key),
    })


@app.route("/speed-limits/network-sample")
def quality_network_sample():
    """JSON for Explore's "Network" view - "we just see the data...
    width assigned to different fcs, colors assigned to different speed
    limits" (explicit) - a capped sample of real segments styled by
    their own raw attributes (functional_class -> line width,
    `value_field` -> line color), not a mismatch/comparison view the way
    /speed-limits/sample-mismatches is. Same filter query params as that
    endpoint (table/infer_field/states/fc/zip/counties - no metric/
    param1/param2, since there's no condition to match here).
    `value_field` defaults to the table's own currently-configured
    inferred field (the same selector Explore's filters card already
    exposes) rather than adding a second "what to color by" control."""
    base, err = _quality_filters_from_args(request.args, require_infer_field=True)
    if err:
        return err
    value_field = (request.args.get("value_field") or base.infer_field).strip()
    try:
        rows = fetch_network_sample(base, value_field, NETWORK_SAMPLE_MAX_SEGMENTS)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500

    return jsonify({
        "segments": [
            {
                "segment_id": r.get("here_segment_id"), "street_name": r.get("street_name"),
                "functional_class": r.get("functional_class"), "state": r.get("state"),
                "value": r.get("value"), "geom_geojson": r.get("geom_geojson"),
            }
            for r in rows
        ],
        "shown": len(rows),
        "cap": NETWORK_SAMPLE_MAX_SEGMENTS,
        "value_field": value_field,
    })


def _sql_console_response(text: str):
    """If `text` looks like a real SQL statement (SELECT/WITH/CALL, not
    the narrow single-comparison grammar custom_metrics.py validates -
    see bq_sql_console.sql_statement_kind()), handles it on that
    module's own track (dry-run cost estimate, $10 reconfirmation gate,
    privileged-only CALL, Gemini fix advice on a malformed query) and
    returns the jsonify()'d response. Returns None if `text` doesn't look
    like SQL at all, so the caller falls through to the normal
    comparison/answer/example path - this check has to run BEFORE that
    path, not after, since a real "SELECT ... FROM ..." would otherwise
    just fail validate_custom_expression() with a confusing "Unknown
    column 'SELECT'" instead of ever reaching here."""
    kind = sql_statement_kind(text)
    if kind is None:
        return None
    confirmed = request.form.get("confirmed", "").strip().lower() in ("1", "true", "yes")
    result = run_sql_console(text, DEFAULT_PROJECT, _requester_email(), confirmed, log=print)
    if result.kind == "error":
        return jsonify({
            "kind": "sql_error", "error": result.bq_error,
            "fix_explanation": result.fix_explanation, "fix_suggested_sql": result.fix_suggested_sql,
        }), 400
    if result.kind == "cost_estimate":
        return jsonify({
            "kind": "sql_cost_estimate", "statement_kind": result.statement_kind,
            "gb": result.gb, "cost_usd": result.cost_usd,
        })
    return jsonify({
        "kind": "sql_results", "statement_kind": result.statement_kind,
        "gb": result.gb, "cost_usd": result.cost_usd,
        "columns": result.columns, "rows": result.rows, "truncated": result.truncated,
    })


def _sort_states_us_first(states: list) -> list:
    """"In the app, in any list of states, always put US first... then
    all states" (explicit) - nationwide is a legitimate archived "state"
    value in this registry (confirmed live:
    calc_archive.model_registry_results has a real state='US' row, and
    lanes' own per-state table discovery could pick one up the same way
    in the future), but sorting plain alphabetically buries it between
    TX and UT. Used wherever a full state list is rendered as a real
    single-state picker (not a free-text multi-state CSV filter like the
    Quality/Explore/Evaluator pages' own "states" field, which has no
    single "nationwide" concept to begin with)."""
    return sorted(states, key=lambda s: (s.state != "US", s.state))


@app.route("/models/states", methods=["GET"])
def models_states():
    """Step 1 of the model-library sidebar's cascading picker
    (templates/_model_library_sidebar.html) - every state with at least
    one archived run, via calc.model_registry_list_states() for
    model_type=speed_limits (default) or lane_library.list_lanes_states()
    (live INFORMATION_SCHEMA table-name discovery - lanes has no
    registry, see that module's own docstring) for model_type=lanes.
    Each step of this picker only ever fetches what the previous step
    narrowed to, never the full registry/table list."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    try:
        states = list_lanes_states(DEFAULT_PROJECT) if model_type == "lanes" else list_states(DEFAULT_PROJECT)
    except Exception as e:
        return jsonify({"error": f"Could not load states: {type(e).__name__}: {e}"}), 500
    return jsonify({"states": [s.to_json() for s in _sort_states_us_first(states)]})


@app.route("/models/periods", methods=["GET"])
def models_periods():
    """Step 2 - periods archived for one state (query param `state`),
    dispatched by `model_type` the same way models_states() is."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    state = (request.args.get("state") or "").strip()
    if not state:
        return jsonify({"error": "state is required"}), 400
    try:
        periods = list_lanes_periods(DEFAULT_PROJECT, state) if model_type == "lanes" else list_periods(DEFAULT_PROJECT, state)
    except Exception as e:
        return jsonify({"error": f"Could not load periods for {state}: {type(e).__name__}: {e}"}), 500
    return jsonify({"periods": [p.to_json() for p in periods]})


def _resolve_models_by_keys(keys, model_type="speed_limits"):
    """Resolves a list of ModelEntry.key strings ("tag|state|year_num|
    month_num") into real ModelEntry objects - the shared helper
    /models/columns and /models/compare both use now that step 2 (period)
    is multi-select, so a selection can span more than one archived
    period of the same state (e.g. AR 2026-09 vs. 2026-10).

    Previously both routes took a single caller-supplied state/year_num/
    month_num and re-resolved every requested tag/key against ONE
    list_tags() call - correct only when every selected model shared
    that one period, which a cross-period selection by definition
    doesn't. This instead parses each key's own state/year/month (never
    trusting them bare - a malformed key is rejected before any BigQuery
    call), groups keys by the distinct (state, year_num, month_num)
    triples they imply, and re-resolves each group with its own fresh
    list_tags() call - same "never trust a client-supplied identifier,
    always re-resolve server-side" rule as before, just no longer
    assuming there's only ever one period to re-resolve against.

    Returns (entries, None) in the SAME order as `keys` on success, or
    (None, (response, status)) on any malformed/stale/forged key - ready
    to `return err` directly from the caller. `model_type` picks which
    per-period lookup re-resolves each group (list_tags for speed limits,
    lane_library.list_lanes_tags for lanes) - every key in one call is
    assumed to share the same model_type, which every caller here already
    guarantees (a request is never a mix of the two)."""
    parsed = []
    for key in keys:
        parts = key.split("|")
        if len(parts) != 4:
            return None, (jsonify({"error": f"Malformed model key: {key}"}), 400)
        tag, state, year_s, month_s = parts
        try:
            year_num, month_num = int(year_s), int(month_s)
        except ValueError:
            return None, (jsonify({"error": f"Malformed model key: {key}"}), 400)
        parsed.append((key, state, year_num, month_num))

    entries_by_period: dict[tuple, list] = {}
    resolved: dict[str, object] = {}
    for key, state, year_num, month_num in parsed:
        period = (state, year_num, month_num)
        if period not in entries_by_period:
            try:
                entries_by_period[period] = (
                    list_lanes_tags(DEFAULT_PROJECT, state, year_num, month_num) if model_type == "lanes"
                    else list_tags(DEFAULT_PROJECT, state, year_num, month_num)
                )
            except Exception as e:
                return None, (jsonify({
                    "error": f"Could not load models for {state} {year_num}-{month_num:02d}: {type(e).__name__}: {e}",
                }), 500)
        match = find_model(entries_by_period[period], key)
        if match is None:
            return None, (jsonify({"error": "One of the selected models is no longer in the archive - refresh and try again."}), 400)
        resolved[key] = match
    return [resolved[key] for key, *_ in parsed], None


def _parse_year_month(args):
    """Shared by /models/tags - returns (year_num, month_num, None) on
    success or (None, None, (response, status)) on a bad/missing query
    param."""
    state = (args.get("state") or "").strip()
    try:
        year_num = int(args.get("year_num", ""))
        month_num = int(args.get("month_num", ""))
    except ValueError:
        return None, None, (jsonify({"error": "year_num and month_num must be integers"}), 400)
    if not state:
        return None, None, (jsonify({"error": "state is required"}), 400)
    return year_num, month_num, None


@app.route("/models/tags", methods=["GET"])
def models_tags():
    """Step 3 - archived models for one state+period (query params
    `state`, `year_num`, `month_num`, `model_type`). For lanes this
    always resolves to exactly one synthetic entry (see
    lane_library.list_lanes_tags's own docstring) - the frontend's step 3
    checkbox list ends up with one row per selected period either way."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    state = (request.args.get("state") or "").strip()
    year_num, month_num, err = _parse_year_month(request.args)
    if err:
        return err
    try:
        entries = (
            list_lanes_tags(DEFAULT_PROJECT, state, year_num, month_num) if model_type == "lanes"
            else list_tags(DEFAULT_PROJECT, state, year_num, month_num)
        )
    except Exception as e:
        return jsonify({"error": f"Could not load models for {state} {year_num}-{month_num:02d}: {type(e).__name__}: {e}"}), 500
    return jsonify({"models": [m.to_json() for m in entries]})


@app.route("/models/all", methods=["GET"])
def models_all():
    """Every archived model for one state, across EVERY period - not just
    whatever a narrower prior step already selected. The sidebar's own
    steps only ever fetch what step 2 (period) narrowed to (see
    model_library.py's module docstring on why - the registry can get
    big), but the full-page Compare map (/models/compare-map) has no
    earlier "pick a period" step of its own: its model-A/model-B pickers
    need the whole per-state menu up front. Composed from the same
    list_periods/list_tags (or lanes equivalents) calls the sidebar
    already uses, just over every period instead of a selected few -
    no new discovery logic, just a different shape of caller."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    state = (request.args.get("state") or "").strip()
    if not state:
        return jsonify({"error": "state is required"}), 400
    try:
        periods = list_lanes_periods(DEFAULT_PROJECT, state) if model_type == "lanes" else list_periods(DEFAULT_PROJECT, state)
        entries = []
        for p in periods:
            entries.extend(
                list_lanes_tags(DEFAULT_PROJECT, state, p.year_num, p.month_num) if model_type == "lanes"
                else list_tags(DEFAULT_PROJECT, state, p.year_num, p.month_num)
            )
    except Exception as e:
        return jsonify({"error": f"Could not load models for {state}: {type(e).__name__}: {e}"}), 500
    return jsonify({"models": [m.to_json() for m in entries]})


@app.route("/models/columns", methods=["GET"])
def models_columns():
    """Step 4 - numeric columns common to every one of 2-3 selected
    models (repeated query param `key`, each a ModelEntry.key - see
    _resolve_models_by_keys). `key` already carries its own state/year/
    month (see model_library.ModelEntry.key), so that's the only
    identifier this takes - plus `model_type`, since lanes' version of
    this (lane_library.list_lanes_common_columns) always just returns
    [LANES_METRIC_COLUMN] rather than discovering an intersection."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    keys = request.args.getlist("key")
    if len(keys) < 2:
        return jsonify({"error": "Pick at least 2 models."}), 400
    chosen, err = _resolve_models_by_keys(keys, model_type)
    if err:
        return err
    try:
        columns = list_lanes_common_columns(chosen) if model_type == "lanes" else list_common_columns(DEFAULT_PROJECT, chosen)
    except Exception as e:
        return jsonify({"error": f"Could not load common columns: {type(e).__name__}: {e}"}), 500
    return jsonify({"columns": columns})


@app.route("/models/compare", methods=["POST"])
def models_compare():
    """Starts comparing 2-3 models the user picked from the sidebar on
    one shared column, identified by their stable ModelEntry.key (never
    a raw table name from the client - see ModelEntry.key's docstring) -
    re-resolved via _resolve_models_by_keys before building any SQL, so a
    stale/forged key just fails the lookup rather than reaching
    BigQuery. No pre-flight cost estimate/confirmation here - a policy
    kept even after model_library.compare_models() stopped calling the
    opaque calc.model_registry_compare_models CALL (which genuinely
    couldn't be cost-estimated) in favor of two plain queries it builds
    itself (which could be, but aren't gated here - see that module's own
    docstring for the follow-up that made this change and why the policy
    itself wasn't revisited).

    Used to also require a single top-level `state`/`year_num`/
    `month_num` alongside `keys`, re-resolving every key against ONE
    list_tags() call for that period - correct only when every selected
    model shared it, which breaks the moment step 2 (period) is
    multi-select (comparing two different months of the same state).
    `keys` alone is enough now - each key already carries its own
    state/year/month, and _resolve_models_by_keys re-resolves each one
    against whichever period it actually names.

    Runs in a background thread (see _run_compare_job) rather than
    blocking this request for however long up to 3 sequential CALLs
    take - returns a job_id immediately; the sidebar polls
    /models/compare/status/<job_id> for live progress and the final
    result, same pattern this app already uses for the sign checker
    (JOBS) and the Quality page's own aggregate query (QUALITY_JOBS).

    `model_type` ("speed_limits", the default, or "lanes") picks which
    compare function _run_compare_job actually calls
    (model_library.compare_models vs. lane_library.compare_lanes_pairs) -
    both share the same on_event protocol/output shape, so nothing else
    here needs to branch on it."""
    data = request.get_json(silent=True) or {}
    model_type = (data.get("model_type") or "speed_limits").strip()
    keys = data.get("keys") or []
    column = (data.get("column") or "").strip()

    if not (2 <= len(keys) <= MAX_COMPARE_MODELS):
        return jsonify({"error": f"Pick 2-{MAX_COMPARE_MODELS} models to compare."}), 400
    if len(set(keys)) != len(keys):
        return jsonify({"error": "Pick distinct models to compare."}), 400
    if not column:
        return jsonify({"error": "Pick a column to compare."}), 400

    chosen, err = _resolve_models_by_keys(keys, model_type)
    if err:
        return err

    try:
        common_columns = list_lanes_common_columns(chosen) if model_type == "lanes" else list_common_columns(DEFAULT_PROJECT, chosen)
    except Exception as e:
        return jsonify({"error": f"Could not verify {column}: {type(e).__name__}: {e}"}), 500
    if column not in common_columns:
        return jsonify({"error": f"{column} isn't a common numeric column across the selected models - refresh and pick again."}), 400

    job_id = _new_compare_job()
    compare_fn = compare_lanes_pairs if model_type == "lanes" else compare_models
    thread = threading.Thread(target=_run_compare_job, args=(job_id, column, chosen, compare_fn, model_type), daemon=True)
    thread.start()
    return jsonify({"job_id": job_id}), 202


@app.route("/models/compare/status/<job_id>")
def models_compare_status(job_id):
    """Polled by the sidebar every ~1s while a comparison runs - live
    pairs_done/pairs_total + current_pair_label, a running (gb, cost_usd)
    estimate (completed pairs' real billed bytes plus the in-progress
    pair's own polled total_bytes_processed - see
    model_library.compare_models's docstring for why that in-progress
    number is available even though a pre-flight dry-run estimate isn't),
    and every completed pair's full result (summary + histogram + capped
    disagreement sample) as soon as it finishes, not just at the end.

    `current_pair_progress` (0-1, or None) and `current_pair_cached` are a
    direct answer to a real complaint - a nationwide comparison can run
    over a minute with the byte/cost estimate above sitting completely
    still the whole time (it's known almost immediately, then never
    changes again), which reads as "frozen" even though it isn't. The
    fraction comes from the running job's own query plan stage completion
    (see model_library.job_progress_fraction) - genuinely advances over
    time when BigQuery exposes it, None when it doesn't (never a fake
    number). `current_pair_cached` means this exact pair+column was
    already computed before (see compare_models's own caching) and came
    back instantly with no new BigQuery job at all."""
    job = _get_compare_job(job_id)
    if not job:
        return jsonify({"status": "error", "error": "Unknown or expired comparison job - try again."}), 404
    bytes_so_far = job.get("bytes_so_far", 0) + job.get("current_pair_bytes_processed", 0)
    gb, cost_usd = bytes_to_gb_cost(bytes_so_far)
    return jsonify({
        "status": job["status"], "error": job.get("error"),
        "column": job.get("column"),
        "pairs_total": job.get("pairs_total", 0), "pairs_done": job.get("pairs_done", 0),
        "current_pair_label": job.get("current_pair_label"),
        "current_pair_progress": job.get("current_pair_progress"),
        "current_pair_cached": job.get("current_pair_cached", False),
        "current_pair_stage": job.get("current_pair_stage"),
        "gb": gb, "cost_usd": cost_usd,
        "pairs": job.get("pairs", []),
    })


@app.route("/models/compare/map", methods=["POST"])
def models_compare_map():
    """Plot one compared pair's disagreeing segments on a map, filtered by
    functional_class/minimum difference size and capped at a chosen (or
    uncapped, up to MAP_POINTS_HARD_CAP) row limit - a separate feature
    from the compare report's own histogram/capped sample, for "show me
    every bad one that matches these filters, worst first" rather than
    "a representative taste" (see model_library.fetch_pair_disagreement_map's
    own docstring for why this needed its own plain, dry-run-able query
    instead of reusing the compare procedure's output).

    `key_a`/`key_b` are the pair's own ModelEntry.key strings (from the
    compare report's PairResult.key_a/key_b - never a raw table name),
    re-resolved via _resolve_models_by_keys the same as every other model-
    identifying route here, so a stale/forged key just fails the lookup
    rather than reaching BigQuery. Synchronous (unlike /models/compare) -
    the result set is always LIMIT-bounded, so this doesn't need the
    background-job/polling machinery a multi-CALL comparison does."""
    data = request.get_json(silent=True) or {}
    model_type = (data.get("model_type") or "speed_limits").strip()
    key_a, key_b = (data.get("key_a") or "").strip(), (data.get("key_b") or "").strip()
    column = (data.get("column") or "").strip()
    confirmed = bool(data.get("confirmed"))
    max_functional_class = data.get("max_functional_class")
    min_abs_diff = data.get("min_abs_diff")
    limit = data.get("limit")
    direction = data.get("direction")  # lanes-only - no speed-limits equivalent

    if not key_a or not key_b or not column:
        return jsonify({"error": "key_a, key_b, and column are required."}), 400
    if max_functional_class is not None and not isinstance(max_functional_class, (int, float)):
        return jsonify({"error": "max_functional_class must be a number."}), 400
    if min_abs_diff is not None and not isinstance(min_abs_diff, (int, float)):
        return jsonify({"error": "min_abs_diff must be a number."}), 400
    if limit is not None and not isinstance(limit, int):
        return jsonify({"error": "limit must be an integer, or omitted for uncapped."}), 400
    if direction is not None and not isinstance(direction, int):
        return jsonify({"error": "direction must be an integer."}), 400

    chosen, err = _resolve_models_by_keys([key_a, key_b], model_type)
    if err:
        return err
    entry_a, entry_b = chosen

    if model_type == "lanes":
        result = fetch_lanes_pair_disagreement_map(
            DEFAULT_PROJECT, entry_a, entry_b,
            max_functional_class=max_functional_class, min_abs_diff=min_abs_diff,
            direction=direction, limit=limit, confirmed=confirmed,
        )
    else:
        try:
            common_columns = list_common_columns(DEFAULT_PROJECT, chosen)
        except Exception as e:
            return jsonify({"error": f"Could not verify {column}: {type(e).__name__}: {e}"}), 500
        if column not in common_columns:
            return jsonify({"error": f"{column} isn't a common numeric column across these models - refresh and pick again."}), 400
        result = fetch_pair_disagreement_map(
            DEFAULT_PROJECT, entry_a, entry_b, column,
            max_functional_class=max_functional_class, min_abs_diff=min_abs_diff,
            limit=limit, confirmed=confirmed,
        )
    if result["kind"] == "error":
        return jsonify({"error": result["bq_error"]}), 400
    return jsonify(result)


@app.route("/models/compare/history", methods=["GET"])
def models_compare_history():
    """"Include list of past comparisons (union thereof, for all those
    comparing the same pair of tables) already in the Comparison top
    window, as I don't need to ask for a new comparison to get that
    list" (explicit) - the UNION across every column ever compared for
    this exact pair (key_a, key_b), newest first, read by the top "Pick
    two models" card the moment both are selected - no Compare click
    needed first. key_a/key_b are re-resolved the same as every other
    /models/* route (never trusted as-is), purely to reject a stale/
    forged pair before reading the index."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    key_a = (request.args.get("key_a") or "").strip()
    key_b = (request.args.get("key_b") or "").strip()
    if not key_a or not key_b:
        return jsonify({"error": "Missing key_a/key_b."}), 400
    chosen, err = _resolve_models_by_keys([key_a, key_b], model_type)
    if err:
        return err
    return jsonify({"history": _compare_history_for_pair(model_type, key_a, key_b)})


@app.route("/models/compare/fc-population", methods=["GET"])
def models_compare_fc_population():
    """Total segment population per functional_class for entry_a's own
    road network - "when showing numbers, include also percentage from
    the right class of items... is 870 higher or lower than it should be
    if the distribution was uniform" (explicit). The differences map's
    own breakdown only ever shows raw disagreement counts per FC - this
    is the denominator needed to turn that into a rate (disagreements /
    that class's own total segment count), the only way to tell whether
    a class is actually over- or under-represented rather than just
    being a bigger class to begin with. Both sides of a pair share the
    same road network, so only key_a is needed. Cheap (see
    fetch_functional_class_population's own docstring) - no cost-confirm
    gate, same posture as this app's other population-count queries."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    key_a = (request.args.get("key_a") or "").strip()
    if not key_a:
        return jsonify({"error": "Missing key_a."}), 400
    chosen, err = _resolve_models_by_keys([key_a], model_type)
    if err:
        return err
    entry_a = chosen[0]
    try:
        if model_type == "lanes":
            population = fetch_lanes_functional_class_population(DEFAULT_PROJECT, entry_a)
        else:
            population = fetch_functional_class_population(DEFAULT_PROJECT, entry_a)
    except Exception as e:
        return jsonify({"error": f"Could not load functional-class population: {type(e).__name__}: {e}"}), 500
    return jsonify({"population": population})


@app.route("/models/compare/precision-check", methods=["POST"])
def models_compare_precision_check():
    """Launches a precision-sample ("quality checker") run against an
    EXPLICIT list of segment ids - a Model Registry Compare report's own
    filtered disagreements - instead of a random weighted draw (see
    _run_precision_job_for_segments/run_precision_sample's own
    `segment_ids` param). Real money (Street View + Vision calls per
    segment), same as every other precision-sample run; no separate
    confirmation step here beyond the frontend's own explicit button
    click, matching this feature's existing posture - see
    speed_limits_precision_sample_start: no daily $ cap on this feature,
    just the fixed PRECISION_MAX_SAMPLE_SIZE segment-count ceiling.
    Checks against entry_a's own archived_details_table (the same table
    the compare report's sample rows already came from) - only offered
    for speed_limits, since lanes has no speed-limit sign to read."""
    data = request.get_json(silent=True) or {}
    model_type = (data.get("model_type") or "speed_limits").strip()
    if model_type == "lanes":
        return jsonify({"error": "The quality checker reads posted speed-limit signs - it doesn't apply to lanes."}), 400

    key_a = (data.get("key_a") or "").strip()
    key_b = (data.get("key_b") or "").strip()
    column = (data.get("column") or "").strip()
    segment_ids = data.get("segment_ids") or []
    if not isinstance(segment_ids, list) or not segment_ids:
        return jsonify({"error": "segment_ids must be a non-empty list."}), 400
    if len(segment_ids) > PRECISION_MAX_SAMPLE_SIZE:
        return jsonify({"error": f"Pick at most {PRECISION_MAX_SAMPLE_SIZE} segments."}), 400
    segment_ids = [str(s) for s in segment_ids]
    if not key_a:
        return jsonify({"error": "Missing key_a."}), 400

    chosen, err = _resolve_models_by_keys([key_a], model_type)
    if err:
        return err
    entry_a = chosen[0]
    if not entry_a.archived_details_table:
        return jsonify({"error": "That model has no archived details table to check against."}), 400
    dataset_id, table_id = entry_a.archived_details_table.split(".", 1)

    load_keys_file(DEFAULT_KEYS_FILE)
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not api_key or api_key == "your-key-here":
        return jsonify({"error": "No usable GOOGLE_MAPS_API_KEY configured on this server."}), 500

    source_context = {"origin": "compare", "model_type": model_type, "key_a": key_a, "key_b": key_b, "column": column}
    job_id = _new_precision_job(entry_a.state, None, len(segment_ids), "explicit_ids", table=table_id, dataset=dataset_id)
    if key_b:
        _record_precision_job_for_pair(model_type, key_a, key_b, column, job_id)
    thread = threading.Thread(
        target=_run_precision_job_for_segments,
        args=(job_id, dataset_id, table_id, entry_a.state, segment_ids, api_key, source_context),
        daemon=True,
    )
    thread.start()
    return jsonify({"job_id": job_id}), 202


@app.route("/models/compare/precision-checks")
def models_compare_precision_checks():
    """Previous quality-checker runs launched from this exact compare
    pair+column, durable across reloads/sessions - see
    _record_precision_job_for_pair's own comment on why ("reports that
    take substantial time should always be ... easy to retrieve right
    next to where they are generated", explicit)."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    key_a = (request.args.get("key_a") or "").strip()
    key_b = (request.args.get("key_b") or "").strip()
    column = (request.args.get("column") or "").strip()
    if not key_a or not key_b or not column:
        return jsonify({"jobs": []})
    return jsonify({"jobs": _precision_jobs_for_pair(model_type, key_a, key_b, column)})


@app.route("/models/compare-map", methods=["GET"])
def models_compare_map_page():
    """The full-page model-differences map - "I need this on a full tab...
    coloring, on-map restriction tools, legend" (explicit, after the
    compare modal's own cramped inline map). `model_type` ("speed_limits"
    or "lanes") picks both this page's own nav tab set (see
    _current_nav_model_type()) and which /models/* backend its JS calls
    into - same dispatch every other /models/* route already uses.

    `state`/`key_a`/`key_b`/`column` are all optional: when a compare
    already ran in the Models sidebar, its modal's "Open full map" link
    sends them along so this page can skip straight to the map; visited
    directly from the nav (or with any of them missing/stale), this
    page's own state -> model A -> model B -> column picker (backed by
    /models/all, /models/columns) starts from scratch instead - nothing
    here is re-resolved/trusted server-side the way an actual BigQuery
    call's inputs are, since this route does no BigQuery itself; the
    picker's own re-fetches and /models/compare/map's existing key
    re-resolution are what keep that honest."""
    model_type = (request.args.get("model_type") or "speed_limits").strip()
    if model_type not in NAV_TABS:
        model_type = "speed_limits"
    return render_template(
        "compare_map.html",
        model_type=model_type,
        initial_state=(request.args.get("state") or "").strip(),
        initial_key_a=(request.args.get("key_a") or "").strip(),
        initial_key_b=(request.args.get("key_b") or "").strip(),
        initial_column=(request.args.get("column") or "").strip(),
    )


@app.route("/lanes", methods=["GET"])
def lanes_page():
    """The Lanes page - "visualize a selected model (with restrictions on
    fc, state)" (explicit ask) - mirrors explore.html's own map+filters
    pattern (a GET form, same full-page-reload convention as Explore/
    Quality's main filters). State/period/functional-class/direction all
    come from query params, defaulting to the first available state and
    its most recently archived period. `#state`/`#year`/`#month` carry
    those exact element ids so the Model Registry Compare sidebar's
    existing generic applyActiveModelToPage() (by-ID lookup, no per-page
    code) can feed a lanes "Use this model" pick into this page for
    free - same convention the Evaluator/Sign-checker pages already rely
    on for their own #state/#year/#month fields."""
    lanes_error = None
    lanes_states = []
    lanes_periods = []
    try:
        lanes_states = _sort_states_us_first(list_lanes_states(DEFAULT_PROJECT))
    except Exception as e:
        lanes_error = f"Could not load lanes states: {type(e).__name__}: {e}"

    selected_state = (request.args.get("state") or "").strip().upper()
    if not selected_state and lanes_states:
        # Default to the first REAL state, not nationwide, even though
        # _sort_states_us_first() puts "US" first in the picker's own
        # display order - defaulting a fresh page load to a specific
        # state is more useful here than defaulting to nationwide.
        non_us = [s for s in lanes_states if s.state != "US"]
        selected_state = (non_us[0] if non_us else lanes_states[0]).state

    if selected_state and not lanes_error:
        try:
            lanes_periods = list_lanes_periods(DEFAULT_PROJECT, selected_state)
        except Exception as e:
            lanes_error = f"Could not load periods for {selected_state}: {type(e).__name__}: {e}"

    selected_year = (request.args.get("year") or "").strip()
    selected_month = (request.args.get("month") or "").strip()
    if not (selected_year and selected_month) and lanes_periods:
        latest = lanes_periods[-1]  # list_lanes_periods returns them sorted ascending
        selected_year, selected_month = str(latest.year_num), f"{latest.month_num:02d}"

    return render_template(
        "lanes.html",
        lanes_states=[s.to_json() for s in lanes_states],
        lanes_periods=[p.to_json() for p in lanes_periods],
        selected_state=selected_state, selected_year=selected_year, selected_month=selected_month,
        selected_direction=(request.args.get("direction") or "").strip(),
        selected_max_fc=(request.args.get("max_fc") or "").strip(),
        lanes_error=lanes_error,
    )


@app.route("/lanes/visualize-data", methods=["GET"])
def lanes_visualize_data():
    """Backs the /lanes page's own map - lane_library.fetch_lanes_visualize_points()'s
    estimate-then-maybe-run shape, same $10 cost-confirm gate as every
    other real ad-hoc query in this app (see lane_library.py's module
    docstring). Re-resolves the state+period into a real ModelEntry via
    list_lanes_tags() rather than trusting a client-supplied table name -
    same discipline every other model-identifying route here follows."""
    state = (request.args.get("state") or "").strip().upper()
    year_s = (request.args.get("year") or "").strip()
    month_s = (request.args.get("month") or "").strip()
    if not state or not year_s or not month_s:
        return jsonify({"error": "state, year, and month are required."}), 400
    try:
        year_num, month_num = int(year_s), int(month_s)
    except ValueError:
        return jsonify({"error": "year and month must be integers."}), 400

    max_fc_s = (request.args.get("max_fc") or "").strip()
    direction_s = (request.args.get("direction") or "").strip()
    confirmed = request.args.get("confirmed") == "1"
    try:
        max_fc = float(max_fc_s) if max_fc_s else None
        direction = int(direction_s) if direction_s else None
    except ValueError:
        return jsonify({"error": "max_fc/direction must be numbers."}), 400

    try:
        entries = list_lanes_tags(DEFAULT_PROJECT, state, year_num, month_num)
    except Exception as e:
        return jsonify({"error": f"Could not load the lanes model for {state} {year_num}-{month_num:02d}: {type(e).__name__}: {e}"}), 500
    if not entries:
        return jsonify({"error": f"No archived lanes model for {state} {year_num}-{month_num:02d}."}), 404

    result = fetch_lanes_visualize_points(
        DEFAULT_PROJECT, entries[0], max_functional_class=max_fc, direction=direction, confirmed=confirmed,
    )
    if result["kind"] == "error":
        return jsonify({"error": result["bq_error"]}), 400
    return jsonify(result)


def _validate_quality_custom_text(text: str, base: QualityFilters):
    """Returns (CustomTestResult, None) on success or (None, (response,
    status)) on failure - shared by both "Custom test" endpoints below,
    which must each independently re-validate the raw text against the
    live current table's columns. Never accept an already-validated SQL
    string (or a cached answer) from the client for reuse here - see
    custom_metrics.py's module docstring for why that would defeat the
    whole point of validating in the first place. The result's `kind` is
    "expression" (a validated comparison, safe to run against BigQuery),
    "answer" (a plain-text response to a general question about
    Moove/Archimedes - never touches SQL; the caller should just display
    it), or "example" (a sample comparison for the caller to show as an
    editable starting point - also never touches SQL/BigQuery; it's shown,
    not run)."""
    if not text:
        return None, (jsonify({"error": "Enter a comparison, describe one in plain English, or ask a question about Moove or Archimedes."}), 400)
    try:
        available_columns = list_table_columns(DEFAULT_PROJECT, base.dataset, base.table)
    except Exception as e:
        return None, (
            jsonify({"error": f"Could not check {base.dataset}.{base.table}'s columns: {type(e).__name__}: {e}"}), 500,
        )
    try:
        result = resolve_custom_criterion(text, available_columns, DEFAULT_PROJECT)
    except ExpressionError as e:
        return None, (jsonify({"error": str(e)}), 400)
    return result, None


@app.route("/speed-limits/custom-test", methods=["POST"])
def quality_custom_test():
    """The "Custom test" box's result: either how many segments (of the
    current state/functional_class/zip/county filters) match a
    user-defined comparison - typed directly, or translated from plain
    English by Gemini - or, if the text was a general question about
    Moove/Archimedes instead, Gemini's plain-text answer to it (no
    BigQuery query is run in that case). See custom_metrics.py. The
    comparison path is synchronous, not a background job - it's one cheap
    COUNT/SUM aggregate, not the nationwide six-metric query the rest of
    this page runs."""
    text = request.form.get("text", "").strip()
    sql_response = _sql_console_response(text)
    if sql_response is not None:
        return sql_response
    base, err = _quality_filters_from_args(request.form, require_infer_field=False)
    if err:
        return err
    result, err = _validate_quality_custom_text(text, base)
    if err:
        return err
    if result.kind == "answer":
        return jsonify({"kind": "answer", "answer": result.answer, "source": result.source, "sources": result.sources})
    if result.kind == "example":
        return jsonify({"kind": "example", "example": result.example, "explanation": result.explanation, "source": result.source})
    validated = result.expression
    try:
        metric = fetch_custom_metric(base, validated.sql)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    total = metric.get("total_segments") or 0
    matching = metric.get("matching_count") or 0
    return jsonify({
        "kind": "expression",
        "sql": validated.sql,
        "has_magnitude": validated.magnitude_sql is not None,
        "source": result.source,
        "explanation": result.explanation,
        "total_segments": total,
        "matching_count": matching,
        "pct_matching": (100.0 * matching / total) if total else 0.0,
    })


@app.route("/speed-limits/custom-test/sample", methods=["POST"])
def quality_custom_test_sample():
    """The Custom test box's "show these on a map" - up to
    PREVIEW_MAX_SEGMENTS real matching segments, worst-first when the
    expression has a natural magnitude (see
    custom_metrics.ValidatedExpression.magnitude_sql). If the text turned
    out to be a general question (kind == "answer"), there's no map to
    show - just returns the same answer as the aggregate endpoint."""
    text = request.form.get("text", "").strip()
    base, err = _quality_filters_from_args(request.form, require_infer_field=False)
    if err:
        return err
    result, err = _validate_quality_custom_text(text, base)
    if err:
        return err
    if result.kind == "answer":
        return jsonify({"kind": "answer", "answer": result.answer, "source": result.source, "sources": result.sources})
    if result.kind == "example":
        return jsonify({"kind": "example", "example": result.example, "explanation": result.explanation, "source": result.source})
    validated = result.expression
    try:
        rows = fetch_custom_sample(base, validated.sql, validated.magnitude_sql, PREVIEW_MAX_SEGMENTS)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({
        "kind": "expression",
        "points": [
            {
                "segment_id": r.get("here_segment_id"), "lat": r.get("lat"), "lon": r.get("lon"),
                "street_name": r.get("street_name"), "functional_class": r.get("functional_class"),
                "state": r.get("state"), "magnitude": r.get("magnitude"),
            }
            for r in rows
        ],
        "shown": len(rows),
        "cap": PREVIEW_MAX_SEGMENTS,
        "sql": validated.sql,
        "source": result.source,
    })


@app.route("/sign-checker", methods=["GET"])
def sign_checker():
    return render_template(
        "index.html",
        default_project=DEFAULT_PROJECT,
        default_dataset=DEFAULT_DATASET,
        default_state=request.args.get("state", "").strip().upper(),
        default_custom_test=request.args.get("custom_test", ""),
        criteria_defs=CRITERIA_DEFS,
        default_headings=WEB_DEFAULT_HEADINGS,
        default_headings_relative=WEB_DEFAULT_HEADINGS_RELATIVE,
        default_fov=WEB_DEFAULT_FOV,
        min_fov=MIN_FOV,
        max_fov=MAX_FOV,
        default_walk_all=WEB_DEFAULT_WALK_ALL,
        default_walk_segment=WEB_DEFAULT_WALK_SEGMENT,
        default_walk_segment_spacing_m=WEB_DEFAULT_WALK_SEGMENT_SPACING_M,
        default_side_mode=WEB_DEFAULT_SIDE_MODE,
        default_auto_side_offset=WEB_DEFAULT_AUTO_SIDE_OFFSET,
        default_candidates=WEB_DEFAULT_CANDIDATES,
    )


@app.route("/sign-checker/preview-candidates", methods=["POST"])
def sign_checker_preview_candidates():
    project = request.form.get("project", "").strip() or DEFAULT_PROJECT
    dataset = request.form.get("dataset", "").strip() or DEFAULT_DATASET
    try:
        requested_count = max(1, int(request.form.get("candidates") or WEB_DEFAULT_CANDIDATES))
    except ValueError:
        requested_count = WEB_DEFAULT_CANDIDATES
    return _preview_candidates_response(
        project, dataset,
        request.form.get("state", "").strip().upper(), request.form.get("year", "").strip(), request.form.get("month", "").strip(),
        _read_criteria_from_form(request.form),
        _parse_csv_field(request.form.get("zip_codes", "")), _parse_csv_field(request.form.get("counties", "")),
        requested_count,
        custom_criterion_text=request.form.get("custom_test", ""),
    )


@app.route("/run", methods=["POST"])
def run():
    state = request.form.get("state", "").strip().upper()
    year = request.form.get("year", "").strip()
    month = request.form.get("month", "").strip()
    project = request.form.get("project", "").strip() or DEFAULT_PROJECT
    dataset = request.form.get("dataset", "").strip() or DEFAULT_DATASET
    max_candidates = int(request.form.get("candidates") or WEB_DEFAULT_CANDIDATES)
    segment_id = request.form.get("segment_id", "").strip() or None
    walk_all = request.form.get("walk_all") is not None
    walk_segment = request.form.get("walk_segment") is not None
    try:
        walk_segment_spacing_m = float(request.form.get("walk_segment_spacing_m") or 15.0)
    except ValueError:
        walk_segment_spacing_m = 15.0
    side_mode = request.form.get("side_mode", "").strip()
    if side_mode not in SIDE_MODES:
        side_mode = "center"
    try:
        side_offset_m = float(request.form.get("side_offset_m") or 20.0)
    except ValueError:
        side_offset_m = 20.0
    auto_side_offset = request.form.get("auto_side_offset") is not None
    headings_raw = request.form.get("headings", "").strip()
    try:
        headings = parse_headings(headings_raw) if headings_raw else DEFAULT_HEADINGS
    except ValueError:
        headings = DEFAULT_HEADINGS
    headings_relative = request.form.get("headings_relative") is not None
    try:
        fov = int(float(request.form.get("fov") or DEFAULT_FOV))
    except ValueError:
        fov = DEFAULT_FOV
    if not (MIN_FOV <= fov <= MAX_FOV):
        fov = DEFAULT_FOV
    criteria = _read_criteria_from_form(request.form)
    zip_codes = _parse_csv_field(request.form.get("zip_codes", ""))
    counties = _parse_csv_field(request.form.get("counties", ""))
    custom_criterion_text = request.form.get("custom_test", "").strip()

    if not (state and year and month):
        return render_template("error.html", message="State, year, and month are all required.", log=[])

    # Same re-validation as evaluator_start() - ignored (like zip/county
    # and the checkbox criteria already are) when checking one specific
    # segment_id, since that path bypasses candidate selection entirely.
    custom_criterion_sql = None
    if custom_criterion_text and not segment_id:
        try:
            _validate_identifier(state, STATE_RE, "state (expected 2 letters, e.g. NC)")
            table = table_name(state, year, month)
            available_columns = list_table_columns(project, dataset, table)
            validated, _source, _explanation = resolve_custom_criterion_as_expression(
                custom_criterion_text, available_columns, DEFAULT_PROJECT,
            )
            custom_criterion_sql = validated.sql
        except (ValueError, ExpressionError) as e:
            return render_template("error.html", message=f"Custom test: {e}", log=[])

    job_id = _new_job(state, year, month, segment_id, walk_all, walk_segment)
    thread = threading.Thread(
        target=_run_job,
        args=(
            job_id, state, year, month, project, dataset, max_candidates,
            criteria, zip_codes, counties, custom_criterion_sql, segment_id, walk_all, walk_segment, walk_segment_spacing_m,
            side_mode, side_offset_m, auto_side_offset, headings, headings_relative, fov,
        ),
        daemon=True,
    )
    thread.start()
    return redirect(url_for("progress_page", job_id=job_id))


@app.route("/progress/<job_id>")
def progress_page(job_id):
    job = _get_job(job_id)
    if not job:
        return render_template("error.html", message="Unknown or expired job.", log=[])
    if job["status"] == "done":
        return redirect(url_for("result_page", job_id=job_id))
    if job["status"] == "error":
        return redirect(url_for("error_page", job_id=job_id))
    return render_template(
        "progress.html",
        job_id=job_id,
        state=job["state"],
        year=job["year"],
        month=job["month"],
        segment_id=job["segment_id"],
    )


@app.route("/status/<job_id>")
def status(job_id):
    job = _get_job(job_id)
    if not job:
        return jsonify({"status": "error", "progress": 0, "message": "Unknown or expired job.", "log": []})
    return jsonify(
        {
            "status": job["status"],
            "progress": job["progress"],
            "message": job["message"],
            "log": job["log"][-100:],
        }
    )


@app.route("/result/<job_id>")
def result_page(job_id):
    job = _get_job(job_id)
    if not job:
        return render_template("error.html", message="Unknown or expired job.", log=[])
    if job["status"] == "error":
        return redirect(url_for("error_page", job_id=job_id))
    if job["status"] != "done":
        return redirect(url_for("progress_page", job_id=job_id))

    result = job["result"]

    # Each candidate's images now carry their own lat/lon (not just the
    # segment's shared centroid), since --walk-segment can fetch them from
    # different positions along the segment - so the page can plot each
    # image's actual location/direction, not an approximation.
    attempts_view = []
    for a in result.attempts:
        images_js = [
            {"url": _image_url(d.path), "heading": d.heading, "snippet": d.ocr_snippet, "lat": d.lat, "lon": d.lon, "date": d.capture_date}
            for d in a.image_details
        ]
        matched_index = a.matched_image_index if a.matched_image_index is not None else 0
        # Where/which way to start the interactive Street View panorama:
        # the matched sign's position if there is one, else the first
        # position checked.
        explore_detail = a.image_details[matched_index] if images_js else None
        attempts_view.append(
            {
                "attempt": a,
                "images_js": images_js,
                "annotated_url": _image_url(a.annotated_image) if a.annotated_image else None,
                "matched_index": matched_index,
                "explore_lat": explore_detail.lat if explore_detail else a.lat,
                "explore_lon": explore_detail.lon if explore_detail else a.lon,
                "explore_heading": (explore_detail.heading or 0) if explore_detail else 0,
            }
        )

    # A separate, plain-dict list for the overview map's markers (not
    # attempts_view itself - CandidateAttempt is a dataclass, not
    # JSON-serializable via Jinja's |tojson without this).
    map_points_js = [
        {
            "segment_id": a.segment_id, "status": a.status,
            "lat": entry["explore_lat"], "lon": entry["explore_lon"],
            "street_name": a.row.get("street_name") if a.row else None,
        }
        for entry, a in zip(attempts_view, result.attempts)
    ]

    return render_template(
        "result.html",
        state=job["state"],
        year=job["year"],
        month=job["month"],
        result=result,
        log=job["log"],
        attempts_view=attempts_view,
        map_points_js=map_points_js,
        google_maps_js_key=_google_maps_js_key(),
    )


@app.route("/error/<job_id>")
def error_page(job_id):
    job = _get_job(job_id)
    if not job:
        return render_template("error.html", message="Unknown or expired job.", log=[])
    return render_template("error.html", message=job["error"] or "Unknown error.", log=job["log"])


@app.route("/speed-limits-evaluator", methods=["GET"])
def evaluator_index():
    return render_template(
        "evaluator.html",
        batches=list_batches(),
        criteria_defs=CRITERIA_DEFS,
        us_state_codes=US_STATE_CODES,
        default_year=DEFAULT_QUALITY_YEAR,
        default_month=DEFAULT_QUALITY_MONTH,
        default_project=DEFAULT_PROJECT,
        default_dataset=request.args.get("dataset", "").strip() or DEFAULT_DATASET,
        default_state=request.args.get("state", "").strip().upper(),
        default_custom_test=request.args.get("custom_test", ""),
        default_segment_count=EVALUATOR_DEFAULT_SEGMENT_COUNT,
        max_segment_count=MAX_EVALUATOR_SEGMENT_COUNT,
        default_concurrency=EVALUATOR_DEFAULT_CONCURRENCY,
        max_concurrency=MAX_EVALUATOR_CONCURRENCY,
        default_headings=WEB_DEFAULT_HEADINGS,
        default_headings_relative=WEB_DEFAULT_HEADINGS_RELATIVE,
        default_fov=WEB_DEFAULT_FOV,
        min_fov=MIN_FOV,
        max_fov=MAX_FOV,
        default_walk_segment=WEB_DEFAULT_WALK_SEGMENT,
        default_walk_segment_spacing_m=WEB_DEFAULT_WALK_SEGMENT_SPACING_M,
        default_side_mode=WEB_DEFAULT_SIDE_MODE,
        default_auto_side_offset=WEB_DEFAULT_AUTO_SIDE_OFFSET,
        history_stats=run_history_stats(),
        streetview_rate_per_1000=STREETVIEW_RATE_PER_1000,
        vision_rate_per_1000=VISION_RATE_PER_1000,
        daily_cost_cap=DAILY_COST_CAP_USD,
        today_spent=daily_spend_for_user(_requester_email()),
    )


@app.route("/speed-limits-evaluator/preview-candidates", methods=["POST"])
def evaluator_preview_candidates():
    project = request.form.get("project", "").strip() or DEFAULT_PROJECT
    dataset = request.form.get("dataset", "").strip() or DEFAULT_DATASET
    try:
        requested_count = max(1, min(MAX_EVALUATOR_SEGMENT_COUNT, int(request.form.get("segment_count") or EVALUATOR_DEFAULT_SEGMENT_COUNT)))
    except ValueError:
        requested_count = EVALUATOR_DEFAULT_SEGMENT_COUNT
    return _preview_candidates_response(
        project, dataset,
        request.form.get("state", "").strip().upper(), request.form.get("year", "").strip(), request.form.get("month", "").strip(),
        _read_criteria_from_form(request.form),
        _parse_csv_field(request.form.get("zip_codes", "")), _parse_csv_field(request.form.get("counties", "")),
        requested_count,
        custom_criterion_text=request.form.get("custom_test", ""),
    )


@app.route("/speed-limits-evaluator/start", methods=["POST"])
def evaluator_start():
    state = request.form.get("state", "").strip().upper()
    year = request.form.get("year", "").strip()
    month = request.form.get("month", "").strip()
    project = request.form.get("project", "").strip() or DEFAULT_PROJECT
    dataset = request.form.get("dataset", "").strip() or DEFAULT_DATASET
    label = request.form.get("label", "").strip()

    if not (state and year and month):
        return render_template("error.html", message="State, year, and month are all required.", log=[])

    try:
        segment_count = max(1, min(MAX_EVALUATOR_SEGMENT_COUNT, int(request.form.get("segment_count") or EVALUATOR_DEFAULT_SEGMENT_COUNT)))
    except ValueError:
        segment_count = EVALUATOR_DEFAULT_SEGMENT_COUNT
    try:
        concurrency = max(1, min(MAX_EVALUATOR_CONCURRENCY, int(request.form.get("concurrency") or EVALUATOR_DEFAULT_CONCURRENCY)))
    except ValueError:
        concurrency = EVALUATOR_DEFAULT_CONCURRENCY

    walk_segment = request.form.get("walk_segment") is not None
    try:
        walk_segment_spacing_m = float(request.form.get("walk_segment_spacing_m") or WEB_DEFAULT_WALK_SEGMENT_SPACING_M)
    except ValueError:
        walk_segment_spacing_m = WEB_DEFAULT_WALK_SEGMENT_SPACING_M
    side_mode = request.form.get("side_mode", "").strip()
    if side_mode not in SIDE_MODES:
        side_mode = WEB_DEFAULT_SIDE_MODE
    try:
        side_offset_m = float(request.form.get("side_offset_m") or 20.0)
    except ValueError:
        side_offset_m = 20.0
    auto_side_offset = request.form.get("auto_side_offset") is not None
    headings_raw = request.form.get("headings", "").strip()
    try:
        headings = parse_headings(headings_raw) if headings_raw else DEFAULT_HEADINGS
    except ValueError:
        headings = DEFAULT_HEADINGS
    headings_relative = request.form.get("headings_relative") is not None
    try:
        fov = int(float(request.form.get("fov") or WEB_DEFAULT_FOV))
    except ValueError:
        fov = WEB_DEFAULT_FOV
    if not (MIN_FOV <= fov <= MAX_FOV):
        fov = WEB_DEFAULT_FOV
    criteria = _read_criteria_from_form(request.form)
    zip_codes = _parse_csv_field(request.form.get("zip_codes", ""))
    counties = _parse_csv_field(request.form.get("counties", ""))
    custom_criterion_text = request.form.get("custom_test", "").strip()

    label = label or f"{state}_{year}_{month}_{_now_label_suffix()}"

    # Re-validated here (never trust a client-supplied "already validated"
    # SQL string) against this specific state/year/month table's live
    # columns - see custom_metrics.py's module docstring. Done
    # synchronously so a bad custom test is rejected immediately, same as
    # every other validation error in this route, rather than starting a
    # batch that only fails once run_batch gets to it.
    custom_criterion_sql = None
    if custom_criterion_text:
        try:
            _validate_identifier(state, STATE_RE, "state (expected 2 letters, e.g. NC)")
            table = table_name(state, year, month)
            available_columns = list_table_columns(project, dataset, table)
            validated, _source, _explanation = resolve_custom_criterion_as_expression(
                custom_criterion_text, available_columns, DEFAULT_PROJECT,
            )
            custom_criterion_sql = validated.sql
        except (ValueError, ExpressionError) as e:
            return render_template("error.html", message=f"Custom test: {e}", log=[])

    # Same $600/day/user cap run_batch itself re-checks live as the run
    # progresses (see batch_evaluator.DAILY_COST_CAP_USD) - checked here
    # too so a user who's already over today's cap gets a clear rejection
    # immediately, rather than a batch that's created only to be stopped
    # at its very first status write.
    requester = _requester_email()
    spent_today = daily_spend_for_user(requester)
    if spent_today >= DAILY_COST_CAP_USD:
        return render_template(
            "error.html",
            message=(
                f"Daily cost cap reached: {requester} has already spent ${spent_today:,.2f} today, "
                f"at or over the ${DAILY_COST_CAP_USD:,.0f}/day/user cap. Try again after midnight UTC."
            ),
            log=[],
        )

    config = BatchConfig(
        label=label, state=state, year=year, month=month, project=project, dataset=dataset,
        segment_count=segment_count, concurrency=concurrency, criteria=criteria,
        zip_codes=zip_codes, counties=counties,
        custom_criterion_text=custom_criterion_text, custom_criterion_sql=custom_criterion_sql,
        walk_segment=walk_segment, walk_segment_spacing_m=walk_segment_spacing_m,
        side_mode=side_mode, side_offset_m=side_offset_m, auto_side_offset=auto_side_offset,
        headings=headings, headings_relative=headings_relative, fov=fov,
        started_by=requester,
    )

    batch_id = uuid.uuid4().hex
    cancel_event = threading.Event()
    with BATCH_CANCEL_EVENTS_LOCK:
        BATCH_CANCEL_EVENTS[batch_id] = cancel_event
        while len(BATCH_CANCEL_EVENTS) > EVALUATOR_MAX_JOBS_IN_MEMORY:
            del BATCH_CANCEL_EVENTS[next(iter(BATCH_CANCEL_EVENTS))]

    thread = threading.Thread(target=run_batch, args=(batch_id, config, cancel_event), daemon=True)
    thread.start()
    return redirect(url_for("evaluator_status_page", batch_id=batch_id))


@app.route("/speed-limits-evaluator/<batch_id>")
def evaluator_status_page(batch_id):
    status = read_status(batch_id)
    if not status:
        return render_template("error.html", message="Unknown or expired batch run.", log=[])
    return render_template(
        "evaluator_status.html",
        batch_id=batch_id,
        status=status,
        fc_breakdown=breakdown_by_functional_class(status.get("results") or []),
    )


@app.route("/speed-limits-evaluator/<batch_id>/status")
def evaluator_status_json(batch_id):
    status = read_status(batch_id)
    if not status:
        return jsonify({"run_status": "error", "error": "Unknown or expired batch run."})
    return jsonify(status)


@app.route("/speed-limits-evaluator/<batch_id>/resume", methods=["POST"])
def evaluator_resume(batch_id):
    """Continues a prior batch (interrupted by an instance restart, a
    crash, a user Cancel, or the daily cost cap) under this SAME batch_id,
    reusing its already-done segments - see batch_evaluator.run_batch's
    own `resume=True` docstring. Reads only durable status (read_status),
    never BATCH_CANCEL_EVENTS, deliberately: that in-memory dict is empty
    after exactly the kind of instance restart this exists to recover
    from, so gating resume on it being populated would defeat the point."""
    status = read_status(batch_id)
    if not status:
        return render_template("error.html", message="Unknown or expired batch run - nothing to resume.", log=[])
    if status.get("run_status") == "running":
        with BATCH_CANCEL_EVENTS_LOCK:
            still_live = batch_id in BATCH_CANCEL_EVENTS
        if still_live:
            return render_template(
                "error.html",
                message="This batch is still actively running in this process - nothing to resume yet. Cancel it first if you want to restart it.",
                log=[],
            )
        # status.json says "running" but this process has no matching
        # cancel_event - exactly the "instance restarted mid-batch" gap
        # CLAUDE.md documents as this feature's original motivation.
        # Falling through to resume is correct: nothing is actually still
        # processing it.
    cancel_event = threading.Event()
    with BATCH_CANCEL_EVENTS_LOCK:
        BATCH_CANCEL_EVENTS[batch_id] = cancel_event
        while len(BATCH_CANCEL_EVENTS) > EVALUATOR_MAX_JOBS_IN_MEMORY:
            del BATCH_CANCEL_EVENTS[next(iter(BATCH_CANCEL_EVENTS))]
    thread = threading.Thread(target=run_batch, args=(batch_id, None, cancel_event), kwargs={"resume": True}, daemon=True)
    thread.start()
    return redirect(url_for("evaluator_status_page", batch_id=batch_id))


@app.route("/speed-limits-evaluator/<batch_id>/cancel", methods=["POST"])
def evaluator_cancel(batch_id):
    with BATCH_CANCEL_EVENTS_LOCK:
        event = BATCH_CANCEL_EVENTS.get(batch_id)
    if event:
        event.set()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "message": "Not running in this process (already finished, or a prior instance)."})


@app.route("/speed-limits-evaluator/<batch_id>/csv")
def evaluator_csv(batch_id):
    path = csv_path_if_exists(batch_id)
    if not path:
        return render_template("error.html", message="No CSV available for this batch run yet.", log=[])
    return Response(
        path.read_text(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{batch_id}.csv"'},
    )


@app.route("/images/<path:filename>")
def images(filename):
    # When a GCS-backed cache is configured (e.g. Cloud Run, whose local
    # disk doesn't survive restarts or is per-instance), a file missing
    # locally may still exist there from a prior run/instance - pull it
    # down before serving. Contained to OUT_DIR (resolved/checked before
    # any filesystem operation) so a crafted filename can't be used to
    # probe or write outside it; send_from_directory below independently
    # guards the actual response the same way regardless.
    if GCS_CACHE_BUCKET:
        local_path = (OUT_DIR / filename).resolve()
        out_root = OUT_DIR.resolve()
        if local_path == out_root or out_root in local_path.parents:
            gcs_cache_pull(local_path)
    return send_from_directory(OUT_DIR, filename)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
