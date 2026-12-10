# speed_limit_check - working conventions

- **Standing rule, explicit: "reports that take substantial time should
  always be saved and made easy to retrieve in the application right
  next to where they are generated."** Applies to every feature in this
  app, not just the one being built when this was said (the Model
  Registry Compare -> Quality Checker bridge, see the Model Registry
  Compare section below) - two separate requirements, both already true
  of the big existing time-consuming features here (precision-sample,
  the Evaluator, the sign checker: all durably persisted to disk+GCS,
  all resumable, all listed on their own page) but worth restating
  explicitly for any NEW one:
  1. **Saved**: a durable record (disk + GCS mirror, this app's existing
     pattern - `_persist_precision_job`/`bq_writer.py`/`gcs_cache_push`
     are the established mechanisms, not a new one) that survives a
     restart and a page reload, not just in-memory/JS state.
  2. **Easy to retrieve right next to where it's generated**: not only
     on a separate "all runs" list elsewhere in the app (useful too, but
     not a substitute) - the page/tab that LAUNCHED a long-running
     report should itself show "this has already been run, here's where
     to find it" on a later visit, without the user having to remember a
     job id or go hunting. When a long-running feature is launched FROM
     another page's own data (e.g. Quality Checker runs launched from a
     Model Registry Compare report), persist that originating
     association too (a small durable index, not just the run itself),
     so the launching page can list its own prior runs.
- **Standing rule, explicit: "always update intermediate results at least
  once per minute"** for any long-running process, and **"always offer a
  stop button for any process that is expected to be longer than 1
  minute."** Two related but distinct requirements for every such
  feature in this app (precision-sample/Quality Checker, the Evaluator,
  the sign checker, and anything new), not just the one being built when
  this was said:
  1. **Progress that actually moves, at least every 60s** - not just a
     byte/cost estimate that's known almost immediately and then sits
     fixed for the whole run (confirmed real complaint - see the Model
     Registry Compare section's own `job_progress_fraction` follow-up).
     For a job with real per-step milestones (one sampled segment
     finishing, one BigQuery stage completing), surface THAT as it
     happens, not just at the very end - "break it into parts, show each
     result" applies generally, not only to the one feature it was first
     said about. An elapsed-time clock is an acceptable minimum fallback
     when no finer signal exists, never a substitute for one that does.
  2. **A real Cancel/Stop control** wired to an actual
     `threading.Event` the work loop checks (`batch_evaluator.run_batch`'s
     own `_worker`/`cancel_event` is the established pattern - check only
     at the top of each unit of work, before it spends anything; don't
     interrupt work already in flight). Not just a disabled/decorative
     button. A cancelled run should leave a valid, resumable checkpoint
     when this app's existing resume mechanism already applies to that
     feature (precision-sample) - cancelling is "stop spending now," not
     "throw away what's already done."
- **Standing rule, explicit: "every street segment should always have a
  link to [Street View] and [Google] Maps, and hovering above it should
  give some information (street name, state, etc.)"**, and **"hovering
  over labels of tables should [show] some short explanation."** Two
  related conventions for every NEW table/map/list this app shows a
  segment or a column label in:
  1. Every segment reference gets BOTH a Street View link (the existing
     no-API-key `https://www.google.com/maps?q=&layer=c&cbll=<lat>,<lon>`
     pattern already used everywhere - see this file's own older note on
     that) AND a plain Google Maps link/pin for the same coordinates
     (new - not yet standard before this instruction), plus a hover
     tooltip (a plain `title="..."` attribute is enough) giving at least
     street name and state/functional class where known.
  2. Every table's column headers get a hover tooltip (`title="..."`)
     explaining what that column means - same spirit as the Quality
     page's own per-metric `data-description` pattern, just generalized
     to column headers, and via the simplest mechanism (a native
     tooltip), not a new UI widget.
  **Scope note**: applied to new/touched UI going forward (e.g. the
  Quality Checker's own live per-segment table, see the Model Registry
  Compare section below) - retrofitting every EXISTING table/map across
  the whole app (Quality, Explore, the sign checker, the Evaluator,
  Lanes, ...) to add both is a real, separate pass of its own, not
  something to rush through inside an unrelated change. Flag it
  explicitly rather than silently leaving it undone.
- **Standing rule, explicit: "in any list of states always put US first,
  separated by a barrier horizontal line, then all states."** "US" is a
  real, legitimate archived "state" value in this app's registries, not
  a placeholder - confirmed live (`calc_archive.model_registry_results`
  has a real `state='US'` row for nationwide archives; lanes' own
  per-state table discovery could pick one up the same way once a
  nationwide lanes snapshot exists, via the identical 2-letter-code
  regex `_list_lanes_feature_tables` already uses) - so sorting a state
  list plain alphabetically silently buries "US" between "TX" and "UT"
  instead of surfacing it as the deliberate top-level choice it is.
  `app.py`'s `_sort_states_us_first(states)` (`sorted(states, key=lambda
  s: (s.state != "US", s.state))`) is the one shared place this is
  decided - applied in `/models/states` (feeds both
  `/models/compare-map`'s `#cmp-state` select and the Model Registry
  Compare sidebar's own state list, speed-limits AND lanes alike) and in
  `lanes_page()`'s own `lanes_states`. Each consumer then renders a
  visual divider right after the first entry, but only when that first
  entry actually is "US" (never an unconditional divider) - a disabled
  `<option>──────────</option>` for a real `<select>`
  (`compare_map.html`, `lanes.html`), a plain `<hr>` for the sidebar's
  own custom div-based list (`_model_library_sidebar.html`'s
  `renderStates()`). Scoped to actual single-state PICKER lists where
  nationwide is a real, selectable choice - NOT the Quality/Explore/
  Evaluator pages' own free-text "states" field (a multi-state CSV
  filter with no single "nationwide" concept, backed by a plain
  `US_STATE_CODES` enumeration that doesn't include "US" as a value to
  begin with) and not a native `<datalist>` (no browser support for a
  visual divider there regardless - the Quality page's own precision-
  sample state field already puts "US" first in its datalist for other
  reasons, but was left without a divider since one can't be rendered).
  `lanes_page()`'s own "no state in the URL - pick a default" fallback
  deliberately skips "US" when choosing that default (defaults to the
  first REAL state, falling back to "US" only if it's the sole entry) -
  this ordering rule is about DISPLAY position in the picker, not about
  changing what a fresh page load defaults to.
- This app is "Archimedes", MooveAI's platform for data science on
  movement data - a window into how MooveAI's road-intelligence models
  work, their results, and their performance (not just a "quality
  checker" - "checking quality vs. ground truth" is one specific lens
  this platform gives you into a model, not the whole point of it).
  One Flask app (`app.py`), one deployment, seven pages: `/` (hub, the
  model catalog - just that, see the "Standard site chrome" bullet's
  Explore note below for why it's deliberately NOT also the Explore
  page), `/explore` (the live sample map), `/speed-limits` (Speed-Limits
  Quality - nationwide BigQuery metrics), `/sign-checker` (the original
  per-segment Street View sign checker), `/speed-limits-evaluator`
  (Speed-Limits Evaluator - batch/concurrent version of the sign
  checker, see below), `/agent` (the standalone "Ask Archimedes" AI
  agent page), `/deploy` (a static deployment-info reference page). Keep
  it this way - do not split into separate apps/deployments unless
  explicitly asked to (this was tried and explicitly reverted: "stop --
  i want them all in one app, one deployment").
- **Branding: a `static/` folder (Flask's default static route, no extra
  route code needed) holds two real brand assets, both committed to git
  as regular files, not generated at request time.**
  - `static/favicon.svg` (+ `favicon-32.png`/`apple-touch-icon.png`
    fallbacks) is Moove's own ring/infinity mark - the path data was
    extracted verbatim from the company's official logo file
    (`MooveAI LOGO SVG.svg`, pulled from Drive), just the icon without
    the wordmark text, in Moove's brand teal `#00b5ad`. Wired into every
    page via `templates/layout.html`'s `<head>` (`<link rel="icon">`
    etc.) - don't invent a different mark or guess at Moove's colors;
    if this ever needs regenerating, re-extract from the official Drive
    asset rather than approximating by eye.
  - `static/archimedes-mark.svg` is a deliberate MELD of the two marks,
    not just a matching color: it's Moove's own two-ring path (the same
    one `favicon.svg` uses, kept whole and unaltered on the left) with
    its right ring's hole filled in as a disc carrying an Archimedean
    spiral (r = a + b*theta, generated parametrically - see the file's
    inline comment) in white - one ring reads as Moove's, the other as
    Archimedes' own. The two ring centers were measured empirically
    (pixel-centroid analysis of the rendered favicon, not hand-derived
    from the path's bezier numbers) before placing the spiral. Its
    natural aspect ratio is ~1.75:1 (wide), not square - `.hero-mark` in
    this same file is `height: 60px; width: auto` for that reason; don't
    force it back to a fixed square box without re-checking it doesn't
    squish. Used in the hub page's hero and nowhere else yet. The plain
    Moove ring mark (`favicon.svg`) is used everywhere else branding
    appears (the tab icon, the footer) - only the hub hero's own logo is
    the melded one, since that's specifically Archimedes' own mark, not
    a second favicon.
  - Both PNG fallbacks were rasterized once via headless Chromium
    (Playwright, `executablePath: '/opt/pw-browsers/chromium'`) and
    committed as static files - there's no server-side SVG-to-PNG
    rendering at runtime, so regenerating them (if the SVGs ever change)
    is a one-off manual step, not something `app.py` does.
  - `static/models/*.svg` (`speed_limits.svg`, `lanes.svg`,
    `construction_zones.svg`, `accident_prediction.svg`,
    `accident_detection.svg`) - one illustration per `HUB_MODELS` entry,
    shown as a banner image on its hub card (`.model-banner-img`,
    `object-fit: cover` at a fixed height) via the `icon` key. **These are
    hand-authored SVG scenes, not photos or model-generated images** -
    this environment has no image-generation tool (no DALL-E/Imagen
    access), and a Drive search for real photography Moove already owned
    turned up nothing usable (only logos, screenshots, and academic
    chart exports - see the session that added these for the full
    search). Asked to make them "real-world images (generated)" and
    then, once that was confirmed infeasible here, told to "upgrade the
    icons" instead - so don't mistake these for a placeholder that still
    needs replacing with something more real; richer illustration is the
    agreed-on outcome for now. Each one shares one visual language (sky
    gradient + rolling hill + a perspective road built from a shared
    `base_scene()`-style helper, receding dashed center line, a small
    consistent color palette - asphalt gray, grass green, Moove teal,
    warning orange/yellow) with a literal scene depicting its model: a
    "SPEED 55" sign on a post for Speed Limits, three cars in distinct
    lanes for Lanes, cones + a striped barrier + a diamond warning sign
    for Construction Zones, a car with radar-style forecast arcs and a
    highlighted risk patch ahead for Accident Prediction, two collided
    cars with an impact starburst for Accident Detection. Keep both
    patterns - the shared background language AND the one-scene-per-model
    literalism - if a new model is ever added, rather than reusing a
    generic placeholder. `.model-card.placeholder .model-banner-img`
    desaturates+dims the "coming soon" ones via CSS
    (`filter: grayscale(45%); opacity: 0.75`) rather than needing a
    second muted copy of each asset. If you regenerate one of these,
    watch out for SVG elliptical-arc sweep-flag direction (`A rx ry 0
    large-arc-flag sweep-flag x y`) - an earlier (now-replaced) version
    of the Speed Limits glyph's gauge arc first came out drawing the
    wrong (minor) arc through the bottom of the dial because of this,
    caught by actually rendering it (headless Chromium screenshot) and
    looking, not by reasoning about the path text - the same lesson
    applies to any new arc math in these scenes.
- **Standard site chrome - top nav, footer, account avatar - all live in
  `layout.html`'s `<body>`, once, so every page gets the same one
  automatically (no per-template copy to keep in sync).**
  - **Top nav**: 5 links - Quality, Explore, Agent, Deploy, Run - each a
    literal 1:1 page name/route (`/speed-limits`, `/explore`, `/agent`,
    `/deploy`, `/speed-limits-evaluator`). **`/` (the hub) is
    deliberately NOT one of the five nav targets and carries no active
    nav state of its own** - it's reached via the brand mark/wordmark at
    the far left of the nav, same as any conventional "logo goes home"
    pattern, not via a tab. This was explicitly corrected once already:
    Explore's live sample map briefly lived at the top of `/` itself,
    and got moved out to its own `/explore` page because "the main page
    should not have explore, it should have the models" - don't
    re-merge them; `/` (`hub()`, `hub.html`) stays just the model
    catalog, `/explore` (`explore_page()`, `explore.html`) stays just the
    sample map (+ a couple of "more ways to explore" links). Active-state
    highlighting for all five is server-side (`request.path == '/...'`
    in `layout.html`) - a plain per-page match, no client-side hash
    detection needed since none of the five nav targets are anchors
    anymore. If Sign Checker (`/sign-checker`) ever needs its own
    top-level nav slot, that's a 6th item, not a repurposing of one of
    these five - the user asked for exactly these five.
  - **`/agent`** (`app.py`'s `agent_page()`, `templates/agent.html`) is a
    standalone home for the Custom test/"Ask Archimedes" AI-agent box
    (see custom_metrics.py) - NOT a duplicate implementation. The box's
    markup+JS live once, in `templates/_ask_archimedes.html`, and both
    `quality.html` and `agent.html` `{% include %}` it - the user
    explicitly asked to keep the box on the Quality page too when adding
    the standalone page, so both stay, sharing one implementation rather
    than forking into two copies that could drift. The include is
    self-contained (its own `escapeHtml`, its own `#ask-archimedes-state-list`
    datalist so it doesn't collide with `quality.html`'s own `#state-list`)
    and needs only a `form#quality-filters-form` containing a
    `select#table` somewhere on the including page - `agent.html`'s own
    "Data source" card supplies a minimal one (just a table picker; the
    fuller Quality page's states/fc/zip/county filters aren't required
    for a comparison to validate, they only narrow which segments count).
    A table is required even for a pure Q&A question, since
    `/speed-limits/custom-test(/sample)` needs one to fetch
    `available_columns` to validate any comparison against - there's no
    page-independent default. `app.py`'s `_table_options_and_default()`
    (used by the Quality page, `/agent`, and the hub's sample map alike)
    factors out that "pick the live default table, live-list every option"
    logic - don't re-duplicate it a fourth time if another page ever
    needs a table picker. **`agent.html`'s card order is Ask Archimedes
    first, Data source second** ("put 'Ask Archimedes' as the top thing to
    do in the page" was explicit) - the opposite of the original build
    order, where Data source came first since the box technically depends
    on it. That dependency is fine either way: `_ask_archimedes.html`'s
    own JS only touches `#table`/`#quality-filters-form` from inside
    functions (`runCustomTest()` etc.), never at script-parse time, so
    which card the browser lays out first doesn't matter - don't assume
    the Data source card has to precede the include in the template just
    because it's referenced by ID.
  - **`/deploy`** (`app.py`'s `deploy_info()`, `templates/deploy_info.html`)
    is a deliberately static reference page - real, already-documented
    facts (service name/project/region/bucket, the IAP access model, the
    `deploy.sh` invocation) restated for in-app visibility, NOT a live
    status dashboard. This app has no wired-up Cloud Run/GCP Admin API
    calls to report real revision/traffic/health, and the page says so
    explicitly ("not a live dashboard") rather than implying it's
    monitoring anything - don't quietly turn this into something that
    looks live without actually wiring up real monitoring calls behind
    it, that would be misleading.
  - **Account avatar** (top right of the nav, every page): a generated
    initials-on-a-color-disc avatar, never a real profile photo - IAP
    (see `_requester_email()`) only ever forwards the signed-in user's
    *email* via `X-Goog-Authenticated-User-Email`, never a picture, so
    there is no real photo this app could show even if it tried; showing
    a generated avatar is the honest choice, not a placeholder for a
    "real" image to add later. `app.py`'s `_user_initials()`/
    `_user_avatar_color()` derive both deterministically from the email
    (a fixed palette, hashed - same person always gets the same color,
    not a new random one per page load) and are injected into every
    template via the `_inject_nav_context()` context processor, alongside
    `current_year` for the footer's copyright line - add any future
    "every page needs this" value there rather than passing it through
    every individual `render_template()` call. Local dev (no IAP) shows a
    plain "?" avatar and a "not signed in" note instead of a broken
    email/sign-out link - checked via `nav_user_signed_in`. "Sign out"
    links to IAP's own standard `/_gcp_iap/clear_login_cookie` path (a
    documented Google convention, not a guessed URL) - there's no
    app-level session/login of its own to sign out of, IAP owns all of
    that.
  - **Footer**: brand + `moove.ai`/Explore/Deploy links + a copyright
    line, same on every page. Kept deliberately modest (no fabricated
    Privacy/Terms/social-links rows) - this is an internal tool without
    public-facing policy pages, so a marketing-site-style footer would
    just be inventing links to pages that don't exist.
  - `layout.html` also carries a `--moove-teal` CSS variable kept
    deliberately separate from `--accent` (this app's own
    long-established UI blue, used for every button/link) - brand
    touches use teal, the functional UI didn't get re-themed. (The
    footer itself is documented under "Standard site chrome" above - it
    grew from this one-liner into a fuller brand+links+copyright row.)
  - `Dockerfile`'s `COPY` line needs `static/` - same "don't forget the
    new thing" mistake this file already warns about for new Python
    modules.
  - The hub page (`hub.html`) is the one page with a custom
    `{% block header %}` override (a hero: mark + title + tagline +
    one-paragraph description) instead of the plain
    breadcrumb/h1/subtitle every other page gets from `layout.html`'s
    default `header` block - if hub.html's hero ever needs to change,
    edit its own `header` block, not `layout.html`'s default (which every
    other page still uses as-is).
  - **`/explore` is a live sample map (its own top card, "Live sample")
    with a filters card underneath it ("Pick what to explore")**, not a
    screenshot, a static illustration, or a map fixed to "vs. OSM,
    nationwide". It started as the latter ("put an initial
    OSM-comparison sample map at the top of the [Explore] page", and
    when a first version put this on the hub page instead, explicitly
    corrected - see the Top nav bullet above), was then generalized to
    take filters ("Explore should let me change what to present/explore
    with the same map visualization"), and finally had those two split
    into separate cards with the map first ("reverse order -- map on
    top, pick what to explore underneath") - keep the map card first in
    `explore.html`, the filters card second; don't re-merge them into
    one card or flip the order back. `#explore-filters-form`
    (table/metric/states/mismatch-threshold, same `method="get" action=
    "/explore"` full-page-reload pattern as the Quality page's own main
    filters form, not a client-side-only control) submits back to
    `explore_page()` in `app.py`, which validates each param
    (`metric` against `QUALITY_METRIC_KEYS`, falling back to `diff_osm`
    on anything unrecognized rather than 500ing; `param1` parsed as a
    float then coerced back to a bare int like `10` instead of `10.0`
    when it has no fractional part, for a clean number-input display)
    and re-derives `sample_map_infer_field` for *whichever* table is
    selected via the same `list_infer_fields()` call the Quality page
    uses - don't let this get stuck reusing the previous table's infer
    field after a table switch. `table_options`/`selected_table_option`
    still come from the same `_table_options_and_default()` helper the
    Quality page and `/agent` also use. `explore.html`'s inline script
    auto-fetches `/speed-limits/sample-mismatches` on page load using
    whatever table/infer_field/metric/states/param1 the form just
    submitted (no separate button - it's meant to already be there when
    you arrive, same as before) - the exact same endpoint and
    Leaflet-marker-drawing logic as the Quality page's own "Map: where
    the worst mismatches are" issue map, just reading its query params
    from the page's own filters instead of hardcoded nationwide/`diff_osm`
    defaults. The status message and every marker popup pull the
    metric's display name from the `<select>`'s own selected `<option>`
    text (not a second hardcoded metric-name lookup) and show the
    selected states or "nationwide" when left blank, so "vs. OSM" isn't
    baked into the copy anymore either. If the table/infer_field lookup
    fails (e.g. no BigQuery credentials in local dev), `explore_page()`
    still catches it and passes `sample_map_error` through - the card
    shows that message instead of attempting a doomed fetch, never a raw
    500. Verified with a stubbed-Leaflet Node/Playwright test (this
    sandbox has no network access to the real Leaflet CDN) confirming
    markers actually get drawn and popups are populated correctly with
    the dynamic metric/states text, not just that the card renders.
- **`speed_limit_here_mph` is always wrapped in `ROUND()`, everywhere it's
  referenced.** It's stored as a precise km/h->mph conversion (e.g.
  `24.860161591050343`, confirmed live - not `25`), unlike every other
  speed column here (OSM's, the inferred ones, observed avg, freeflow),
  which are clean values. Left unrounded, that conversion noise reads as
  spurious mismatch magnitude anywhere it's compared, and shows up as an
  ugly non-round number anywhere it's displayed. Fixed at the SQL level,
  not just for display, since the noise was real error in the actual
  selection/mismatch math, not just cosmetic: `find_bad_speed_limit.CRITERIA_DEFS`'s
  `here_osm_agree`/`infer_vs_here`/`infer_corrected_vs_here` entries (sql
  and, where present, order_expr) and `quality_metrics.QUALITY_METRICS`'s
  `diff_here` entry (sql and magnitude_expr) all wrap it in `ROUND(...)`.
  `find_bad_speed_limit.build_candidates_query`/`fetch_candidate_by_id`
  additionally do `SELECT * EXCEPT (geom) REPLACE (ROUND(speed_limit_here_mph)
  AS speed_limit_here_mph), ...` so the *returned* row already carries
  the rounded value too - everything downstream (CSV, templates,
  `attempt.row`) gets it rounded for free, no separate display-side
  rounding needed. If a new query references `speed_limit_here_mph`
  directly (rather than through these existing helpers), wrap it in
  `ROUND()` there too - confirmed this matters with real numbers (a raw
  33.8% "vs. HERE" mismatch rate in the Quality page's aggregate for NC,
  vs. a much lower rate once rounded).
- **Every `here_segment_id` shown anywhere in the app links to Street
  View** - a plain, no-API-key
  `https://www.google.com/maps?q=&layer=c&cbll=<lat>,<lon>` link (same
  URL shape everywhere, no shared helper needed - each template is
  standalone, like `escapeHtml` is already duplicated per template).
  Covers: the Evaluator's Results table (`evaluator_status.html`, both
  the Jinja-rendered version and the JS `render()` mirror - a fourth
  Jinja/JS pair to keep in sync, alongside the results table, FC
  breakdown, and map already documented above) and its CSV export
  (`batch_evaluator._build_csv_row`'s new `streetview_url` column, via
  `_streetview_url(lat, lon)`); the sign checker's "Candidates tried"
  list (`result.html`, alongside the existing "Explore in Google Maps"
  button, not instead of it); and every marker popup on every map this
  app has (Evaluator status/preview, sign checker result/preview,
  Quality's issue map) - five separate popup-building call sites, each
  needing its own added `bits.push(...)` line since none of them share
  a common renderer.
- **Zip code / county filtering, in all three tools** (sign checker,
  Evaluator, Quality) - `find_bad_speed_limit.build_geo_filter_sql(
  zip_codes, counties, states, geom_column="geom")` is the single shared
  implementation (`quality_metrics.build_quality_query` and
  `find_bad_speed_limit.build_candidates_query`/`fetch_candidates` both
  call it), since none of this app's own tables have a zip/county column
  - it's a real spatial join against `bigquery-public-data.geo_us_boundaries`
  (`zip_codes`/`counties`), which does. **Must use
  `ST_INTERSECTS(geom, (SELECT ST_UNION_AGG(...) FROM boundary WHERE
  ...))` - a scalar subquery pre-unioning the matching polygon(s) into
  one geography - not a correlated `EXISTS(...ST_INTERSECTS...)`/JOIN
  against the boundary table.** The EXISTS form was the first thing
  tried and looked reasonable, but BigQuery's optimizer rewrites it into
  a LEFT SEMI JOIN and then rejects it ("cannot be used without a
  condition that is an equality of fields from both sides") since a
  spatial predicate alone isn't an equality condition - confirmed by
  actually running both forms against this project's real tables (not
  just reasoning about it) before picking the one that works. County
  names aren't unique nationwide (many states have a "Washington
  County") - `STATE_FIPS_CODES` (a fixed USPS-code -> FIPS mapping, not
  looked up live) scopes the county match to whatever state(s) are
  already in play, since `bigquery-public-data.geo_us_boundaries.counties`
  has no 2-letter state code column of its own; zip codes are already
  globally unique and don't need this. This is a real, materially more
  expensive query than this app's other (plain column-equality) filters
  - don't add it to a query path that doesn't already scope itself to a
  state or a handful of states first. Every candidates-cache key
  (`find_bad_speed_limit._candidates_cache_key`) and quality-metrics
  cache key (`quality_metrics.fetch_quality_metrics`, via
  `dataclasses.asdict(QualityFilters)`) includes zip_codes/counties -
  don't let a new caching path forget them, or a filtered and
  unfiltered request could wrongly share a cached result.
- **"Preview candidates on map"** (Sign Checker's `index.html` and the
  Evaluator's `evaluator.html`, both near their submit button) - a
  preview-only projection of the roads the current form's state/
  criteria/zip/county filters would select, before committing to an
  actual run. `app.py`'s shared `_preview_candidates_response()` backs
  both `/sign-checker/preview-candidates` and
  `/speed-limits-evaluator/preview-candidates` - the same
  `fetch_candidates()` call a real run makes, capped at
  `PREVIEW_MAX_SEGMENTS` (300, independent of the real run's own
  segment_count/candidates cap) so the preview query and map stay cheap
  and responsive regardless of how large the actual run is configured
  for. Only the fields that affect *which* segments get selected are
  read (state/year/month/project/dataset/criteria/zip_codes/counties) -
  walk/side/heading/fov settings don't matter here, they only affect how
  each already-selected segment is later checked. This is explicitly
  preview-only, not a picker: clicking a marker just shows that
  candidate's info, there's no click-to-select/deselect - a deliberate
  scope decision, not a missing feature.
- **Quality page issue map** ("Map: where the worst mismatches are" card,
  right below the Filters form in `quality.html`) - "visualize where the
  issues/accuracies are," the last of the originally-requested mapping
  capabilities. The Quality page's main query is a pure aggregate
  (COUNT/SUM, see `build_quality_query`) - it has no per-row geometry to
  plot, so this needed a genuinely different query shape, not an option
  bolted onto the existing one:
  `quality_metrics.build_sample_mismatches_query(f, metric_key, limit)`
  is row-level, one metric's own condition (from `QUALITY_METRICS`,
  reusing the exact same `"sql"` each metric's stat tile/aggregate
  already uses - never a second copy of the condition), ordered by that
  metric's own `"magnitude_expr"` descending (worst offenders first) and
  capped at `PREVIEW_MAX_SEGMENTS`. `_common_filter_where_parts(f)`
  factors out the states/functional_classes/zip_codes/counties portion
  of the WHERE clause shared with `build_quality_query`, so the two can
  never silently disagree about what a filter selection means. Served
  by `GET /speed-limits/sample-mismatches` (metric + the same filter
  query params as the main page), triggered on demand by a button (not
  loaded with the rest of the page - it's its own BigQuery query, no
  reason to pay for it before someone asks). Markers are sized by that
  segment's own mismatch magnitude relative to the *sample's own*
  min/max (not a fixed scale) - "how bad" varies a lot by metric (a
  15mph freeflow overshoot isn't the same severity as a 60mph one), so a
  fixed radius scale would either be too flat or clip on every request.
  - **Every metric explains what selecting it means, right in the
    picker** ("for each of the comparable [metrics] ... explain what
    they mean upon selection" was explicit) - `QUALITY_METRICS` entries
    in `quality_metrics.py` each got a one-sentence `"description"` (e.g.
    the two "implausible" metrics' descriptions explicitly say "a
    data-quality check, not a comparison" and name which threshold param
    they read, since those two use `@param2` while the four "disagrees
    with X" metrics use `@param1` - easy to miss from the option text
    alone). Both `app.py` routes that build `quality_metric_choices`
    (`explore_page()` and `speed_limits_quality()`) now pass `key`/
    `name`/`description` per metric, not just `key`/`name` - keep both
    in sync if a third metric-picker page is ever added, rather than
    letting one drift back to name-only options. Both templates render
    it the same way: each `<option>` carries a `data-description`
    attribute (Jinja's default autoescaping handles the apostrophes in
    the text - e.g. "OpenStreetMap's" - so no manual escaping needed),
    and a `<p>` right under the `<select>` (`#metric-description` on
    `explore.html`, `#map-metric-description` on `quality.html`'s own
    `#map-metric` picker) is populated from the selected option's
    `dataset.description` on page load and on every `change` - two
    separate small JS blocks, not a shared helper, matching this app's
    existing per-template `escapeHtml`-style convention rather than
    introducing a new shared-JS file for one function.
- **Speed-Limits Evaluator** (`/speed-limits-evaluator`,
  `batch_evaluator.py`): runs up to `segment_count` (default 1000)
  candidate segments for one state through the *same* per-segment logic
  the sign checker uses, concurrently (default 10 workers, user-settable)
  instead of one at a time. Built by extracting `run_pipeline`'s
  per-candidate loop body in `find_bad_speed_limit.py` into a standalone
  `_process_one_candidate()` - `run_pipeline` itself now just calls that
  once per candidate serially (behavior verified unchanged via a direct
  test - walk_all stop-at-match semantics, attempt ordering/statuses, all
  preserved), and `batch_evaluator.py` calls the same function from a
  `ThreadPoolExecutor`. Deliberately did NOT add a new rate limiter for
  this: `find_bad_speed_limit.py`'s Street View throttle
  (`_streetview_throttle_lock`, a process-global `threading.Lock`) already
  serializes every worker thread's Street View calls correctly regardless
  of concurrency - don't reintroduce per-thread-only throttling here, the
  existing global lock is what makes concurrency safe against Google's
  rate limits.
  - **Durability**: status/results are NOT just in-memory - they're
    written to `output/_batch_jobs/<batch_id>/status.json` (+ `results.csv`
    on completion, + an `index.json` listing every run) and mirrored to
    GCS the same way every other cache in this app is
    (`gcs_cache_pull`/`gcs_cache_push`). A status page always reads fresh
    from there, not from any in-memory job dict - that's what makes
    "leave and come back later" actually work. The persisted status
    includes the run's full `config` (criteria, walk/side/heading/fov
    settings) too, not just headline fields - needed for the "compare
    against a later run over the same streets" use case this was built
    for; don't strip that down to save space.
  - **Resumable, explicitly** - `batch_evaluator.run_batch(batch_id,
    config, cancel_event, resume=True)` continues a prior batch under the
    SAME `batch_id` (an instance restart mid-batch, a crash, a
    user Cancel, or hitting the daily cost cap all leave one resumable)
    instead of starting over, matching the same "always write
    intermediate results, always resumable" standard already applied to
    `precision_sample.py`. `config` is ignored on a resume - the prior
    run's own persisted `status["config"]` is authoritative, same as
    `precision_sample.run_precision_sample`'s own `resume_from` semantics
    ("the checkpoint is always authoritative"). Every already-done
    segment (any non-"error" result - "no_sign_read"/"no_coverage" are
    legitimate finished outcomes, only a real "error" gets retried) is
    carried over with zero new Street View/Vision calls;
    `fetch_candidates()` is re-run (cheap - it's a single deterministic
    query, confirmed no `RAND()` anywhere in it) rather than needing the
    raw candidate rows persisted, since the same config always reproduces
    the same candidate set/order. The prior run's `results.csv` rows for
    carried-over segments are merged into the new CSV too (read back via
    `csv.DictReader`, filtered to the carried segment ids) - a resumed
    run's final CSV always covers every segment ever processed under this
    id, not just the latest leg. `actual_streetview_calls`/
    `actual_vision_calls`/`elapsed_seconds` add the prior run's own
    totals as a baseline (`_finalize_usage`'s `baseline_*` args) rather
    than resetting to 0, since `daily_spend_for_user`'s cap enforcement
    and `run_history_stats()` both need the real cumulative cost across
    every resume. Status.json itself is now written after EVERY completed
    segment (not every 10th, as it used to be) - a crash/restart must
    never lose more than the handful of segments actually in flight at
    that moment (bounded by `config.concurrency`); this is cheap even at
    this cadence since `gcs_cache_push` (inside `_write_status`) is
    asynchronous. The daily-cap re-check itself (a real cross-batch scan
    via `daily_spend_for_user`) deliberately stays on its original every-
    10th-completion cadence - unlike the status write, that one is
    actually expensive to run on every single segment under high
    concurrency. Triggered from the status page's "Resume" button
    (`evaluator_status.html`, shown whenever `run_status` is `error` or
    `cancelled` with `done_count < total_count`) via `POST
    /speed-limits-evaluator/<batch_id>/resume` (`app.py`'s
    `evaluator_resume()`) - which reads only durable `read_status()`,
    deliberately never `BATCH_CANCEL_EVENTS`, since that in-memory dict is
    empty after exactly the kind of instance restart this exists to
    recover from; gating resume on it being populated would defeat the
    point. `--min-instances=1` in `deploy.sh`/`gcloud run deploy` would
    still prevent the restart from happening in the first place, but
    remains **not currently added** (a standing-cost commitment that
    wasn't explicitly signed off on) - resume is what makes a restart
    recoverable after the fact instead, not a replacement for ever
    needing that flag.
  - **Cancellation** is in-memory only (`app.py`'s `BATCH_CANCEL_EVENTS`,
    a `threading.Event` per running batch) - works for stopping a batch
    that's actually running in the current process; cannot stop one
    that's "running" only because the process that started it died
    without updating its status (same instance-restart gap as above) -
    but that exact case is also exactly what "Resume" (above) now
    recovers from, rather than leaving the batch stuck claiming to be
    "running" forever.
  - **"Who ran it"** comes from the `X-Goog-Authenticated-User-Email`
    header IAP sets on every forwarded request (`app.py`'s
    `_requester_email()`) - reads as `"unknown"` for local dev, where
    there's no IAP in front. This only works because IAP is already live
    (see the access-model notes below) - don't build a separate
    auth/identity mechanism for this.
  - Images use the exact same per-segment `gcs_cache_push` calls as the
    single-run sign checker (same `_process_one_candidate` code, just
    called concurrently) - the post-run "sync to GCS" step
    (`batch_evaluator._sync_images_to_gcs`) is a best-effort sweep/safety
    net, not a second caching mechanism.
  - `Dockerfile`'s `COPY` line must include `batch_evaluator.py` - same
    "don't forget the new module" mistake this file already warns about
    for `quality_metrics.py`/`bq_cache.py`.
  - **The launch form's cost/time estimator learns from real run
    history, not a fixed formula** - it started as a pure guessed-formula
    estimate (positions/segment × headings × sides), which turned out to
    be badly wrong in practice (a real 10-segment NC run took >60s
    against a ~12s guess). Fixed by instrumenting actual usage:
    `find_bad_speed_limit.py` has process-wide, thread-safe counters
    (`reset_api_call_counts`/`get_api_call_counts`/`_count_api_call`) at
    the two real billed-call sites - inside `_throttle_streetview_call()`
    (every real Street View request, metadata+image alike - cache hits
    never reach it) and inside `_get_ocr_data()` right before the actual
    Vision call (same cache-hit exclusion). `run_batch` resets them
    before its ThreadPoolExecutor starts, captures them (plus real
    wall-clock `elapsed_seconds`) into `status.json` - both at the end
    AND periodically during the run, so a page you're watching shows
    real numbers climbing, not just a final tally. Don't remove this
    instrumentation or route around it with a new counting mechanism -
    it's the single source of truth `run_history_stats()` learns from.
  - `batch_evaluator.run_history_stats()` aggregates every completed
    run's real `elapsed_seconds`/call-counts into per-segment rates,
    bucketed by (walk_segment, side_mode, headings_count), plus a pooled
    "overall" bucket (key `walk_segment: None`) for configs with no exact
    match. Passed to `evaluator.html` as `history_stats` (JSON embedded
    in the page); its JS estimator prefers an exact config match, falls
    back to the overall bucket, and only uses the original hardcoded
    formula guess when `history_stats` is empty (no runs completed yet).
    This means the estimate genuinely gets more accurate the more the
    page is used - don't "fix" an estimate that looks off without first
    checking whether it's actually using history yet (the estimator box
    always says which basis it used).
  - **Per-segment results carry `functional_class` plus the segment's
    OSM/HERE/inferred/observed-average/freeflow speed values**, not just
    segment_id/status - `batch_evaluator._row_context()` pulls these from
    `CandidateAttempt.row` (or the raw candidate row for an `error`
    result, which has no `attempt`) into each `status["results"]` entry.
    `batch_evaluator.breakdown_by_functional_class()` groups those same
    results by `functional_class` (segments checked/matched/no-sign/
    no-coverage/errors/match rate per class) - computed on the fly from
    `results`, not persisted separately, so it can't drift out of sync
    with the results list it's derived from. `evaluator_status.html`
    mirrors this exact grouping logic in JS (`render()`'s `fcBuckets`
    block) so the live-polling view matches the server-rendered initial
    one - if `_row_context`'s field set ever changes, update both the
    Jinja results-table columns AND that JS block together.
  - **Every result (single sign-checker run and each Evaluator segment)
    records when Google captured the Street View image it's based on**
    (`find_bad_speed_limit.ImageDetail.capture_date`, "YYYY-MM" - from the
    Street View *metadata* response's own `date` field, read off the same
    metadata call `streetview_coverage()` already makes before fetching
    images at a position - not a second billed request, and not something
    derivable from the image bytes themselves). `batch_evaluator._image_capture_date(attempt, match)`
    picks the matched image's date when there's a match, else the first
    image tried for that segment - used by both `_build_csv_row`
    (`streetview_capture_date` column) and the per-segment `status["results"]`
    entries (`evaluator_status.html`'s Results table, another Jinja/JS
    pair to keep in sync - see above). `result.html` shows it both for
    the winning match and per-image in the lightbox. Can be blank/"unknown"
    - Google doesn't always return a capture date.
  - **This same map pattern also lives on the single-run Sign Checker's
    result page** (`result.html`'s "Map" card, right above "Candidates
    tried") - every candidate tried, colored the same way (no `error`
    case there, since a single-run job either finishes with attempts or
    surfaces its error on the whole job). `app.py`'s `result_page()`
    builds a separate plain-dict `map_points_js` list rather than
    reusing `attempts_view` for this - `CandidateAttempt` is a
    dataclass, not JSON-serializable via Jinja's `|tojson` as-is.
  - **The status page's Map card** (`evaluator_status.html`, right after
    the main summary card) plots every checked segment at the position
    actually checked (`seg_summary["lat"/"lon"]`, added in `run_batch`'s
    main loop - `attempt.lat/lon` for match/no_sign_read/no_coverage, the
    candidate row's `centroid_lat/lon` for an `error` result since there's
    no `attempt` in that case), colored by status
    (match=`--ok`/no_sign_read=`--warn`/no_coverage=`--muted`/error=`--err`,
    read from the CSS vars at runtime rather than a third hardcoded copy).
    Uses Leaflet + OpenStreetMap tiles (same free, no-API-key pattern
    already used in `result.html`'s lightbox map), not Google Maps JS -
    deliberate, since this can plot up to 1000 markers and doesn't need
    Street View. Markers are cleared and fully redrawn on every poll (same
    2s cadence as the rest of the page); map bounds are auto-fit only
    once, the first time there's at least one point, so a later poll
    doesn't yank a user's manual pan/zoom back out. `renderMap()` is
    called both from the initial page load (server-rendered
    `status.results`, embedded as `initialResults`) and from `render()`'s
    poll path - a third Jinja/JS pair alongside the FC breakdown and
    results table that needs updating together if `seg_summary`'s shape
    changes.
  - **Two hard caps, both enforced server-side (never trust the HTML
    form's `min`/`max` alone - those are just UX hints)**:
    `batch_evaluator.MAX_SEGMENT_COUNT` (1000) clamps `segment_count` in
    `app.py`'s `evaluator_start()` (`max(1, min(MAX_SEGMENT_COUNT, ...))`,
    same pattern as the existing `concurrency` clamp); and
    `batch_evaluator.DAILY_COST_CAP_USD` ($600/user/UTC-day) is enforced
    in two places - `daily_spend_for_user(email)` sums every batch
    `email` started today's real `actual_streetview_calls`/
    `actual_vision_calls` (completed AND currently-running runs alike,
    since a running batch's status.json carries live counts too), at
    `STREETVIEW_RATE_PER_1000`/`VISION_RATE_PER_1000`. `evaluator_start()`
    checks it synchronously before even creating a `BatchConfig` (refuses
    with a plain error page if already at/over cap), and `run_batch()`
    checks it again right before writing its own first status (defense
    against two submissions racing past the app.py check) AND
    periodically during the run (every 10 segments - see the Resumable
    bullet above for why this cadence is now separate from status.json's
    own per-segment write) - the instant the *real* total for that
    user crosses the cap, it self-cancels (`cancel_event.set()`, distinct
    from a user-triggered Cancel via `status["hit_daily_cap"]`) rather
    than running to completion. This is a soft real-time stop, not an
    atomic one: workers already in flight when the cap is crossed still
    finish, so a single run can overshoot by up to
    `config.concurrency` segments' worth of cost - acceptable, same
    bound the Cancel button already has. Always computed from real
    measured usage, never an upfront estimate - the JS launch-form
    estimator (which now reads `STREETVIEW_RATE_PER_1000`/
    `VISION_RATE_PER_1000` from the template context instead of its own
    hardcoded copy, to avoid the two drifting apart) just warns if the
    estimate would exceed the user's remaining budget; it doesn't gate
    anything itself. `evaluator.html`'s launch page also shows the
    requester's spend-so-far-today next to the estimate.
- **Every confirmed sign detection, across all three sign-checking
  surfaces (Sign Checker, Evaluator, precision_sample.py), gets recorded
  into `calc_out.signs`** - "wherever a sign is detected now add that
  sign to a bq table" was explicit, including a specific column list
  (sign UUID, image bucket address, lat/lon, here_segment_id, detection/
  image datetime, sign_type, direction_of_travel, dimensions, height
  above ground, background color, shape, reading, units, raw text). All
  of it lives in the new `sign_registry.py` - **read its own module
  docstring first**, it documents exactly which columns are real
  (straight from the existing `Match`/`ImageDetail`/`SignReading`
  objects), which are a deliberate geometric derivation (direction of
  travel, from the matched image's own Street View capture heading - not
  a Gemini guess), which are honest best-effort visual estimates (color,
  shape, dimensions, height above ground - via one extra Gemini Vision
  call per DETECTION, never per candidate image tried, per explicit
  instruction: "do best effort but only on those signs already detected"),
  and the real caveat this table has no choice but to carry (`lat`/`lon`
  is the Street View CAMERA's position, not a triangulated sign location -
  confirmed nothing in this codebase ever computes the latter).
  `record_sign_detection()` is called from exactly one place -
  `find_bad_speed_limit._process_one_candidate()`'s own match-found
  block, the single code path all three surfaces already share (see the
  Evaluator's own "Built by extracting..." note above) - so none of the
  three callers needed their own copy of this wiring, just a `bq_client`
  parameter threaded through `_process_one_candidate()` and each of its
  three top-level callers (`run_pipeline`, `batch_evaluator._worker`/
  `run_batch`, `precision_sample._check_segment_for_sign`/
  `_process_sampled_segment`/`run_precision_sample`) - the same shared-
  client-not-one-per-call discipline this session already established
  for BigQuery (see precision_sample.py's own module docstring on the
  real macOS fork-safety crash that motivated it). Follows this app's own
  established "brand-new output table" convention - schema-autodetect-on-
  first-load via `client.load_table_from_json(rows, table_ref,
  job_config=bigquery.LoadJobConfig(autodetect=True, write_disposition=
  WRITE_APPEND, create_disposition=CREATE_IF_NEEDED,
  schema_update_options=[ALLOW_FIELD_ADDITION]))` - no DDL written or sent
  anywhere in this module, per this repo's standing rule that a table is
  never created by code Claude runs, only ever displayed for the user to
  deploy themselves (`CREATE_IF_NEEDED` here only ever fires the first
  time the USER's own deployed code actually runs against real data).
  Best-effort and never raises either failure mode (a Gemini
  classification failure, or the BigQuery write itself failing) - a
  sign-recording problem must never block or fail the real pipeline
  around it, same principle `gcs_cache_push` already established for
  image backup. `Dockerfile`'s `COPY` line needs `sign_registry.py` - same
  "don't forget the new module" mistake this file already warns about
  more than once elsewhere.
- **Adaptive step sizing (opt-in)** - `adaptive_walk.py` + `find_bad_speed_limit._process_one_candidate(adaptive_cfg=...)`
  (CLI `--adaptive-step`, `BatchConfig.adaptive_step`). Instead of a fixed
  `walk_segment_spacing_m`, one cached Gemini look (`LookAhead`: sign_ahead,
  sign_distance_m, clear_distance_m, on the forward-most image at each stop)
  picks the next stop: up to `max_step_m` (100) on a clearly empty road, an
  approach to `read_distance_m` (20) short of a distant sign, else
  `min_step_m` (10) - also the fallback whenever Gemini fails. Gemini only
  chooses positions; every fetched image is still OCR'd as before. Cached in
  `<image>.lookahead.json` like OCR. Uses the centerline bearing (no per-side
  bearing correction). Not yet in `precision_sample.py` or the web forms.
  Gemini calls are counted in `get_api_call_counts()["gemini"]` but not in
  the Evaluator's daily-cost-cap math.
- **BigQuery result tables are written in the background and are always resumable** (`bq_writer.py`) -
  `calc_out.signs` and `calc_tmp.precision_sample_results/observations` are appended via
  `bq_writer.submit()`, which spools the rows to `output/_bq_spool/<id>.json` (mirrored to GCS) and
  returns immediately; a background thread does the Gemini visual classification (signs only) and the
  load, then deletes the spool file only on success. Nothing in a pipeline ever waits on BigQuery.
  Each load uses the fixed job id `bqw_<id>`, so replaying a file that actually did load is a harmless
  409. `bq_writer.replay_pending()` re-queues leftovers at app start and at the start of each CLI
  `main()`. A failure is only a log line (`WARNING: background BigQuery write ...`).
- **Precision-sample web runs survive an instance restart** - `app.py` persists each job's record to
  `output/_precision_jobs/<job_id>/_job.json` (mirrored to GCS) on every update, and
  `precision_sample._write_checkpoint` mirrors `_checkpoint.json` to GCS too. `_get_precision_job` falls
  back to that durable copy; a record still saying "running" with no live thread is reported as
  `interrupted` (+ `resumable` when a checkpoint exists) instead of the old "Unknown or expired
  precision-sample job". `POST /speed-limits/precision-sample/<job_id>/resume` continues it under the same
  id via `run_precision_sample(resume_from=...)`; `quality.html` remembers the last job id in
  localStorage, re-attaches on page load, and shows a "Resume this run" button.
- **Real-money runs check GCS + BigQuery before spending, and pause if either goes away** (`preflight.py`) -
  `run_precision_sample` and `batch_evaluator.run_batch` call `preflight.preflight(project)` first (GCS
  probe object write/read/delete when `GCS_CACHE_BUCKET` is set; BigQuery dry-run `SELECT 1`; a one-row
  load into `calc_out._preflight_probe` and `calc_tmp._preflight_probe`, the only real test of write
  access) and refuse to start with every problem named. A `HealthMonitor` thread then re-checks GCS +
  BigQuery every 60s; 3 failures in a row stop new segments: precision raises `RunPaused` (job status
  `paused`, resumable from its checkpoint), the Evaluator self-cancels with `paused_reason` (Resume
  button). Not wired into the cheap single-run Sign Checker.
- **`calc_out.road_signs`** (precision_sample.py only) - one row per segment CHECKED for a sign (the sampled
  one, plus every neighbor traversed on Street View while walking for one): `here_segment_id`,
  `sign_found_on_id_in_dir_1` / `dir_1`, `sign_found_on_id_in_dir_2` / `dir_2` (sign ids are `calc_out.signs.sign_id`,
  null = checked, none found), `datetime_checked`, `origin` (`sampled` = the segment the run set out to
  check - a precision draw, an Evaluator/Sign Checker candidate; `traversed` = a neighbor only reached while
  walking for a sign), so a report can be built from already-analyzed segments alone. `dir_1` is the compass bearing (int) of the segment's digitized
  direction (HERE start->end), `dir_2` the opposite. A sign found directly on the sampled segment fills both slots; a
  walk result uses the report's own mapping (backward = approach in the digitized direction -> dir_1, forward ->
  dir_2), for the sampled segment AND for each traversed segment. The sign id comes from `Match.sign_id`, set by
  `sign_registry.record_sign_detection`. Written once per run through `bq_writer` with the other two precision
  tables (autodetect, background, resumable). The Evaluator and Sign Checker write it too, via
  `_process_one_candidate(record_road_sign=True)`: one row per segment checked (not for `no_coverage`/error),
  a sign found on the segment filling BOTH direction slots (detection can't attribute it to one direction), null
  otherwise. Those rows go through `bq_writer.submit_row()` - durable on disk immediately but loaded in
  batches (one load job per ~2 min per table, `COALESCE_WINDOW_S`) because a 1000-segment run would otherwise
  hit BigQuery's ~1500 load jobs/table/day; `bq_writer.flush()` (run_batch's `finally`, the Sign Checker's
  `_run_job`, the CLI `main`) sends the rest immediately. A coalesced batch's job id is a hash of its spool
  files, so replaying the same set is a harmless 409.
- **Precision-sample walk direction and continuation** (`precision_sample.py`) - the camera must look in the driving direction of the
  drivers a sign governs. Two-way road (`orientation_raw` BOTH or unknown): the backward chain (predecessors) looks along the
  digitized direction, the forward chain (successors) looks back toward the sampled segment (`bearing_offset_deg=180`, via
  `_travel_flips`). One-way FORWARD: both chains look along the digitized direction (approach / follow-up signs); one-way
  BACKWARD: both look against it. Within a traversed neighbor the backward chain visits positions nearest the sampled segment
  first (`walk_reverse`; not honored in adaptive mode). `calc_out.road_signs` slot: dir_1 when the chain looks along the
  digitized direction, else dir_2 (direction results carry `flip`; the sampled row takes the first sign per slot, backward
  preferred). Neighbor choice (`_pick_neighbor`) is a logical-continuation filter, not just a name match: must allow travel in the
  walk's sense, no ramp/frontage unless already on one, freeway stays controlled-access, and a different-named road must turn
  <= `MAX_TURN_DEG` (45) - otherwise the chain ENDS rather than drift onto an off-ramp/side street. Candidate geometry comes
  from one `fetch_candidates_by_ids` query per step and rides along as `_row`. The sampling WHERE clause deliberately keeps rows with
  a NULL OSM value (by design) - don't "fix" it.
- **Annotated sign frames** (`save_annotated_image` -> `sign_detected.jpg`) draw a THIN (3 px) red frame about 4x the sign's size AROUND it, never a
  tight thick box on it (that covered the digits that were read). Frames already saved by earlier runs keep their old box; new detections use the new one.
- **Precision results table: Sign and Map columns** - on a match, `_process_one_candidate` also saves
  `sign_snippet.jpg` (a tight crop of the sign from the ORIGINAL frame, `save_sign_snippet`) next to
  `sign_detected.jpg`. Observations carry display-only keys (`annotated_image`, `sign_heading`,
  `segment_geojson` = sampled segment, `matched_segment_geojson` = segment the sign was found on) that are NOT in
  `OBSERVATION_CSV_FIELDNAMES`, so they never reach the CSV/BigQuery. The status route adds
  `image_url`/`snippet_url` (`_with_sign_image_urls`, served by `images()`); `quality.html` shows the snippet as
  a thumbnail (falls back to the full frame for runs from before snippets existed) and an inline-SVG mini map
  (sampled segment blue, matched segment orange dashed, camera dot + heading line), each opening a modal with
  the full annotated frame or a Leaflet/OSM map. The map's dot is the Street View CAMERA position, not a
  surveyed sign location (same caveat as `calc_out.signs.lat/lon`).
- **Quality page: "Previous runs" and "Report from signs already analyzed"** - `GET /speed-limits/precision-sample/runs`
  (`_list_precision_runs`) lists every saved precision-sample run (local `_job.json` files plus the GCS mirror,
  newest first); "View results" re-renders it through the normal status route (the finished payload is in the
  persisted record), "Open / resume" covers interrupted/paused ones. `POST /speed-limits/analyzed-signs-report`
  (`road_signs_report.py`) builds the same precision/recall/RMSE tables and the Sign/Map observations table purely
  from `calc_out.road_signs` (latest check per segment, filtered by `origin` sampled/traversed/both) joined to
  `calc_out.signs` and the state's `_details` table - read-only SQL with implicit project refs, a dry-run cost
  shown first and the usual $10 confirmation (`needs_confirmation` -> resend with `confirmed`), zero imagery or
  Gemini spend. No "inferred overall" figures there on purpose: traversed segments and Evaluator candidates
  are not a random sample. Direction labels are `both` / `dir_1 (<bearing>°)` / `dir_2 (<bearing>°)`.
  `quality.html`'s `obsTableHtml(setKey, obs)` renders the observations table for both the precision results
  and this report (an Origin column appears when rows carry one).
- **"Calculate missing values" on a previous run** (`precision_recalc.py`, `POST /speed-limits/precision-sample/<job_id>/recalculate`)
  - a finished run saved before Recall/RMSE/snippets/geometry existed shows a button on its results view. It
  recomputes, with NO Street View/Vision/Gemini spend: stats + inferred recall/RMSE (pure arithmetic over the
  stored observations/population), sign snippets (re-found from the run's own cached frames, using each frame's
  cached `.ocr.json` - a frame without one is skipped, never sent to Vision), segment geometry (one read-only
  SELECT on the run's own `config.table`, dry-run cost checked first, usual $10 confirmation) and camera
  headings (best-effort SELECT on `calc_out.signs.image_gcs_path`). Runs in a background thread; the result is
  stored back into the durable job record and `results.json`; progress/outcome is `job["recalc"]`.
- **Metric tables mark direction and the best value** - `quality.html`'s `sourceStatsTableHtml(stats)` (precision results
  and the analyzed-signs report) and the inferred-overall table put "↑ higher is better" / "↓ lower is better" under each
  metric header (`dirHeader`) and a green dot + bold on the best value of each column (`bestSet`/`bestMark`; ties are
  all marked, n/a is ignored). Higher is better: precision, recall, within-tolerance; lower is better: RMSE and
  mean/median |error|. A new metric column needs an explicit mode there.
- **Precision section layout (quality.html)** - "Previous runs" lives INSIDE the precision-sample card (form -> "Or open a
  previous run" list -> results), not a separate card, so it's clear they're one workflow. The open run is highlighted
  in the list ("Showing"), and clicking that "Showing" link a second time closes the report (`viewPrecisionRun` toggles ->
  `closePrecisionReport`: hides the report, forgets the remembered job, un-highlights the row). There is deliberately no separate
  banner/Close button - the highlighted row is the indicator.
  The stats tables are titled "Sample of Disagreements" and "Inferred overall"; columns are "Precision (exact match)",
  "Recall (exact match)" and "Have Data" (was `n`: how many observations that source had a value for; larger, bold, green
  marker on the highest, ties all marked).
- **Coverage and the two view filters (precision report)** - `population_agreement_counts` (one query, same columns/bytes as before)
  now also returns `total_count` (all segments in state + functional class) and `osm_count`/`here_count`/`model_count` (segments each
  source has a value for). Both tables show "Have Data" as `count (pct)` in one cell: sample table = observations with a value / all sign observations; Inferred overall = segments with a value / total_count ("% coverage"). Above the
  tables: a "grey out sources with coverage below N %" input (greys the source's row in BOTH tables and makes it ineligible for
  the green best-value marker) and an "only roads where OSM, HERE and Model all have data" checkbox (keeps only observations with
  all three values; the sample table's stats and the inferred metrics are recomputed in JS - `jsSourceStats`/`jsInferredMetrics`,
  same definitions as `_source_stats`/`infer_overall_metrics`, checked identical against the Python on random data - and the
  observations list is filtered too). Old runs lack the counts: "Calculate missing values" fills them (`needs_population_counts`,
  one more read-only query; its dry run is part of `estimate_geometry_cost`). The summary line shows "sign observations" next to
  "segments with a sign" because a segment with a sign in each direction counts once per direction (that's why 6 segments can give 7 values).
- **Nationwide precision runs: state = `US`** (precision card and the analyzed-signs report; `US` isn't a USPS code so it can't clash,
  and already passes `STATE_RE`). `table_name("US", ...)` is the nationwide `speed_limits_US_<Y>_<M>_details`. SQL uses
  `(@state = 'US' OR state = @state)` in the sampling frame, the population/coverage count and the report. The sample is drawn across
  the whole country weighted by segment length, so states with more disagreeing road dominate - it is NOT stratified by state. Each
  sampled segment is walked in ITS OWN state's topology (`_segment_state`; `maps.road_segments_<ST>`), the result row's `state` is the
  segment's state, and a chain ends at a state border. By-id detail lookups (~10 GB each on the nationwide table, ~0.24 GB on a state
  table) go to the segment's state table when it exists (`_lookup_table_for_segment`, existence checked once per state via free table
  metadata), else the nationwide one. Population counts for US cost the same bytes as a single state (the whole table is scanned either way).
- **Sampling methods (precision card "Sampling method")** - `SAMPLING_METHODS` in `precision_sample.py`: A = weighted by segment length
  (Efraimidis-Spirakis key `LN(RAND())/length`), B = unweighted (`LN(RAND())`); 1 = all states pooled, 2 = equal draws per state (only
  differs from 1 for a `US` run: rank each state's eligible segments by the key, take rank 1 of every state in random state order, then
  rank 2, ... up to the sample size, so a state with few eligible segments just gives what it has). `_sampling_sql` builds it (the per-state
  form picks ids first, then reads full rows for just those). Stored as `config["sampling_method"]`; a resumed run uses the checkpoint's
  (old checkpoints without one = A1). The "Inferred overall" population fractions are segment COUNTS regardless of method, so they match
  a B1 sample exactly and are only an approximation for A (length-weighted) and 2 (state-balanced) samples.
- **RMSE pressure gauges at the top of the Quality page** (`rmse_gauges.py`, card `#rmse-card` in `quality.html`) - SVG dials (OSM / HERE /
  Model; 240-degree sweep, needle, green 0-5 / yellow 5-10 / red 10-20 mph, `ZONES`/`GAUGE_MAX_MPH`) of each source's INFERRED OVERALL RMSE,
  never the raw sample RMSE: the precision samples are drawn only from disagreeing segments (and weighted/balanced per the sampling method), so
  their plain RMSE is biased by the selection; the inferred figure scales a run's sample MSE by its domain's disagree share (`sqrt(d * MSE)`, agreeing
  segments = 0 error). The "How runs are combined" select only picks how several runs' inferred figures are merged: `precision_inferred` (default,
  weighted by observations), `precision_inferred_latest` (newest run per table/state/class), `precision_inferred_equal` (each run equal). Runs
  without a saved domain split can't be inferred and are skipped (count shown). Biased sample-only and non-random "analyzed signs" variants were
  removed on purpose. Free: reads saved run files only (no BigQuery). Values are cached per method in `output/_rmse_gauges/gauges.json` (GCS-mirrored via gcs_cache_push/pull) so a restart shows
  them instantly; `GET /speed-limits/rmse-gauges?method=` only reads that cache; `POST /speed-limits/rmse-gauges/recalculate` ("Update") recomputes one
  method in a background thread (`_run_rmse_job`, status in `RMSE_JOB`); a method with no cache auto-calculates on first view. `Dockerfile`'s COPY line needs `rmse_gauges.py`.
  Coverage needs each run's domain counts; runs saved before they existed get them looked up ONCE by "Update" (`domains_missing_counts` /
  `fetch_domain_counts`: the run's own read-only population COUNT, ~1 GB per state/class, free dry run first, refuses above $10) and remembered under
  `domain_counts` in the gauges cache. HERE and OSM dials are drawn slightly greyed as a reference for the Model (`REF_STYLE`), and a source under
  the coverage threshold much more (`LOW_STYLE`); the small dials stack exactly as tall as the Model dial so the group lines up.
  Dial sizes come from the card's width (`sizeDials`, re-run on resize) so the RMSE and Coverage groups stay side by side down to ~900 px and wrap
  under each other only below that; every small row has the same fixed width (dial column + fixed text column), so the dials of both groups sit at
  identical positions and the red "below 80%" text never shifts them.
  Layout: a left cluster of RMSE dials (big Model dial; HERE above OSM to its right, each half the Model dial's height) and a matching right
  cluster of COVERAGE dials (0-100 %, higher is better so red < 80 / yellow 80-95 / green > 95, `COVERAGE_ZONES`/`COVERAGE_MIN_PCT`). Coverage per
  entry source = `coverage`/`have`/`of`: segments with a value / all segments, summed over each distinct (table, state, functional class)
  domain once (newest run, so repeats don't double count; runs saved before the counts existed are skipped). A source under 80 % coverage gets its RMSE dial greyed
  and its coverage figures turn red ("below 80%"; the coverage dial itself stays faded like HERE's, no box). Saved results from before this lack coverage until "Update" is pressed.
- **Quality page "Maps" card** (`run_maps.py`, `#maps-card`; nothing loads until a tab is clicked). (1) "Samples of a run": every sign observation of one
  saved precision run or of all runs together (`GET /speed-limits/run-map-data?run=<id>|all`), one dot per observation at the Street View camera that
  saw the sign (fallback: the segment centre), coloured by which source was CLOSEST to the real limit (`closest_sources`: smallest |value - sign|; two
  or more equal = "tie"; none = grey; thick white ring = the closest was exact); popup shows the three values with their differences, the street, the
  sign snippet and a Street View link. (2) "Inferred RMSE per state" (`GET /speed-limits/rmse-state-map?source=osm|here|model`): the INFERRED overall RMSE
  of the chosen source per state, never the raw sample RMSE (`rmse_by_state`: a single-state run scales its sample MSE by that state's own disagree
  share; a nationwide `US` run is split by each sampled segment's state - taken from the run's `results[].state` - and scaled by THAT state's share, which needs
  per-state agree/disagree counts: one read-only GROUP BY per (table, functional class), dry-run priced, refused above $10, cached in
  `output/_rmse_gauges/state_populations.json`). States with fewer observations than the page's "min. observations per state" are grey. State outlines come
  from `bigquery-public-data.geo_us_boundaries.states` (simplified, ~20 MB scan) once, then cached in `output/_rmse_gauges/us_states.geojson`
  (`GET /speed-limits/us-states.geojson`). `Dockerfile`'s COPY line needs `run_maps.py`. Leaflet/OSM tiles, like the other maps.
- The hub's model catalog (`HUB_MODELS` in `app.py`) is a curated list of
  MooveAI's model products (Speed Limits, Lanes, Construction Zones,
  Accident Prediction, Accident Detection), not BigQuery ML models -
  there are currently zero actual BQML models in this project. Only
  "Speed Limits" has a built tool; the rest are intentional placeholders.
- Nationwide speed-limit data lives in
  `calc_out.speed_limits_US_<YEAR>_<MONTH>_details` (confirmed to exist
  for 2026-08, same schema as the per-state `_details` tables). Confirmed
  column names differ from casual naming: it's `speed_AVG_mph` (not
  `speed_avg`) and `freeflow_mph` (not `freeflow_speed_avg`); `state` and
  `functional_class` are real columns, usable directly for filtering.
  There's also an `archimedes_api` dataset with `speed_limits_infer(_details)`
  views over `calc_out.speed_limits_US_latest` - those don't select
  `speed_limit_here_mph`/`freeflow_mph`, which the Quality page needs, so
  it queries the dated `_details` table directly instead.
- The Quality page's "Table" dropdown (`quality_metrics.list_evaluable_tables`,
  driven by `TABLE_SOURCES`) lists live tables/views across BOTH
  `calc_out` (matching `speed_limits_US*`) and `archimedes_api` (matching
  `speed_limits_infer*`) via `INFORMATION_SCHEMA.TABLES` per dataset -
  don't hardcode the table list, don't drop either dataset, and don't
  assume a fixed set of year/months exist. Confirmed live as of
  2026-09-18: `calc_out.speed_limits_US_2026_02`,
  `calc_out.speed_limits_US_2026_08`,
  `calc_out.speed_limits_US_2026_08_details`,
  `calc_out.speed_limits_US_latest`, `archimedes_api.speed_limits_infer`,
  `archimedes_api.speed_limits_infer_details` (the latter two are VIEWs
  over `calc_out.speed_limits_US_latest`, not base tables). Only
  `calc_out`'s `_details` variant has all six metrics' columns
  (`speed_limit_infer_mph_corrected`, `speed_limit_osm_mph`,
  `speed_limit_here_mph`, `speed_AVG_mph`, `freeflow_mph`) - every other
  option, `archimedes_api`'s two views included, is missing at least
  `speed_limit_here_mph`/`freeflow_mph` (and `_2026_02` is also missing
  `speed_limit_infer_mph_corrected`). Selecting one of those in the
  dropdown does NOT surface a raw BigQuery "Unrecognized name" error
  anymore - `quality_metrics.list_table_columns`/`missing_columns_report`
  check the selected table's actual columns (against every
  `QUALITY_METRICS` entry's `required_columns`, plus `infer_field` where
  used) synchronously, before starting the async metrics job, and
  `speed_limits_quality()` in app.py renders that as a friendly, amber
  `.badge.warn` explanation (`quality.html`'s `warning` branch) naming the
  missing column(s), the affected metric(s), and instructing the user to
  pick a different table - no query is even attempted in that case. Keep
  this in sync if a metric's SQL or `required_columns` changes: a metric
  referencing a new column without updating `required_columns` would let
  a bad table slip past this check and hit BigQuery's own error again. The
  dropdown's option value is `"<dataset>.<table>"` since the two sources
  span different datasets - `QualityFilters.dataset` is no longer
  hardcoded to `DEFAULT_DATASET` for this page, it comes from the selected
  option.
- The "inferred speed limit" column (`QualityFilters.infer_field`, what
  all four diff_* metrics compare against) also varies by table, same as
  the table list itself - don't hardcode
  `speed_limit_infer_mph_corrected`. Confirmed live as of 2026-09-23:
  `speed_limits_US_2026_02` has `speed_limit_infer_mph`/`_new2`/`_new3`
  but NOT `_corrected`; `speed_limits_US_2026_08`(`_details`) has
  `speed_limit_infer_mph`/`_corrected` but not `_new2`/`_new3`;
  `speed_limits_US_latest` has `_corrected`/`_new2`/`_new3` but not the
  bare `speed_limit_infer_mph`. `quality_metrics.list_infer_fields`
  discovers this live per selected table
  (`INFORMATION_SCHEMA.COLUMNS`, `column_name LIKE 'speed_limit_infer%'`)
  - the Quality page's "Inferred field being evaluated" dropdown reflects
  whatever the current table actually has, defaulting to
  `DEFAULT_INFER_FIELD` ("...mph_corrected") only when present.
- **Speed-Limits Quality is fully async now, not synchronous-at-page-load**:
  the page shell (filters, table/field dropdowns) renders immediately;
  the aggregate query (and breakdown query) run in a background thread
  (`app.py`'s `QUALITY_JOBS`, mirroring the sign checker's own `JOBS`
  pattern) with the browser polling `/speed-limits/status/<job_id>` then
  fetching `/speed-limits/fragment/<job_id>` once done - no full page
  reload. This was a direct fix for the page taking several seconds to
  load: don't revert to computing `fetch_quality_metrics`/breakdown
  synchronously inside the `speed_limits_quality()` route itself.
- **Every BigQuery call this page makes is cached** via `bq_cache.py`
  (`cache_key`/`cached_query`, disk + GCS, same mechanism
  `find_bad_speed_limit.py`'s `gcs_cache_pull`/`gcs_cache_push` already
  provide) - `fetch_quality_metrics` keys on the selected table's own
  `bigquery.Client.get_table(...).modified` timestamp (so a request only
  re-queries BigQuery once the table it reads has actually changed, not
  on every page load), while `list_evaluable_tables`/`list_infer_fields`
  use a flat 5-minute TTL (`SCHEMA_CACHE_TTL_SECONDS`) since there's no
  single "modified" signal for a schema-shaped listing. `bq_cache.py` is
  a new module `Dockerfile`'s `COPY` line must include - don't forget it
  the way `quality_metrics.py` itself was once nearly forgotten there.

- **Custom test** (the Speed-Limits Quality page's "Custom test" card,
  plus the same textbox on the Evaluator's and Sign Checker's launch
  forms) - lets a user write their own comparison instead of picking
  from the six built-in `QUALITY_METRICS`, either a direct expression or
  plain English translated by Gemini, and actually run Street View
  verification against whatever it selects. All of it lives in the new
  `custom_metrics.py`, built around one non-negotiable invariant:
  **never let user-controlled text reach a BigQuery query string
  directly, LLM-translated or not.** `validate_custom_expression()` is a
  hand-rolled tokenizer + recursive-descent parser (not regex, not an
  external SQL parser) over a narrow grammar (comparisons/AND/OR/NOT;
  +-*/ and `ABS()`/`ROUND()`) against a fixed allowlist of columns
  (`COLUMN_TYPES` - deliberately excludes string/metadata columns). The
  final SQL is re-serialized from the validated parse tree, never a
  slice of the original input - that re-serialization, not the grammar
  restriction alone, is what actually prevents injection (a grammar
  check on the input text with the input text itself then used as the
  query would still be exploitable). `resolve_custom_criterion()` is the
  entry point every caller should use: it tries `validate_custom_expression()`
  on the raw text first, and only if that fails calls
  `classify_custom_test_text()` (Gemini, structured output) and then runs
  *its* output back through the exact same `validate_custom_expression()`
  before using it. Gemini's output is never trusted directly; it's just
  another candidate string for the same validator raw user text goes
  through. Every endpoint (`app.py`'s `/speed-limits/custom-test(/sample)`,
  `evaluator_start()`, `run()`) re-derives the validated SQL from the
  original free-text input on every request - none of them accept an
  already-validated SQL string from the client, since that would let a
  client skip validation entirely by just claiming its SQL is already
  safe. `speed_limit_here_mph` gets the same `ROUND()` special-case here
  as everywhere else in this app (see above) - `_parse_column` rewrites
  any reference to it into `ROUND(speed_limit_here_mph)` automatically,
  so a custom test can't reintroduce the km/h-conversion noise the rest
  of the app already fixed. The parser has an explicit `_MAX_NESTING_DEPTH`
  guard (40) at every self-recursion point, not just BigQuery's own
  length/complexity limits - confirmed a deeply-nested-parens input
  (`'(' * 200 + '1=1' + ')' * 200`, well under the 500-char length cap)
  raises Python's own `RecursionError` without it. `find_bad_speed_limit.py`
  (`build_candidates_query`/`fetch_candidates`/`run_pipeline`),
  `batch_evaluator.BatchConfig`, and `quality_metrics.py` (new
  `build_custom_metric_query`/`build_custom_sample_query` and their
  `fetch_*` wrappers) all take an already-validated `custom_criterion_sql`
  parameter, documented at each call site as "must already be the output
  of `custom_metrics.validate_custom_expression()`" - never re-derive it
  from raw text partway down the call stack, and never widen any of
  these to accept a caller-supplied SQL string that skipped validation.
  `requirements.txt` needs `pydantic` and `google-genai` for this - a
  hard import in `custom_metrics.py`'s `classify_custom_test_text()` -
  actually a *lazy* import inside that one function, not a module-level
  one, so a broken/missing `google-genai` install only breaks the LLM
  fallback path, not the whole app - direct expressions keep working
  even then. Tested against `google-genai` 2.25.0 (the `Client(vertexai=
  True, project=, location=)`, `GenerateContentConfig(response_schema=,
  thinking_config=)`, and `.parsed` mechanics all confirmed by installing
  it and reading its actual source/introspecting it live, not recalled
  from training - this SDK is young enough, and this environment's
  training-cutoff-to-now gap large enough, that guessing its API shape
  from memory alone would have been a real risk); `requirements.txt`
  pins only a loose `>=1.0.0` floor like this app's other dependencies,
  so a future install may resolve a newer release - re-verify the same
  three mechanics against release notes if `classify_custom_test_text()`
  ever starts behaving differently after a dependency bump.
  `Dockerfile`'s `COPY` line needs `custom_metrics.py` - same "don't
  forget the new module" mistake this file already warns
  about twice above.
  - **Authenticates via Vertex AI + Application Default Credentials, not
    an API key.** This was a deliberate pivot from an earlier Anthropic
    (Claude) API-key-based implementation: the key had to live in Secret
    Manager with its own `secretmanager.secretAccessor` grant, and this
    project's IAM is Terraform-owned with `deploy.sh` always run with
    `SKIP_IAM_GRANTS=1` (see below) - a *brand-new* secret's accessor
    grant isn't something Terraform already knows to make, so the first
    real deploy attempt with it silently kept the old revision (no
    working key) instead of erroring loudly, which is what actually
    prompted the switch ("this is too complex"). Vertex AI Gemini needs
    no secret at all: `custom_metrics.classify_custom_test_text()`
    constructs `google.genai.Client(vertexai=True, project=project,
    location=_GEMINI_LOCATION)` and authenticates as whatever identity
    Application Default Credentials resolves to - the same mechanism
    this app's BigQuery/GCS/Vision calls already use. Locally that's
    `gcloud auth application-default login`; on Cloud Run it's the
    runtime service account, which needs exactly one additional grant,
    `roles/aiplatform.user` on the project (see `deploy.sh`) - a single
    project-level IAM role, not a secret-plus-accessor combination to
    keep in sync. `project` is threaded through from `app.py` as
    `DEFAULT_PROJECT` (the same constant `list_evaluable_tables()` etc.
    already use) - not read from an env var, matching how this module
    always took its GCP config as an explicit parameter rather than
    reaching into `os.environ` itself. `_GEMINI_LOCATION` ("us-central1")
    and `_GEMINI_MODEL` ("gemini-2.5-flash") are module constants in
    `custom_metrics.py`, not configurable via env var - flash, not pro,
    was chosen deliberately: this is a narrow classification/translation
    task (pick one of 3 `kind`s, translate into a tiny fixed grammar, or
    answer from a short fixed background text), not something needing
    Pro-tier reasoning, and flash is cheaper and supports fully disabling
    thinking (`thinking_config=types.ThinkingConfig(thinking_budget=0)`) -
    Pro cannot disable thinking entirely, which risks the visible-JSON
    output budget being silently eaten by invisible thinking tokens on a
    task that doesn't benefit from thinking at all. If Gemini's model
    lineup has moved on by the time this is touched again, check Google's
    current model-lifecycle docs before bumping `_GEMINI_MODEL` blindly -
    model IDs churn faster than this comment will stay accurate.
    Structured output goes through `response_mime_type="application/json"`
    + `response_schema=_ClassifiedResponse` (the same pydantic model as
    before) and comes back as `response.parsed` - **but google-genai
    leaves `.parsed` silently `None` on a validation/JSON-decode failure
    instead of raising**, unlike the old Anthropic SDK's `.parsed_output`;
    `classify_custom_test_text()` explicitly checks for `None` and raises
    a clear `RuntimeError` (distinguishing a `MAX_TOKENS` finish reason
    from a generic bad-output case) - don't remove that check on the
    assumption `.parsed` is always populated when a schema is given, it
    isn't. **This actually happened in production** - a real "give me an
    example query to test" request hit `MAX_TOKENS` at the original
    `max_output_tokens=2048`, surfaced correctly as exactly that clear
    error rather than a silent failure, which is how it got caught and
    fixed instead of just failing quietly. The cause wasn't thinking
    tokens eating the budget (`thinking_budget=0` is documented as fully
    disabling thinking, not just discouraging it, and the error message
    itself named the output budget, not thinking, as what was
    exhausted) - it was the visible JSON output itself coming out longer
    than 2048 tokens for that prompt, despite the system prompts asking
    for "1-4 sentences"/"one-sentence" answers; LLMs don't always obey a
    brevity instruction as strictly as a hard token ceiling would.
    `gemini_client.call_structured()`'s `max_output_tokens` default is
    `8192` now (was `2048`) - a pure safety-margin increase (Vertex AI
    bills actual tokens generated, not the ceiling, so raising this has
    no cost unless a response genuinely needs it) shared by all three
    callers (`classify_custom_test_text()`, `bq_sql_console.suggest_sql_fix()`,
    `answer_with_drive_context()`) since they all construct a
    `GenerateContentConfig` through this one helper. If `MAX_TOKENS`
    shows up again after this, that's a sign the root cause is
    verbosity, not budget size - tighten the prompts' length
    instructions rather than keep raising the ceiling as an everything
    fix. Errors are `google.genai.errors.APIError` (its `ClientError`/
    `ServerError` subclasses cover all 4xx/5xx - there's no separate
    typed auth/rate-limit exception the way the old Anthropic SDK had,
    so rate-limiting is instead detected by checking `e.code == 429`) and
    `google.auth.exceptions.DefaultCredentialsError`/`RefreshError` for
    missing/invalid ADC - confirmed by actually running a Vertex AI call
    with no ADC configured (this sandbox has none) and observing exactly
    `DefaultCredentialsError`, the same exception this app's other
    Google-Cloud call sites already catch for the identical reason.
  - **The box also answers general questions about Moove/Archimedes**
    ("what is Moove?", "what does the Evaluator's cost cap mean?") -
    a third response kind alongside "ran a comparison". This is a
    genuinely different code path from expression translation, not a
    relaxation of the SQL-safety grammar: `custom_metrics.classify_custom_test_text()`
    asks Gemini to pick one of `kind="expression"` (translate, same as
    before), `kind="answer"` (answer directly from the fixed
    `_MOOVE_BACKGROUND`/`_ARCHIMEDES_BACKGROUND` text in that module -
    sourced from Moove's own "Turing Technical Overview" doc and this
    repo's own README/CLAUDE.md, not invented), or `kind="unsupported"`.
    `resolve_custom_criterion()` (the one entry point) returns a
    `CustomTestResult` with that `kind` - an `"answer"` is plain text and
    **is never passed through `validate_custom_expression()` or spliced
    into any query**; only a `kind="expression"` result's SQL is (and
    still goes through the exact same validator raw text does, same as
    always). `resolve_custom_criterion_as_expression()` wraps this for
    the Evaluator/Sign Checker's own Custom test box, which has no
    "answer" concept (nothing to select Street View candidates with for
    a plain question) - it raises a clear `ExpressionError` pointing the
    user at the Quality page's box instead if `text` classifies as a
    question there. The two Quality-page routes
    (`/speed-limits/custom-test(/sample)`) both return `{"kind": "answer",
    "answer": ...}` (no BigQuery call at all) or `{"kind": "expression",
    ...}` (the pre-existing shape, unchanged) - `quality.html`'s JS
    branches on `data.kind` to show a distinct teal `.answer-block` for a
    question vs. the match-count/SQL/map controls for a comparison.
    Keep the background text factual and short if it's ever updated - it
    goes verbatim into the system prompt Gemini answers from.
  - **An `"answer"` gets a second, optional enrichment pass grounded in
    live Google Drive search**, not just the fixed background text above.
    ("use all the information in my GDrive to answer questions about
    Archimedes" - and, once a first look showed the relevant Drive
    folders are large multi-level trees (not a handful of docs) and a
    narrower "fold a few specific docs into the fixed background text"
    alternative was offered, explicitly: "I actually want everything -
    build real search, not a static blob".) **Read `drive_search.py`'s
    own module docstring first** - the scope boundary it describes (not
    a hardcoded folder-ID list, not a recursive tree walk) is a
    deliberate design decision, not an oversight. Shape of the flow:
    `classify_custom_test_text()` (above) still runs first and produces
    a usable `kind="answer"` from the fixed background text alone, same
    as before - `resolve_custom_criterion()` then tries to do *better*,
    calling `drive_search.search_drive(text)` and, if it finds anything,
    a second Gemini call (`custom_metrics.answer_with_drive_context()`,
    through the same shared `gemini_client.py` helper) that prefers the
    Drive excerpts over the generic background text when they're
    specific and relevant. **Every failure mode falls back to the
    already-produced background-text answer, never fails the whole
    request**: no Drive results, `DriveNotConfigured` (ADC/scope/API
    issue), or the follow-up Gemini call itself failing all just keep
    the original answer - Drive grounding is strictly an enrichment,
    confirmed by `test_drive_grounded_answer.py`'s CASE 2-4 pattern of
    "the fallback path still returns 200, not an error".
    - **Scope is "whatever the service account can see," not a
      hardcoded list of 3 folders.** Drive's own full-text search
      (`files.list(q="fullText contains '...'")`) already only returns
      files the calling identity has access to - so once the service
      account (`speed-limit-check-runner@...`) is shared as a Viewer on
      a folder (Data Science/Development/Product, as of this writing -
      a one-time manual step in Drive's own UI, since Drive sharing is
      a Workspace permission, not a GCP IAM role `deploy.sh` can grant),
      everything under it becomes searchable automatically, no code
      change needed - and the same is true if it's ever shared on
      *more* folders later. Don't "fix" this by hardcoding the 3 current
      folder IDs into a query filter; that would silently stop tracking
      reality the moment sharing changes.
    - **Text extraction is real, by file type, not Drive's search-result
      snippet alone** - Google-native Docs/Slides/Sheets go through
      Drive's own `files.export(mimeType="text/plain")` (no parsing
      library needed, Drive converts server-side); uploaded `.docx`/
      `.pptx` are downloaded (`files.get_media` +
      `MediaIoBaseDownload`) and parsed with `python-docx`/`python-pptx`
      - added specifically because a real look at the "Archimedes"
      subfolder under Data Science found exactly these two formats
      (3 `.pptx` plan decks + 1 `.docx` platform plan, zero
      Google-native files) - supporting only native export would have
      extracted nothing from the single most relevant folder. **PDFs
      are a known, documented gap, not a silent one** - `_fetch_snippet()`
      just returns an empty string for a PDF today (the file's
      title/link still show up as a result, just with no body text fed
      to Gemini); add a PDF text-extraction library there if that turns
      out to matter rather than reaching for it preemptively.
    - **Sources are shown, not just used** - `search_drive()`'s results
      (title + `webViewLink`) are threaded all the way through
      (`CustomTestResult.sources` -> both `/speed-limits/custom-test(/sample)`
      JSON responses' `"sources"` field -> `_ask_archimedes.html`'s
      `#custom-test-answer-sources`, rendered as clickable links under
      the answer) specifically so a reader can verify/open the actual
      doc an answer came from, not just trust a possibly-stale summary.
      `sources` is `None`/absent whenever Drive grounding didn't
      actually change anything (no results, or any fallback case above)
      - don't show a "Sources:" line for the plain background-text
      answer, that would misattribute it.
    - `requirements.txt` needs `google-api-python-client` (the Drive v3
      client), `python-docx`, and `python-pptx` for this - verified
      against the actually-installed versions (2.x discovery client,
      python-docx 1.x, python-pptx 1.0.2) by round-tripping real
      in-memory `.docx`/`.pptx` files through the extraction functions,
      not assumed from memory, same discipline this file already
      documents for `google-genai`. `Dockerfile`'s `COPY` line needs
      `drive_search.py` - same "don't forget the new module" mistake
      this file already warns about more than once above. `deploy.sh`
      enables `drive.googleapis.com` but - deliberately - grants no new
      IAM role for it, since there isn't one to grant; see that script's
      own header comment for the one manual Drive-sharing step this
      still needs.
  - **A fourth `kind="example"` lets someone ask for a sample
    comparison instead of typing their own** ("give me an example of a
    query and feed that into the textbox as a template to start with" was
    explicit) - typing "give me an example"/"show me a sample
    query"/"I don't know what to type" classifies as `kind="example"`,
    not `kind="unsupported"`. Gemini puts a realistic example in
    `_ClassifiedResponse.example` (same column/operator rules as
    `kind="expression"`, and told to vary which columns it picks across
    requests rather than defaulting to the same one every time) plus a
    one-sentence `explanation`. `resolve_custom_criterion()` still runs
    that example through `validate_custom_expression()` as a sanity check
    before trusting it - **but, unlike `kind="expression"`, returns the
    original example text, not the re-serialized SQL** (`CustomTestResult.example`,
    a new field alongside `.answer`) - the point is to show the user
    something that reads like what they'd type themselves and can edit,
    not parenthesized validator output; the validation call is purely a
    "don't show Gemini's mistake" check, never executed either way. An
    `"example"` is exactly as inert as an `"answer"`: **never passed
    through to BigQuery, never auto-run** - `_ask_archimedes.html`'s JS
    only ever *populates the text box* with it (`textEl.value =
    data.example`, then focuses the box with the cursor at the end) so
    the user still has to hit Run/Enter themselves, going through the
    exact same validation a hand-typed comparison would.
    `resolve_custom_criterion_as_expression()` (the Evaluator/Sign
    Checker's box) rejects `kind="example"` the same way it already
    rejects `kind="answer"` - a clear redirect message, since there's
    nothing to select Street View candidates with for an example
    request either.
  - **The box runs on Enter, not just the "Run" button click** ("make it
    respond to <CR> (execute)" was explicit) - a `keydown` listener on
    `#custom-test-text` in `_ask_archimedes.html` calls the same
    `runCustomTest()` on a plain Enter (`e.preventDefault()` first, so it
    doesn't also insert a newline), while Shift+Enter still inserts one -
    the same convention chat-style text boxes use, chosen because a
    multi-line plain-English question or comparison is plausible here,
    unlike a typical single-line search box.
  - **When Vertex AI credentials aren't configured, `resolve_custom_criterion()`'s
    error message leads with that reason, not the raw grammar-parse
    error.** A real user typed a plain-English question ("what is the
    current model in production?") with no LLM available in that
    deployment (originally: no `ANTHROPIC_API_KEY`; the same principle
    carries over to Vertex AI ADC now), and got "Unrecognized character
    '?' at position 39 - only column names, numbers, ..." as the
    headline, with the actually-useful "not configured" reason buried in
    a trailing parenthetical - read as a confusing parser bug rather than
    the simple, fixable config gap it was. `classify_custom_test_text()`
    raises a dedicated `_CredentialsNotConfigured` (a `RuntimeError`
    subclass) specifically for the ADC-missing case, and
    `resolve_custom_criterion()` catches that separately from a generic
    `RuntimeError` so it can lead with the actionable reason - "Natural-
    language translation and general Q&A aren't available here -
    Vertex AI credentials aren't configured here. (If you meant a direct
    comparison: ...)" - with the direct-parse detail demoted to that
    trailing parenthetical, still there for the minority case of someone
    who actually typed a near-valid expression, just not the first thing
    they read. Don't collapse `_CredentialsNotConfigured` back into a
    plain `RuntimeError` without re-reading the bug report in this file's
    git history first - that's what the distinction is *for*.

- **The Custom test box also runs real SQL - a SEPARATE module
  (`bq_sql_console.py`), a SEPARATE trust model, never the narrow-grammar
  path.** ("check if this is a SQL query and do what's needed with it...
  check if it is malformed and advise on how to fix it given tables and
  their schemas in BQ and the procedures that one can run (CALL) in BQ",
  plus "always estimate the amount of GBs and money that a BQ query will
  take... if the estimate passes $10, ask the user for permission again"
  - both explicit.) **Read `bq_sql_console.py`'s own module docstring
  before touching this** - it exists specifically to keep this feature's
  trust model from being confused with `custom_metrics.py`'s: that module
  protects against untrusted/ambiguous text becoming SQL the person
  didn't intend (re-serialized from a validated parse tree, never the
  original text); this one is for someone who has explicitly written
  real SQL they intend to run themselves, where the open questions are
  authorization and cost, not injection. Never route narrow-comparison
  text through this module, and never loosen `custom_metrics.py`'s own
  grammar on the theory that "well, we run real SQL elsewhere now" - the
  two are deliberately different code paths for a reason.
  - **Routing**: `app.py`'s `_sql_console_response(text)` runs BEFORE
    `_validate_quality_custom_text()` on both `/speed-limits/custom-test`
    routes (the sample/map endpoint never needed it - see below) -
    `bq_sql_console.sql_statement_kind(text)` is a plain "what's the
    first keyword" check (SELECT/WITH -> "select", CALL -> "call", else
    `None`), not a parser, and deliberately not a safety boundary (see
    the module docstring) - it only decides which of the two completely
    different downstream paths handles this text. This has to run first:
    a real `SELECT ... FROM ...` would otherwise reach
    `validate_custom_expression()` and fail with a confusing "Unknown
    column 'SELECT'" instead of ever reaching the SQL console.
    `/speed-limits/custom-test/sample` (the "show on a map" button)
    deliberately does NOT get this routing - that button only ever
    appears for `kind="expression"` results (never for `sql_results`/
    `sql_cost_estimate`/`sql_error`), so raw SQL text can never reach it
    through the normal UI flow; a raw `curl` POST of SQL text to that
    endpoint still degrades harmlessly through the old comparison/Gemini
    path (fails clearly, doesn't crash) since there's no sensible "plot
    an arbitrary result set on a segment map" behavior to build for it.
  - **Cost estimate before every execution, via a free BigQuery dry run**
    (`bq_sql_console.estimate_query_cost()` - `bigquery.QueryJobConfig(
    dry_run=True, use_query_cache=False)`, which validates the SQL and
    reports `total_bytes_processed` without running or billing anything).
    `BQ_ON_DEMAND_PRICE_PER_TIB_USD = 6.25` is BigQuery's on-demand price
    at the time this was written, hardcoded since this app makes no live
    pricing-API call to keep it honest automatically - re-verify against
    the real BigQuery pricing page before trusting it if it's been a
    while, same caution this file already gives `BQ_ON_DEMAND_PRICE_PER_TIB_USD`'s
    own comment. Above `COST_CONFIRMATION_THRESHOLD_USD` (10.0, the
    user's own number), `run_sql_console()` returns `kind="cost_estimate"`
    (gb/cost_usd, no query run yet) instead of executing - the frontend
    (`_ask_archimedes.html`) shows it as a `.badge.warn` with a "Yes, run
    it" button that resubmits the *same* text with a `confirmed=1` form
    field; `app.py`'s `_sql_console_response()` reads that into
    `run_sql_console(..., confirmed=...)`. A cheap query (at/under the
    threshold) just runs immediately on the first submit - no needless
    extra click for something that was never going to cost real money.
  - **`CALL` (stored procedures) is a SEPARATE gate from cost, and
    stricter**: `PRIVILEGED_SQL_USERS` is a hardcoded allowlist (`{"eyal@moove.ai",
    "justin@moove.ai"}` as of this writing) checked via the same
    `_requester_email()`/IAP-header identity every other per-user
    feature in this app already uses (the Evaluator's daily cost cap,
    "who ran it") - checked FIRST, before any BigQuery call at all, so a
    non-privileged user's CALL attempt never even reaches a dry run.
    Hardcoded rather than an env var/config file deliberately: who can
    run a procedure that might mutate production data is a rare,
    consequential decision that should show up as a reviewed code
    change, not a silent config edit. **A privileged user's CALL still
    always needs the confirmation click, regardless of estimated cost**
    (`needs_confirmation = kind == "call" or estimate.cost_usd >
    COST_CONFIRMATION_THRESHOLD_USD`) - the real risk of CALL isn't
    billing, it's side effects (arbitrary procedural SQL, potentially
    including DML), so a $0.001 CALL still gets the same "are you sure"
    step a $50 SELECT would. Don't ever make CALL skip confirmation on
    the theory that a cheap dry run implies it's safe - cost and safety
    are unrelated for a procedure.
  - **Whole-project schema discovery for Gemini's fix advice** - the
    explicit ask was "given tables and their schemas in BQ and the
    procedures that one can run (CALL) in BQ", scoped (per the
    conversation that decided this) to literally every dataset/table/
    procedure the project has, not just this app's own `calc_out`/
    `archimedes_api` tables the rest of Archimedes already knows about.
    `fetch_project_schema_summary()` loops `client.list_datasets()` and
    runs two `INFORMATION_SCHEMA` metadata queries per dataset (COLUMNS,
    ROUTINES filtered to `routine_type = 'PROCEDURE'`) - metadata-only,
    so free/cheap regardless of table size, but still TTL-cached
    (`SCHEMA_CACHE_TTL_SECONDS`, same pattern `quality_metrics.py`
    already uses for its own narrower schema lookups) since it's still a
    real loop of synchronous BigQuery calls, and capped at
    `_MAX_SCHEMA_TEXT_CHARS` so a project with many datasets can't blow
    up the Gemini prompt - truncated with a visible note, never silently.
    Deliberately a per-dataset loop, not a single project/region-level
    `` `region-us`.INFORMATION_SCHEMA `` query, even though BigQuery
    supports the latter - the loop form works regardless of which
    region(s) this project's datasets actually live in, which wasn't
    worth assuming correctly on the first try. Only called on the error
    path (a malformed query), never on a successful one - a normal
    SELECT/WITH/CALL never pays for a schema fetch.
  - **Fix advice is Gemini, via the same `gemini_client.py` helper
    `custom_metrics.py` uses** (factored out of `custom_metrics.py`'s
    former `classify_custom_test_text()` into its own module specifically
    because this feature needed the identical Vertex AI Client/
    structured-output/credentials-and-rate-limit-error mechanics a
    second time - see `gemini_client.py`'s own module docstring for why
    duplicating it instead would have been exactly the kind of drift this
    file warns against elsewhere). `suggest_sql_fix()` sends the failed
    SQL, BigQuery's own error text, and the project schema summary above
    to Gemini, asking for a 1-3 sentence explanation plus an optional
    `suggested_sql` - **never validated or auto-run**, exactly like an
    "example" (see above): `_ask_archimedes.html`'s "Use this suggestion"
    button only loads it into the text box, same as the example-kind
    flow, so it still goes through a real cost estimate (and the
    confirmation gate, if it crosses the threshold) when the user
    actually submits it. If Gemini itself isn't available (no ADC, rate
    limited, ...), `run_sql_console()` still returns the raw BigQuery
    error on its own (`_error_with_fix_advice()` catches that separately
    and degrades to `fix_explanation=None`) - a missing LLM should never
    turn a real, actionable BigQuery error into a blank screen.
  - **Results rendering is a generic table, not the narrow comparison
    path's match-count/map UI** - a raw SELECT/WITH can return any shape
    of result, so `_ask_archimedes.html` builds a plain `<table>` from
    `columns`/`rows` at request time (`renderSqlResultsTable()`), reusing
    this app's existing bare `table`/`td`/`th` CSS in `layout.html`
    rather than inventing a new table style. `MAX_RESULT_ROWS` (500) caps
    what's fetched/returned independently of `quality_metrics.PREVIEW_MAX_SEGMENTS`
    (300, the narrow path's own "sample points on a map" cap) - different
    caps for a different kind of result, not something that should be
    unified just because the numbers are similar. BigQuery row values
    (date/datetime/Decimal/bytes, ...) aren't directly JSON-serializable
    by Flask's `jsonify()` - `bq_sql_console._json_safe()` stringifies
    anything that isn't already a JSON-primitive before the route ever
    calls `jsonify()`, since this module is the one that actually knows
    these are BigQuery values; don't push that conversion up into `app.py`.
  - `requirements.txt` needs nothing new for this (`google-cloud-bigquery`
    already pulls in `google-api-core`, whose `GoogleAPICallError`/
    `BadRequest` this module catches) - but `Dockerfile`'s `COPY` line
    needs both new modules, `gemini_client.py` and `bq_sql_console.py` -
    same "don't forget the new module" mistake this file already warns
    about more than once above.

- **Every map in this app that plots many road-segment points: cluster
  when zoomed out, real road-shape polylines (animated) once zoomed in
  enough to see individual roads.** ("in the map (any of the maps we have
  in this application) use the same animation you have here... once we
  zoom in sufficiently to show individual roads, show the road shape/
  polyline with useful animation instead of small circles. you have the
  full shape from the tables themselves" - explicit, after clustering was
  first added to `/models/compare-map`'s own differences map to fix "the
  map visualization is almost useless" on a nationwide result). The
  pattern, applied identically everywhere it's used:
  - **Two Leaflet layers, toggled on `zoomend`**: `L.markerClusterGroup`
    (circleMarkers, clustered - the zoomed-out view) and a plain
    `L.layerGroup` of `L.polyline`s built from each point's own
    `ST_ASGEOJSON(geom)` (a `geom_geojson` field added to every map query
    below - cost-neutral, since `geom` was already being read for the
    existing centroid lat/lon; confirmed via a live dry run showing
    identical `totalBytesProcessed` before/after adding it). Above a
    fixed zoom threshold (14 on the bigger pages, 15 on the sidebar's own
    small inline map), the cluster layer is removed and the line layer
    added, and vice versa below it - never both at once. A point with no
    usable geometry (shouldn't normally happen) falls back to a plain
    circleMarker in the line layer too, rather than vanishing from that
    view.
  - **The animation**: a flowing dashed stroke
    (`stroke-dasharray`/`@keyframes ... stroke-dashoffset`) via Leaflet's
    `L.Path` `className` option, naming a small CSS class each page
    defines itself (`.cmp-anim-line`/`.mlib-anim-line`/`.issue-anim-line` -
    same per-template duplication convention as `escapeHtml` elsewhere in
    this app, not a shared CSS file).
  - **Where this is wired up**: `/models/compare-map`'s own differences
    map (`model_library.fetch_pair_disagreement_map`/
    `lane_library.fetch_lanes_pair_disagreement_map`, both now select
    `geom_geojson`); the Model Registry Compare sidebar's smaller inline
    per-pair map (same backend, `/models/compare/map` - gained its own
    lazy `ensureMarkerCluster()` alongside the existing lazy
    `ensureLeaflet()`, since this sidebar is included on every page and
    must not force-load either library on a page that never uses a map);
    the Quality page's issue map and Explore's Mismatches-mode map (both
    share `quality_metrics.build_sample_mismatches_query`/
    `fetch_sample_mismatches` - one backend change, `app.py`'s
    `/speed-limits/sample-mismatches` route also had to add `geom_geojson`
    to its own explicit field allowlist, not just the query). Explore's
    Network mode and `/lanes` were NOT touched - both already always draw
    real line geometry with no point/cluster view to toggle away from
    (see those features' own earlier follow-ups); the sign checker/
    Evaluator/precision-sample maps were left for a later pass (different
    enough - candidate outcomes and camera-position observations, not a
    clean 1:1 "this point is this road segment" the way every map above
    is) - extend this same pattern there if that's ever asked for, rather
    than inventing a second one.
  - **Follow-up, real complaint from a screenshot: "the map segments are
    not drawn yet. why did you not fix this?"** - a wide, regional view
    (most of Colorado on screen) with only a handful of filtered points,
    where the fixed zoom threshold alone correctly kept clustering active
    (the actual zoom was nowhere near 14) but that's the wrong call here:
    the real rule this was always meant to express is "aggregate when
    there are TOO MANY elements to make sense of," not "aggregate below a
    fixed zoom" - those only agree when the result set is large/dense
    (nationwide), and diverge exactly when a filtered query returns a
    small, spread-out set at a necessarily-wide `fitBounds()` zoom. Fixed
    on all 4 wired-up surfaces (same constant name/reasoning in each
    template, per the established per-template-duplication convention):
    a `*_LINE_POINT_COUNT_CAP` - when the current result set's point
    count is at or under that cap, real polylines are shown regardless of
    zoom; above it, the existing zoom-14/15 threshold still applies.
    `compare_map.html` (`LINE_POINT_COUNT_CAP`/`currentPointCount`),
    `_model_library_sidebar.html` (`MLIB_LINE_POINT_COUNT_CAP`/
    `map.__pointCount`, stored per map instance since this template can
    have several pair maps open at once), `quality.html`
    (`ISSUE_LINE_POINT_COUNT_CAP`/`issuePointCount`), `explore.html`
    (`EXPLORE_LINE_POINT_COUNT_CAP`, threaded through as
    `ensureMap({pointCount: ...})` since that template builds a fresh map
    per call rather than keeping module-level state). If a future map
    surface adopts this same cluster/line pattern, give it a point-count
    cap too, not just a zoom threshold - a zoom-only gate will reproduce
    this exact bug the first time someone applies a tight filter.
    - **Follow-up, real regression this cap itself caused: "the map does
      not draw" on a nationwide comparison.** The cap was first set to
      1000 - which is ALSO this app's own default row `LIMIT` on these
      map queries, so a typical uncapped-feeling result (nationwide,
      landing right at the 1000-row default) satisfied `<= 1000` and
      rendered as 1,000 INDIVIDUALLY-ANIMATED polylines at a fully-
      zoomed-out nationwide view instead of staying clustered - that much
      simultaneous animated SVG at a wide zoom reads as the map simply
      never finishing/drawing. Confirmed the underlying data was fine
      (a live read-only query against the real archived tables showed
      correct, non-null lat/lon/geometry for the matching rows) before
      concluding the bug was this threshold, not a data problem. Lowered
      every `*_LINE_POINT_COUNT_CAP` to 150 - still comfortably fixes the
      ORIGINAL complaint (a handful of points in one state), while any
      result close to the default row cap - almost always a wide/dense
      one - now correctly stays on zoom-based clustering as it did before
      this feature existed. If this cap is ever raised again, check it
      against this page's own default/typical row limit first, not just
      "is it big enough to look generous."
  - **Follow-up, two more explicit asks: a durable "past comparisons"
    list for the top "Pick two models" card, and fixing "which one is
    mine?" when a Quality Checker result opens on the Quality page.**
    - **"Include list of past comparisons (union thereof, for all those
      comparing the same pair of tables) already in the Comparison top
      window, as I don't need to ask for a new comparison to get that
      list"** - a new durable index, `app.py`'s `_COMPARE_HISTORY_INDEX_FILE`
      (disk+GCS, same established pattern as `_PRECISION_COMPARE_INDEX_FILE`),
      keyed by pair ALONE (`_compare_history_pair_key`, order-independent,
      NOT also keyed by column - the union across every column ever
      compared is the explicit point), recording one entry per completed
      `PairResult` every time `/models/compare` finishes (`_run_compare_job`
      now takes `model_type` and calls `_record_compare_history` once per
      pair in the result - a 2-3 model selection produces more than one).
      Served by `GET /models/compare/history`. `compare_map.html`'s top
      card now calls `loadCompareHistory(keyA, keyB)` the instant both
      models are picked (`onModelPickChanged`, and the deep-link restore
      path) - NOT gated behind clicking Compare. Doubles as "a results
      report with the different metrics to compare": rendered as a table
      (column, when, segments, agree %, avg |diff|, cost), one row per
      past column compared for this pair, each with a "View" link
      (`viewPastComparisonColumn`) that sets the column picker and calls
      `cmpRunCompare()` directly - instant/free if `_cached_pair_result()`
      still holds it (tables haven't changed), billed again otherwise,
      exactly like running it fresh would be.
    - **"I click 'View results' [on a Quality Checker report] but it
      sends me to the Quality page, and that page has many comparisons -
      which one is mine?"** The remembered run's results DID already
      render into `#precision-sample-results` (`renderPrecisionResults`/
      `showPrecisionInterrupted`, via the `archimedes-precision-job`
      localStorage key `openPrecisionOnQualityPage` sets) - the real
      problem was visibility: this is a long page (RMSE gauges, maps, a
      custom-test box, ...) that loads scrolled to the top, so a result
      rendered further down was trivially easy to miss, especially next
      to the "Previous runs" list's own many OTHER entries. Fixed with
      `scrollToPrecisionResultOnLoad()` - set as `window.__scrollToPrecisionOnLoad`
      only on the specific arrival path that matters (a fresh page load
      carrying a remembered job via localStorage, not an ordinary click
      inside the already-open Previous Runs list, which needs no forced
      scroll since the user is already looking at that part of the page)
      - which scrolls `#precision-sample-results` into view and gives it
      a brief yellow flash (`.precision-result-highlight`) once results
      land, so it reads as THE answer rather than one more thing on a
      long page.
  - **Open bug, under active investigation: "run breaks" - a Quality
    Checker run where EVERY segment comes back `status: "error"`, fast
    (hundreds of segments in under two minutes).** Confirmed NOT a data
    problem (a live query against the real archived table showed correct
    non-null `state`/geometry for the affected segment ids) and NOT the
    `StreetViewAuthError`/`NoUsableApiKey` fast-abort path (that raises
    once for the whole run, not per-segment - see `run_precision_sample`'s
    own `as_completed` loop) - some OTHER exception is being thrown
    inside `_process_sampled_segment` for literally every segment, and
    landing in the generic `except Exception as e:` branch, which stores
    only `{"status": "error", "note": f"{type(e).__name__}: {e}", ...}` -
    deliberately NOT a copy of `base_result`, so this stub carries no
    `state`/`street_name`/etc. at all. That explains a confusing
    DOWNSTREAM symptom this session's own new neighbor-context feature
    hit first: `fetch_segment_neighbor_context()` read `row.get("state")`
    from this bare stub, found nothing, and reported "No road topology
    available for this segment's state" - a real, accurate message for
    the degraded input it got, but NOT the actual bug (the real bug is
    upstream, whatever's throwing inside `_process_sampled_segment`
    itself). Before this was diagnosed, the live per-segment table had NO
    way to show that real exception text at all - `summarize_segment_result()`
    now also carries `note` through (`base["note"] = r.get("note")`), and
    the Status cell shows it as a hover tooltip
    (`compare_map.html`'s `row()`) - do this same "surface the real error,
    don't just show a bare status word" fix on ANY future status-only
    column error signal, not only `status: "error"` and whatever
    discovers it next.
    - **Real confusion this caused while chasing it**: the Compare
      report's own "Download full report (JSON)" button (near the
      bottom of the sample table) was assumed to also cover the Quality
      Checker panel sitting right above it - it doesn't, it only ever
      held the A-vs-B histogram/sample, never this run's own per-segment
      results. Two uploads back confirmed this (no `"note"` key anywhere
      in either file). Fixed by giving the Quality Checker its OWN
      export - `downloadQualityCheckerReport()`, a button right next to
      "View full report... on the Quality page", downloading
      `window.__lastPrecisionCheckStatus` (the exact status payload
      already in hand - segments, stats, full per-segment results
      including each error's own `note`) with no extra fetch. If a
      future feature's own results could be confused with a NEARBY,
      differently-scoped download button, give it an unambiguous export
      of its own rather than letting people guess which button covers
      what.
    - **Still unresolved**: what exception is actually being thrown -
      waiting on the user to report the `note` text from a fresh run
      (via the Status-column hover tooltip, or this new dedicated
      download button) before this can be root-caused and fixed. Don't
      guess further at the exception type without it.

- **Model Registry Compare sidebar - browse archived speed-limit model
  variants by state/period, then compare 2-3 of them, shown on every
  page.** Originally built as a flat "pick two" list over
  `calc_archive.model_registry_results` ("I now want to integrate the
  whole scheme from the 'speed limits improvements' as a library of
  models... I want only models that already exist in the archive to be
  available for comparisons in the UI", then "I want to see the full
  table names in the sidebar... that sidebar should feed all the tabs"),
  then REDESIGNED from scratch after a colleague's email described a
  purpose-built BigQuery backend (`calc.model_registry_list_states`/
  `list_periods`/`list_tags`/`list_common_columns`/`compare_models`) plus
  a clickable mockup (a Claude artifact) for a cascading state -> period
  -> 2-3 tags -> a shared column flow - specifically so this panel never
  has to list the full registry table once it grows past thousands of
  rows. **Read `model_library.py`'s own module docstring before touching
  this** - it explains how this module actually talks to that backend,
  confirmed live against BigQuery at each step rather than assumed:
  - **`calc.model_registry_list_common_columns` initially did NOT exist**
    (checked via `calc.INFORMATION_SCHEMA.ROUTINES` - only
    `list_states`/`list_periods`/`list_tags`/`compare_models` were
    deployed at first), so `list_common_columns()` first computed the
    intersection itself via per-table `INFORMATION_SCHEMA.COLUMNS`
    queries. **The colleague deployed it shortly after** ("now deployed
    model_registry_list_common_columns") - `list_common_columns()` now
    calls it directly (one `CALL` with an `ARRAY<STRING>` tags parameter,
    replacing the old per-table UNION logic), then narrows its result
    (every common column regardless of type - `here_segment_id`, `geom`,
    `street_name`, ... all included) to numeric types with one more
    `INFORMATION_SCHEMA.COLUMNS` query against a single resolved table,
    since "agree %"/"avg abs diff" only make sense for
    `INT64`/`FLOAT64`/`NUMERIC`/`BIGNUMERIC` columns and the procedure
    itself doesn't filter by type.
  - **`compare_models()` DOES call `calc.model_registry_compare_models` -
    but with NO pre-flight cost estimate**, a deliberate, directed
    exception to this app's otherwise-standing "$10 dry-run/confirm"
    rule (`bq_sql_console.py`). Confirmed live: a dry run of `CALL
    calc.model_registry_compare_models(...)` reports
    `total_bytes_processed=0`, because that procedure's real query is
    built at runtime via `EXECUTE IMMEDIATE` inside
    `calc.model_registry_relate_columns` - a dry run can't see through
    dynamic SQL constructed after the fact, so no accurate estimate is
    possible here no matter how the call is made. An initial version of
    this module worked around that by building its own literal,
    dry-runnable aggregate SQL directly against the resolved tables
    instead of calling the procedure at all - overridden by explicit
    instruction ("re no cost estimate -- then report the cost after the
    procedure runs"): `compare_models()` now calls the real procedure
    (once per PAIR among the 2-3 selected models - it only ever compares
    two at a time, so a 3-model selection means three CALLs, each with
    B's identifiers doubled into the required third "relate" slot per
    the procedure's own documented workaround) and reports the ACTUAL
    `total_bytes_billed`-derived cost from each completed job afterward,
    summed across every pair - real numbers from a real run, never a
    prediction, and never blocked behind a confirmation click. Its
    result (one row per `here_segment_id`, up to tens of millions of
    rows for a nationwide comparison) is never materialized as a list
    either - `_call_compare_pair()` streams the `RowIterator`'s pages
    and keeps only a few running totals (count, agreement count, sum of
    absolute differences), discarding each page as it's consumed.
  - **`speed_limit_here_mph` is wrapped in `ROUND()` when chosen as the
    compare column; every other column isn't** - same established rule
    as `quality_metrics.py`/`find_bad_speed_limit.py` (search this file
    for "always wrapped in `ROUND()`"): it's the one column stored as a
    noisy, unrounded km/h->mph conversion, and comparing it unrounded
    would read as spurious disagreement. `model_library._NEEDS_ROUNDING`
    is the one place this is special-cased - don't blanket-`ROUND()`
    every column, that rule is specific to this one column for a
    specific, confirmed reason.
  - **A "model" is identified to the frontend by a stable key
    (`tag|state|year_num|month_num`), never by a raw table name** -
    `ModelEntry.key`, what the step-3 checkboxes use and what
    `/models/compare` takes in its `keys` array. The route always
    re-resolves every key against a FRESH `list_tags(state, year_num,
    month_num)` call, and the chosen column against a fresh
    `list_common_columns()` call, before ever calling
    `calc.model_registry_compare_models` (`app.py`'s
    `models_compare()`/`models_columns()`) - a stale or forged key/column
    just fails the lookup instead of ever reaching that CALL's
    tag/state/year/month parameters.
  - **Each step only ever fetches what the previous step narrowed to** -
    `GET /models/states` (all of them, small/cheap), `GET
    /models/periods?state=` (one state), `GET
    /models/tags?state=&year_num=&month_num=` (one state+period, at most
    a handful of rows, enriched with `predictions`/`errors`/
    `grievous_errors` via one more small query scoped by the same
    state+period+tag - never a full-table scan), `GET
    /models/columns?state=&year_num=&month_num=&tag=&tag=` (2-3 specific
    tables). The OLD flat approach (`discover_models()`, one `SELECT *
    FROM model_registry_results`) is gone entirely - it doesn't scale
    once the registry grows past a handful of rows, which is exactly
    what the redesign was for.
  - **The sidebar is included once, in `layout.html` itself, not
    per-page**, as a fixed-position overlay (not part of `.wrap`'s
    centered flow) with a persistent vertical "Models" tab, open by
    default above an 860px viewport, collapsed below it - open/closed
    state remembered in `localStorage` purely as a per-viewer
    convenience, never relied on for anything the server needs back.
  - **Steps 1 and 2 (state, period) auto-collapse once resolved; step 3
    (2-3 models) deliberately does NOT**, and this was a real bug caught
    by the Playwright walkthrough while building this, not a hypothetical:
    the first version called the same "mark done + collapse" helper for
    step 3 the instant 2 boxes were checked, which hid the step's own
    body - including the still-unchecked third checkbox - making it
    physically impossible to add a third model through the UI. 2 is the
    MINIMUM for step 3, not a finish line (3 is also valid), so it only
    gets the "done" styling (green step number) without collapsing;
    collapsing stays available manually (clicking the step header once
    it's marked done). If a future step is similarly "resolved but still
    open to more," don't reach for `setStepStatus(..., 'done')` - it
    collapses by design.
  - **"Use this model" (step 3, per row) feeds that model's identity into
    every other tab** - writes `{table, state, year_num, month_num,
    label}` to `localStorage['archimedes-active-model']` and applies it,
    via generic element-ID lookups (`#table`, `#state`, `#year`,
    `#month`), to whichever of those exist on the CURRENT page -
    `quality.html`/`explore.html`/`agent.html` share `#table` (a
    `<select>`; a fallback `<option>` is inserted first if the active
    table isn't already one of `table_options`, same pattern those
    templates already use for an arbitrary `filters.table` value), and
    `evaluator.html`/`index.html` share `#state`/`#year`/`#month`. The
    same `applyActiveModelToPage()` call also runs unconditionally on
    every page load (not just after clicking "Use"), straight from
    `_model_library_sidebar.html`'s own script, so this is the ONE place
    that does the feeding - no other template needs to change to
    participate, and a future tab reusing the same field IDs is fed for
    free. A small "Active everywhere: &lt;label&gt;" banner
    (`#model-lib-active`, a `.badge.ok`, inside the sidebar itself) shows
    which model (if any) is currently being fed, without needing to
    inspect any one tab's fields to find out.
  - **Follow-up: a real screenshot of the live Quality page was fed back
    as "it seems confusing - how should the sidebar affect the main
    page? Should it be integral to the page?"** - two separate problems
    in that one screenshot, both fixed: the "Column to compare" picker
    was cluttered with non-metric numeric columns, and the sidebar's
    effect on the page was entirely invisible (the `#table` field
    changed with nothing in the page explaining why, and clicking "Use"
    did nothing a viewer could see without re-opening the sidebar).
    - **`list_common_columns()` now also filters through
      `model_library._METRIC_COLUMNS`** - a numeric-typed common column
      isn't necessarily something worth comparing (`functional_class`,
      `judgement_over_osm`, `t12_sp`/`t3_sp`/`t40m_sp`/`t60p_sp` are all
      numeric but internal thresholds/classifications, not speed
      metrics - confirmed cluttering the real picker in that
      screenshot). The allowlist is grounded in columns this app already
      treats as real comparison metrics elsewhere -
      `quality_metrics.QUALITY_METRICS`' own `required_columns` entries
      (`speed_limit_osm_mph`/`speed_limit_here_mph`/`speed_AVG_mph`/
      `freeflow_mph`) plus the inferred-speed/confidence columns the
      original (pre-redesign) version of this module already singled
      out - not a newly-invented list.
    - **"Use" now means use it now, not "remember this for later"** -
      reversing the earlier "deliberately only ever SETS a field's value
      - never auto-submits" design this file used to document here,
      overridden by the explicit follow-up ask. On a GET-form page
      (`quality.html`/`explore.html`, `method="get"`), clicking "Use"
      immediately submits that page's own filter form with the new
      table - the previous caution (a silent background change
      shouldn't override results someone's already looking at) still
      holds for passive page loads, so this only triggers on the
      explicit "Use" click itself, never automatically. On a POST-form
      page (`evaluator.html`/`index.html`, whose forms start a real
      batch run/sign check), nothing is ever auto-submitted regardless -
      `useModelEverywhere()`/`applyActiveModelNow()` both check
      `form.method.toLowerCase() === 'get'` before calling
      `form.submit()`, so a POST form only ever gets its fields filled
      in, same as before.
    - **The connection is now visible IN the page's own content, not
      just inside the sidebar** - `renderPageModelNote()` inserts a line
      directly after the page's `#table` (or `#state`, on a page with no
      `#table`) saying what's active and why: "Showing X (from Model
      Registry Compare)" when the page already matches, "X selected -
      show it here" (a click-through link that applies it and submits,
      same as "Use") when a GET-form page doesn't yet match, or "X
      selected - filled in below" on a POST-form page where nothing can
      "show" it without starting a real run. Always pairs with a
      "clear" link. Captured once at script-init time, before anything
      mutates `#table` -
      `const initialTableValue = document.getElementById('table')?.value` -
      specifically so the "already showing/not yet showing" check
      compares against what the PAGE itself actually rendered
      server-side, not a value this same script may have already
      overwritten.
  - **Follow-up: two real bugs reported from a live screenshot ("why so
    many tables are same? why no columns to compare?"), plus an explicit
    new requirement.** Both root-caused against the real registry data
    (never guessed) and both come from the same underlying fact:
    `calc_archive.model_registry_results` is APPEND-ONLY -
    `calc.model_registry_insert_result` does a plain `INSERT` (confirmed
    reading its DDL), with nothing enforcing uniqueness on
    tag/state/year/month, so re-archiving the same tag/period a second
    time just adds a second row rather than replacing the first.
    Confirmed live for CO 2026-08: `avgspeed_only` has two rows with
    different `archived_at` but the IDENTICAL `archived_details_table`
    (the table name is deterministic, so a re-archive overwrites the
    same physical table, not a new one).
    - **Bug 1, "why so many tables are same"**: `calc.model_registry_list_tags`
      is a plain `SELECT` with no `DISTINCT`/`QUALIFY`, so it faithfully
      returned BOTH `avgspeed_only` rows - two identical checkboxes in
      the live UI. `list_tags()` no longer trusts that procedure for
      per-tag data at all; it only uses it to learn which TAGS exist (a
      `set`, naturally deduped), then separately fetches every candidate
      registry row per tag to decide which ONE to actually show - see
      bug 3 below for how that choice is made now.
    - **Bug 2, "why no columns to compare" (silently empty, not an
      error)**: a direct consequence of bug 1 - `/models/columns` and
      `/models/compare` both re-resolve the client's selected tags
      against a fresh `list_tags()` call and reject the request
      (`len(chosen) != len(tags)`) if the resolved count doesn't match
      what was asked for, which a duplicate tag always triggered (2
      tags selected, 3 entries resolved - the UI had 2 "avgspeed_only"
      checkboxes, so checking either one still only sent 1 `avgspeed_only`
      in the request, but `entries` from the broken `list_tags()` still
      contained both). That correctly returned a 400 - but
      `loadColumns()`/`loadPeriods()`/`loadTags()` in
      `_model_library_sidebar.html` never checked `r.ok` or `data.error`
      before using the response, so a 400 `{"error": "..."}` body
      rendered as `data.columns || []` -> `[]` -> the EXACT SAME "No
      common numeric column across these models" message a real empty
      intersection would show. Fixed in both places: the backend no
      longer produces the mismatch (bug 1's fix), and all three loaders
      now check `ok`/`data.error` first and show the real message
      instead of silently guessing it was an empty result.
    - **Bug 3, explicit requirement: "we should show when the model was
      created together with the registry. Also, if a registry [row] is
      of an older version, then we should also include the current
      (backed up) location if it exists. Otherwise, there's no way to
      use this model, so listing it is useless to the user."** These
      archived tables are BigQuery table SNAPSHOTs (confirmed via
      `INFORMATION_SCHEMA.TABLES` - `table_type = 'SNAPSHOT'`, same
      query surfaces `model_registry_results` itself as `BASE TABLE`),
      which can expire or be cleaned up independently of the registry
      row that still names them - so a registry row is a CLAIM a table
      exists, not a guarantee, unlike what
      `calc.model_registry_resolve_table`'s own `ORDER BY archived_at
      DESC LIMIT 1` assumes. `list_tags()` now fetches every candidate
      row per tag (newest `archived_at` first) and checks which
      candidates' `archived_details_table` ACTUALLY still exists
      (`_existing_tables()` - one `INFORMATION_SCHEMA.TABLES` query
      covering every candidate across every tag at once, grouped by
      dataset), picking the first (most recent) one that does.
      `ModelEntry.is_backup` is `True` whenever that's not the newest
      candidate - the sidebar shows a `.badge.warn` "using older backup"
      next to that model, rather than silently presenting a fallback
      archive as if it were current. A tag with NO existing candidate at
      all is dropped from the list entirely - the explicit "otherwise
      listing it is useless" case. `archived_at` (already sent in
      `ModelEntry.to_json()`, just never displayed before) is now shown
      as "created &lt;date&gt;" on every row via a small
      `formatArchivedAt()` helper.
  - **Follow-up: "I press Compare and nothing changed on the main page on
    the left. I don't have a progress meter or anything to indicate
    time/work done. These must be fixed."** Both true of the inline
    `#model-lib-result` block that used to render inside this 330px
    panel - a plain "Running..." text change in a narrow sidebar read as
    nothing happening at all, especially for a comparison that can take
    a while (a 35M-row nationwide join). Results now show in a centered
    **modal** (`#model-lib-compare-modal`) instead - reusing the EXACT
    `.modal-overlay`/`.lightbox-inner`/`.lightbox-topbar`/`.lightbox-close`
    pattern `result.html`'s own Street View/Google Maps lightboxes
    already establish (`hidden` attribute to show/hide, click-on-backdrop
    and Escape to close), not a second modal convention - and while the
    comparison runs, the body shows the same `.progress-indeterminate`
    bar `quality.html`/`evaluator_status.html` already use for "a
    BigQuery job is running, no meaningful % to report". A modal
    appearing over the whole page is by itself an unmissable "something
    changed" signal, which a text swap inside a narrow fixed-position
    panel wasn't. The 5 earlier `#model-lib-result` resets (whenever an
    earlier step changes) became `closeModelCompareModal()` calls instead
    - don't reintroduce `#model-lib-result`; it no longer exists.
  - **Follow-up: real feedback on THAT modal, from a live screenshot -
    "I need it with the ability to display/export full report with all
    details", "the comparison took too much time" and "you still did not
    give me the cost spent" (nothing showed cost until the very end, not
    even once Compare had been running a while), and "nothing changed on
    the main page" STILL - clicking Compare didn't touch the Table/
    Inferred-field pickers behind the modal.** Three separate, deliberate
    fixes, not one:
    - **`/models/compare` is now async, with a pollable status
      endpoint** (`GET /models/compare/status/<job_id>`) - returns a
      `job_id` immediately (202) and runs the actual comparison in a
      background thread (`app.py`'s `COMPARE_JOBS`/`_run_compare_job`,
      same in-memory-dict-+-lock pattern as the sign checker's `JOBS`
      and the Quality page's own `QUALITY_JOBS`), instead of blocking
      the request for however long up to 3 sequential
      `calc.model_registry_compare_models` CALLs take.
      `model_library.compare_models()` reports progress through an
      `on_event` callback (`"start"`/`"pair_started"`/`"bytes_update"`/
      `"pair_done"`/`"done"` - see its own docstring) that
      `_run_compare_job` translates into updates on the job record;
      `_model_library_sidebar.html`'s `pollCompareStatus()` polls it
      every ~1.2s, showing which pair is running and a progress bar
      (still `.progress-indeterminate` - a single pair's own % complete
      genuinely isn't knowable, only which pair of up to 3 is active).
    - **Cost shown LIVE, not just at the end - without contradicting
      "no pre-flight dry-run estimate is possible" (confirmed earlier,
      still true)**: a BigQuery job's own `total_bytes_processed`
      becomes available from its statistics once the query planner has
      sized it - which happens early, well before the job finishes
      running - confirmed live by polling `job.reload()` right after
      submission. `compare_models()`'s polling loop (`job.reload()` ->
      `on_event("bytes_update", ...)` -> `time.sleep(1.0)` until
      `job.done()`) reports that in-progress number; app.py's status
      route combines it with completed pairs' real billed bytes
      (`bytes_so_far`) into a running `(gb, cost_usd)` estimate via the
      one shared `model_library.bytes_to_gb_cost()` helper - the same
      formula the final total uses, computed once, not duplicated. This
      is a genuinely different thing from a pre-flight dry-run estimate
      (a number read off a job that's already running vs. one from a
      dry run that reports 0 bytes here) - don't conflate the two or
      conclude the "no pre-flight estimate" fact was wrong.
    - **Full report, exportable**: `model_library._collect_compare_pair_result()`
      now also buckets every row's abs-diff into a small fixed histogram
      (`_DIFF_BUCKET_LABELS`: exact match/0-1/1-2/2-5/5-10/10+) and keeps
      the first `_SAMPLE_CAP` (200) disagreeing segments verbatim - both
      O(1) additions to the SAME streaming loop that already visits
      every row for agree_count/avg_abs_diff, never a second pass or a
      second query against the compare procedure itself. Those sampled
      segments get ONE extra small lookup
      (`_lookup_sample_metadata()`, bounded to at most 200 ids) against
      entry_a's own `archived_details_table` for
      `street_name`/`functional_class`/a centroid lat-lon via
      `ST_CENTROID(geom)` - needed because
      `calc.model_registry_compare_models`'s own result only ever has
      `here_segment_id, value_a, value_b, value_relate` (confirmed via
      `calc.INFORMATION_SCHEMA.ROUTINES`'s DDL for both that procedure
      and `model_registry_relate_columns` - its dynamic SQL is a plain
      3-way join on exactly those 4 columns, nothing else to build a
      Street View link or functional_class breakdown from). The
      sidebar renders each pair's histogram + a scrollable disagreeing-
      segments table (Street View link via the same no-API-key
      `cbll=<lat>,<lon>` pattern this app uses everywhere, when a
      lat/lon was found) inside a `<details>` drill-down, plus "Download
      full report (JSON)" (the entire fetched status payload) and
      "Download disagreements (CSV)" (every pair's sampled segments,
      flattened) buttons - both built client-side from the already-
      fetched `lastCompareResult` via a Blob + a synthetic `<a download>`
      click, no extra request.
    - **Auto-fills the main page's own Table/Inferred-field, right when
      Compare is clicked** - not a vague "integrate the sidebar with the
      page" ask but a specific one, confirmed via `AskUserQuestion`:
      "Auto-fill Table + Inferred field" (not auto-running the page's
      own metrics query too - that option was explicitly NOT chosen).
      `setActiveModel()`'s stored shape gained an optional `column`
      field; `applyActiveModelToPage()` now also fills `#infer_field`
      (new, alongside the existing `#table`) when `active.column` is
      set, and `renderPageModelNote()` mentions it ("comparing on
      `<column>`"). `runModelCompare()` calls `setActiveModel(firstEntry,
      chosen.column)` + `applyActiveModelToPage()` + `renderActiveBanner()`
      + `renderPageModelNote()` immediately, synchronously, before the
      POST even starts - but deliberately does NOT call `form.submit()`
      the way "Use" does: the compare modal is about to cover this same
      page, so navigating away from it would be counterproductive here,
      unlike the single-row "Use" action this reuses the storage/apply
      plumbing from.
    - `_run_compare_job`'s final write (`status="done"`) always sets
      `pairs` from `result.pairs` directly (not just from whatever
      `on_event("pair_done", ...)` already accumulated) - a safety net
      so the done state is correct even if an event were ever missed,
      rather than depending on two mechanisms (live accumulation vs.
      the authoritative return value) agreeing.
  - **Follow-up real bug, caught from a live screenshot of the Quality
    page: "the selected table is not the one shown on the map."** The
    "auto-fill the main page" fix above initially force-set `#table`'s
    (and `#infer_field`'s) visible `<select>` value the instant Compare
    was clicked. On a GET-form page (Quality/Explore), that page's
    nationwide summary and issue map were already rendered server-side
    against whatever table was in the URL at the LAST real page
    load/submit - changing a `<select>`'s value with JS doesn't re-run
    that query, so the dropdown ended up showing a table (the newly
    compared model's) that the content below it was never actually
    queried against. A real, confusing inconsistency, not a cosmetic
    nit - exactly what the screenshot showed (map still full of
    nationwide "vs. OSM" dots while the Table field showed a narrow
    `calc_archive...__avgspeed_only` snapshot table).
    `applyActiveModelToPage()` now takes an options arg -
    `applyActiveModelToPage({force: true})` - and only force-sets
    `#table`/`#infer_field` on a GET-form page when `force` is passed
    explicitly; otherwise (a plain page load, and `runModelCompare()`'s
    own call) they're left alone on a GET-form page. `#state`/`#year`/
    `#month` (the POST-form launch pages' own fields) are unaffected -
    nothing has "shown" anything yet there for a filled-in field to
    contradict. Only `applyActiveModelNow()` (the on-page note's "show
    it here" link) and `useModelEverywhere()` ("Use") pass
    `{force: true}` - both submit the form immediately afterward, so
    forcing the field there can never create this mismatch, it's
    resolved by the very reload that follows in the same breath.
    `runModelCompare()` itself still updates the sidebar's active
    banner and the on-page note ("...selected · comparing on `<column>`
    · show it here") immediately - that's the honest version of
    "linked to the page": visible confirmation of what was compared,
    with one real click to actually apply-and-reload, rather than a
    dropdown that silently claims something the page hasn't done.
    Verified via Playwright: after Compare completes, `#table`'s value
    is provably unchanged from what the page was server-rendered with;
    clicking "show it here" afterward does change it (and reloads).
  - **Follow-up, explicit and general: "when I manually select on the
    page, that selection should hold. Instead, it reverts to the value
    selected on the right (hidden) panel. It should go instead to use
    the one selected manually, updating both right panel and page
    selection. This should be of course the behavior for all pages of
    this archimedes site."** Root cause: even after the mismatch fix
    above, the stored active model was still unconditionally RE-APPLIED
    to `#table`/`#infer_field` on every page load, with no check for
    whether the user had since made their own choice - so picking a
    different table and then triggering any reload (submitting "Run
    metrics" with it, say) got silently overwritten back to the active
    model the instant the freshly-loaded page's script ran, before the
    user could even notice. Fixed generically, not per-page or
    per-field: `_model_library_sidebar.html` now attaches a `change`
    listener to every field this sidebar ever feeds -
    `#table`/`#infer_field`/`#state`/`#year`/`#month` - that CLEARS the
    stored active model (`localStorage.removeItem`) the instant the user
    edits any of them by hand, then re-renders the banner/note so they
    disappear immediately too. Deliberately clears rather than trying to
    reverse-engineer the user's raw pick back into a well-formed
    state/year/month/tag `ModelEntry` - an arbitrary table string like
    `calc_out.speed_limits_US_latest` (a live, multi-state production
    table) often isn't one of this registry's own archived snapshots at
    all, so there's no well-defined "what model is this now" to store.
    This satisfies both halves of the ask in one move: the selection
    holds (nothing is left to reapply on the next reload), and "both
    panel and page" update - the sidebar's "Active everywhere" banner
    and the on-page note vanish right then, honestly reflecting that the
    user has moved past whatever Model Registry Compare had selected,
    rather than continuing to claim a connection that no longer holds.
    A plain `.value = x` assignment (what
    `applyActiveModelToPage()`/"Use"/"show it here" do) never fires
    `change` in a browser, so this can't accidentally clear a selection
    those just made on purpose - confirmed live via Playwright (manual
    `selectOption()` clears the active model and the choice survives a
    full page reload; "Use"/"show it here" are unaffected).
  - **Follow-up, real user report: "I want to compare two months' models
    of the same state, but the portal seems to prevent that" (AR
    2026-09 vs. 2026-10)** - step 2 (period) was single-select, so
    picking a second period just replaced the first; step 3 could only
    ever list one period's tags at a time, and there was no way to get
    both months' models into one 2-3-model selection at all. Fixed by
    making step 2 multi-select (`togglePeriod()`, same interaction step
    3's own checkboxes already use) and switching step 3's identity from
    bare tag name to full `ModelEntry.key` (a tag name alone isn't
    unique once models can be merged from more than one period - the
    same tag re-archived in both Sep and Oct is two DIFFERENT models).
    `compare_models()`/`_submit_compare_pair_job()` already passed each
    side's own state/year/month independently to
    `calc.model_registry_compare_models`, so a cross-period PAIR was
    already supported at that layer - the only code that assumed a
    single shared period across every selected model was
    `list_common_columns()` (now a same-period fast path via the
    deployed procedure, plus a cross-period fallback computed directly
    via `INFORMATION_SCHEMA` intersection, since that procedure's own
    signature only takes one scalar period) and `app.py`'s
    `/models/columns`/`/models/compare` routes (now resolved purely from
    `keys` via `_resolve_models_by_keys`, which groups keys by the
    distinct periods they imply and re-resolves each group with its own
    `list_tags()` call, instead of assuming one caller-supplied
    state/year/month for everything).
  - **Follow-up, explicit ask: "I want to plot the differences on a map
    by filtering criteria and magnitude/categories (e.g. fc<=2,
    difference size, state, etc)."** A deliberately SEPARATE feature
    from the compare report's own histogram + capped (`_SAMPLE_CAP`,
    200) disagreement sample above - that sample is just "a
    representative taste," not ordered by severity and not filterable,
    so it can't answer "show me every bad one that matches these
    filters." `model_library.fetch_pair_disagreement_map()` builds its
    own plain two-table JOIN (never the opaque
    `calc.model_registry_compare_models` procedure) specifically because
    a literal JOIN CAN be dry-run cost-estimated (unlike the procedure -
    see this file's and `model_library.py`'s own notes on why that one
    can't) and because only a query this module builds itself can apply
    `WHERE functional_class <= ...`/`ABS(diff) >= ...` and `ORDER BY
    abs_diff DESC LIMIT ...` server-side - same `$10`-confirm gate every
    other real ad-hoc query in this app uses
    (`bq_sql_console.COST_CONFIRMATION_THRESHOLD_USD`, reused rather than
    a second threshold). "State" isn't a filter here - every archived
    `archived_details_table` is already scoped to the one state step 1
    picked, so there's nothing to filter by. A user-chosen row limit
    defaults to 1000 and can be left "uncapped," but
    `model_library.MAP_POINTS_HARD_CAP` (20,000) still applies
    underneath even then - Leaflet markers aren't clustered here, so tens
    of thousands with no cap would hang the browser regardless of query
    cost; the response's own `truncated` flag says so plainly rather
    than silently dropping rows. `PairResult` now carries `key_a`/`key_b`
    (each pair's own `ModelEntry.key`) specifically so the frontend can
    ask for exactly this pair's map without guessing it back out of
    `tag_a`/`tag_b` (ambiguous once two periods can share a tag - see the
    cross-period fix above). Served by `POST /models/compare/map`,
    synchronous (unlike `/models/compare` - the result is always
    LIMIT-bounded, so it doesn't need the background-job/polling
    machinery a multi-CALL comparison does), rendered inside each pair's
    own `<details>` block via Leaflet + OpenStreetMap tiles (same free,
    no-API-key pattern every other map in this app uses, not Google Maps
    JS) - lazily loaded (`ensureLeaflet()`) since this sidebar is
    included on every page, including ones that never load Leaflet
    themselves (the hub, `/deploy`). Marker radius is scaled relative to
    THIS result set's own min/max abs-diff, same convention the Quality
    page's own issue map already uses, not a fixed scale.
  - `Dockerfile`'s `COPY` line needs `model_library.py` - same "don't
    forget the new module" mistake this file already warns about more
    than once above.
  - **Follow-up, explicit: "the 'Compare' tab shows only a map with
    differences. It should include a complete report."** `/models/compare-map`
    (`compare_map.html`) only ever called the lightweight
    `/models/compare/map` endpoint - it never ran the full aggregate
    `/models/compare` job (histogram/agree%/avg-abs-diff/capped sample)
    the sidebar's own modal already shows. Fixed by adding a "Report"
    card above the map that runs that same job (clicking "Compare" -
    renamed from "Load map" - triggers it; the map stays a separate,
    explicit "Update" action below, since it's a different query with
    its own cost). The report's sample table is sortable (click a column
    header) and filterable (search/min-diff/max-fc/direction) - all
    client-side over the already-fetched capped sample, zero extra
    query cost - plus JSON/CSV exports.
  - **Follow-up: "the report should be modifiable and dynamic... include
    everything helpful in diagnosing differences... add a server-side
    [filter], quote the cost next to the button."** The sample table's
    own filters only ever narrowed the capped (`_SAMPLE_CAP`=200) sample.
    A "Run with current filters" button reuses the SAME
    `/models/compare/map` endpoint as-is (no backend change - its row
    shape already matches the report table's columns) to re-query the
    FULL disagreement set with those filters, swapping the table's data
    source; "Reset to captured sample" switches back. Cost is quoted
    right next to that button - the same dry-run-then-maybe-run gate
    every other ad-hoc query here uses (cheap runs immediately and shows
    the actual GB/$; above $10 shows an estimate + a confirm click, in
    that same spot).
  - **Follow-up, real screenshot: the picker's rows didn't match pick
    order** (State+Column on row 1, Model A/B on row 2, even though the
    real dependency is State -> Model A/B -> Column). Reordered to one
    field/pair per row in actual sequence - pure markup reorder, no JS
    change, since every control is wired by element id, not position.
  - **Follow-up, real complaint: "the report is taking a long time (more
    than a minute) and there's no progress seemingly."** Root cause: a
    BigQuery job's `total_bytes_processed` (what the running-cost
    estimate already polled) becomes known almost immediately and then
    sits FIXED for the job's whole lifetime - so the number was correct
    but never moved, reading as frozen on a genuinely slow nationwide
    `calc.model_registry_compare_models` CALL. Two independent fixes,
    both in `model_library.compare_models()`/`lane_library.compare_lanes_pairs()`
    (identical shape in both, per their own on_event protocol parity):
    - **Real progress, when BigQuery exposes it**: `job_progress_fraction()`
      reads the running job's own query plan stage progress
      (`completed_parallel_inputs`/`parallel_inputs` - the same numbers
      BigQuery's own Cloud Console progress bar uses, confirmed via the
      installed `google-cloud-bigquery` client's `QueryPlanEntry`/
      `QueryJob.query_plan`), polled alongside the existing bytes check.
      Degrades to `None` (never a fabricated number) when the plan isn't
      populated yet - plausible for the whole lifetime of a CALL's
      parent script job, whose real work may happen in child jobs this
      app never sees - in which case the frontend falls back to an
      elapsed-seconds clock (`reportRunStartedAt`/`compareRunStartedAt`)
      as the honest "still working" signal instead.
    - **Caching completed pair results**: archived snapshot tables don't
      change in place, so the exact same pair+column comparison has one
      right answer forever - `_cached_pair_result()`/`_cached_lanes_pair_result()`
      check a `bq_cache.py`-backed cache (disk + GCS, the same mechanism
      `fetch_quality_metrics` already uses) BEFORE submitting the
      job/JOIN at all, keyed by both models' own `archived_details_table`
      `modified` timestamps (not just their names) - exactly the same
      invalidate-on-re-archive strategy `fetch_quality_metrics` already
      uses, needed because a re-archive overwrites the SAME physical
      table name in place (see this file's own note on
      `model_registry_results` being append-only). A cache hit reports
      `$0`/`0 GB` (genuinely free - no new job ran) and a new `on_event("pair_cached")`
      lets both frontends show "cached - no new query" instead of
      implying a fresh run. This can't make the opaque CALL procedure
      itself run faster on a true first-time nationwide comparison - that
      part is real data volume, not something this app's code controls -
      but a repeat visit to the same pair+column is now instant and free.
  - **Follow-up: "always select by default and make bold the column
    `speed_limit_infer_mph_corrected` if available."** Threaded through
    as `app.py`'s `preferred_compare_column` (= `quality_metrics.DEFAULT_INFER_FIELD`,
    reused rather than a second hardcoded copy), injected globally via
    `_inject_nav_context()` so both column pickers see it with no extra
    plumbing - the sidebar's column pills (bolded via inline
    `font-weight`, auto-"clicked" via `selectColumn()` when present) and
    `/models/compare-map`'s own `<select>` (bolded `<option>`, `.value`
    set directly). Lanes' one column (`number_of_lanes`) never matches
    this string, so it's simply never preferred there - no model-type
    branching needed.
  - **Follow-up: "the map visualization is almost useless. suggest and
    implement a better visualization that explains what's happening."**
    (real screenshot: a nationwide comparison's thousands of overlapping
    circleMarkers read as one solid orange blob covering the whole US, at
    any zoom wide enough to see the country - no way to tell where
    disagreements actually concentrate). Two complementary fixes on
    `/models/compare-map`, not a redesign of the underlying query:
    - **Marker clustering** (Leaflet.markercluster, loaded eagerly in
      `extra_head` same as Leaflet itself) - `L.markerClusterGroup(...)`
      replaces the plain `L.layerGroup()` the circleMarkers were already
      added to; shares that same `clearLayers()`/`addTo()` API, so
      nothing else in `renderResults()` needed to change. Groups nearby
      points into a single numbered marker that visually scales with how
      many points it holds, un-clustering automatically on zoom in -
      geographic concentration becomes readable at a glance instead of a
      uniform wash of color.
    - **A "Where the differences concentrate" breakdown card**, below the
      map - by functional class and by severity (|diff|) bucket, as
      simple proportional bar lists. Computed entirely client-side
      (`renderBreakdown()`) from the SAME points array already fetched
      for the map - zero additional query, since `functional_class`/
      `diff_bucket` are already on every point. A by-state breakdown was
      considered and deliberately left out of this pass - it would need
      a `state` column only the nationwide `US` archive table actually
      carries (not every per-state archive), which is a real backend
      change, not a free client-side read like the two above.
  - **Follow-up, real complaint: "re the large job, what is the SQL?
    this should be a quick job."** Read `calc.model_registry_compare_models`/
    `calc.model_registry_relate_columns`'s own live DDL (read-only, not
    assumed) - confirmed its real work is a plain two-table join plus a
    THIRD, wholly wasted self-join (the generic "relate" pivot a 2-way
    compare doesn't need - `value_relate` has always been discarded).
    `compare_models()` no longer calls that procedure at all -
    `model_library._pair_aggregate_sql`/`_pair_sample_sql` are two plain
    queries it builds itself instead (a tiny single-row SQL aggregate for
    summary+histogram, then a separate capped worst-first sample) - see
    that module's own docstring follow-up for the full reasoning. The
    aggregate fires its own `on_event("pair_partial", ...)` the moment it
    lands, well before the (also small, but separate) sample query does -
    "break it into parts, show each result" (explicit) - and both
    `compare_map.html`/`_model_library_sidebar.html` render that as a
    live preview instead of showing nothing but a spinner for the whole
    pair. The running-status label also switched from the tag name
    (often identical on both sides, e.g. "avgspeed_only vs
    avgspeed_only" when comparing two periods of the same tag - the
    original cross-period use case) to the two periods being compared.
  - **Follow-up: "for each of the disagreements in the filtered results
    on that compare table I want to ... submit it for the quality
    checker ... to generate a true quality comparison between the maps
    which will then get transmitted back to the comparison tab."**
    `precision_sample.py` is the right target - it's the one feature
    that checks real Street View ground truth and reports Precision/
    Recall/RMSE for OSM vs. HERE vs. the Model ("between the maps"),
    not just find_bad_speed_limit.py's narrower "is this one value
    wrong" check. Gave it a SECOND way to choose which segments to
    check, alongside its existing random weighted draw:
    `fetch_segments_by_ids()` (same row shape as
    `sample_segments_weighted_by_length()`, so every downstream step -
    the walk/check pipeline, checkpoint/resume, stats, BigQuery save -
    needed zero changes) and a new `segment_ids`/`source_context` param
    on `run_precision_sample()` itself (mutually exclusive with
    `functional_class_lt`/`sample_size`; ignored on `resume_from`, same
    as those - a resumed run's own checkpoint is always authoritative).
    `app.py`'s `/models/compare/precision-check` (launch) resolves
    `key_a` through the same `_resolve_models_by_keys()` every other
    `/models/*` route uses (never a raw client-supplied table name) and
    checks against ITS archived_details_table - the same table the
    compare report's own sample rows already came from. Reuses the
    entire existing precision-sample job store/background-thread/
    resumability machinery (`_run_precision_job_for_segments` mirrors
    `_run_precision_job`, just with a different dataset/segment source) -
    same real-money posture as the existing Quality-page card (no daily
    $ cap on this feature, just the fixed `MAX_SAMPLE_SIZE`/500 ceiling),
    never auto-triggered, only an explicit button click on the already-
    filtered/sorted rows (`reportFilteredSortedSample()`, the same rows
    the CSV export already uses).
    - **"Transmitted back to the comparison tab"**: once the job
      finishes, the Compare report shows a lightweight inline summary
      (Precision/Recall/RMSE per source, from `payload.stats`) right
      there - not the full rich view (snippets, mini-maps, per-
      observation tables), which stays on the Quality page's own
      already-built rendering rather than being duplicated a second
      time; a "View full report" link writes the job id into the SAME
      `localStorage['archimedes-precision-job']` key `quality.html`
      already auto-reopens on load, so clicking it just works with zero
      new viewer code.
    - **Durable, retrievable right where it's launched** (see this
      file's own opening standing rule) - `app.py`'s small
      `_PRECISION_COMPARE_INDEX_FILE` (disk + GCS, same mirroring
      pattern as every other durable record here) maps
      `(model_type, the pair's two keys sorted, column)` to every job id
      ever launched from it, so the Compare report's own "Previous
      quality checks for this pair" list survives a reload or a new
      session - not just an in-page/JS-only memory of the current visit.
  - **Follow-up, real feedback on all of the above**: (1) progress was
    stuck on "Looking up the selected segments... (1 of 200)" for a long
    time - `precision_sample.run_precision_sample()` gained a
    `cancel_event` (threading.Event, same mechanism
    `batch_evaluator.run_batch`'s own `_worker` already uses, checked
    only at the top of `_process_sampled_segment` - a segment already
    being walked still finishes) and `app.py` gained
    `PRECISION_CANCEL_EVENTS` + `POST /speed-limits/precision-sample/<job_id>/cancel`,
    shared by both precision-sample entry points (the Quality page's own
    card and this Compare-launched one); a "cancelled" stub is excluded
    from `prior_results_by_id` on resume (same as "error") so it's
    actually retried, not treated as done. (2) "show the segments
    compared and table created ... as it evolves" -
    `precision_sample.summarize_segment_result()` turns one segment's
    full result into 0-2 lightweight rows (one per ground truth actually
    found, same granularity `_observations()` already uses, plus one
    "no ground truth" row when none was found) - `app.py` appends these
    to the job's own growing `segments` list on every `segment_done`
    event, and the Compare report renders it as a live table (segment,
    street, status, ground truth, OSM/HERE/Model) that grows on every
    ~2s poll, not just once the whole run finishes. (3) the status line
    also ticks an elapsed-seconds clock every poll, same "guaranteed
    visible motion" fix the compare job's own progress bar already has.
    (4) the panel's own wording was ambiguous ("filtered segments above" -
    unclear against which of the two separate filter UIs on this page) -
    reworded to name the "Sampled disagreements" table specifically and
    added a live, auto-updating "will check N segment(s)" count so
    there's a concrete number, not just prose, to go by.
  - **Follow-up: "replace the names 'a' and 'b' with meaningful names...
    the identical 'avgspeed_only' is useless in this context and should
    be omitted when confusing (can be shown when hovering over the
    model)."** `sideLabel(entry, otherEntry)` (compare_map.html) - when
    both sides share the same tag (the original cross-period compare use
    case: same tag, two periods), the SHORT display label is just
    `state year-month` (the period is what actually distinguishes them);
    when tags differ, the full `tag · state year-month` label is already
    meaningful, so it's used as-is. The full label is always still
    available via a `title=` tooltip either way. Replaces every literal
    "A"/"B" this page showed - the report/map titles, the sample table's
    `value_a`/`value_b` column headers, and the map's own popup text.
    Scope note: NOT yet applied to the sidebar's own inline compare
    modal (`_model_library_sidebar.html`), which has the identical "A"/
    "B" wording in its own pair table and map popup - same fix, not done
    in this pass.
  - **Follow-up, applying this session's two new standing UI rules (see
    this file's own opening bullets) to the new live segment table
    specifically**: every segment row gets both a Street View link and a
    separate plain Google Maps link (`maps/search/?api=1&query=lat,lon`),
    plus a hover tooltip (street name) on the segment-id cell; every
    column header in both the sample table and the new live segments
    table gets a `title=` tooltip explaining what it means. Not yet
    retrofitted onto the rest of this app's existing tables/maps - see
    this file's own opening bullet for that scope note.
  - **Follow-up, five more explicit asks on the live segments table all
    at once: filter by "has a sign", compare against neighboring
    segments, show city/state, keep the scroller where the user left it,
    and link the table to the Differences map both ways.**
    - **"Only rows with a speed-limit sign found" filter** - purely
      client-side (`#rpt-precision-only-signs`, re-renders from
      `lastPrecisionSegments`, the full unfiltered list the poll already
      fetched) - zero extra cost, since `ground_truth_mph != null` is
      already on every row.
    - **"Don't pull the list back to the beginning"** - this table fully
      rebuilds its `innerHTML` on every ~2s poll tick as new segments
      finish, which used to reset the scrollable wrapper's `scrollTop` to
      0 every time. `renderPrecisionSegmentsTable()` now captures
      `#rpt-precision-scroll`'s `scrollTop` before rebuilding and restores
      it after - a real fix for the actual complaint (no attempt at
      "only if the user is near the bottom" heuristics - simplest fix
      that matches "where I left it," not a stickiness model).
    - **Neighbor segments' speed limits + city/state ("+-N")** - a new
      `precision_sample.fetch_segment_neighbor_context()`, reusing the
      EXACT topology walk (`_walk_chain`/`_pick_neighbor`) the sign-
      finding walk already does, but purely to read each neighbor's own
      osm/here/model values - no Street View/Vision spend. City/state
      come from one more small lookup, `fetch_city_state()`, against
      `bigquery-public-data.geo_us_boundaries.zip_codes` (confirmed live:
      ~0.35 GB per point, the same public boundary dataset
      `find_bad_speed_limit.build_geo_filter_sql`'s zip/county filter
      already uses, just a point-in-polygon lookup instead of a filter).
      **Deliberately on-demand, per row, never eager for the whole
      batch** - a new `GET /speed-limits/precision-sample/<job_id>/segment-context`
      route. Needed the job record to carry `table`/`dataset` (the
      archive dataset for a Compare-launched run is NOT
      `DEFAULT_DATASET`) and a `results_by_id` map of the FULL per-
      segment result (not just the lightweight
      `summarize_segment_result()` row) so this works while the run is
      still RUNNING, before `payload["results"]` exists - both added to
      `_new_precision_job()`/`_append_precision_segment_rows()`.
    - **Table <-> Differences map, both ways** - table row click
      (`focusMapOnSegment()`) flies the Differences map (below, if
      already loaded - a no-op otherwise, not an error) to that point and
      drops a temporary yellow-ring highlight marker; a marker click on
      that map (`highlightPrecisionTableRow()`, wired onto both the
      clustered-circle and real-geometry-line layers) scrolls to and
      briefly flashes the matching row in the live table, when that
      segment happens to be in it. Deliberately NOT a persistent synced-
      selection model (no stored "current segment" state) - each click is
      its own one-shot action, simplest version of "push the list to the
      map and vice versa" that needed no new backend data.
  - **Follow-up, two real bugs from the round above, both caught live**:
    "when I press Context I get something broken that then closes right
    away" and "the map does not draw even after pressing repeatedly on
    Update."
    - **Context closing itself**: root cause - the per-row "Context" link
      opened a hidden `<tr>` below the row, but
      `renderPrecisionSegmentsTable()` fully rebuilds the table's
      `innerHTML` on every ~2s poll tick while the run is live (new
      segments keep arriving), which reset that hidden row back to
      closed every single tick - "closes right away" was literally the
      very next poll. Fixed by removing the expand-row design entirely
      (see the next bullet) in favor of a cache that IS the render
      source of truth: `precisionContextCache[segment_id]` holds the
      loaded (or errored, or absent) result, and
      `precisionContextCellsHtml()` reads straight from it on every
      single render pass - there's no separate "was this open" flag to
      forget to restore, because the content itself is simply always
      drawn from whatever the cache currently holds.
    - **Map not drawing on repeated Update clicks**: root cause - this
      card's cost-confirmation prompt (`#cmp-map-confirm`'s own "Yes, run
      it" button) renders well ABOVE the floating filter panel the
      Update button lives in, easy to never notice - so clicking Update
      again just re-estimates forever rather than ever running
      (confirmed NOT a JS crash: the full render pipeline, including this
      session's marker-cluster/line-threshold changes, was replayed
      against a stubbed Leaflet + a real HTTP origin with synthetic
      `/models/compare/map` responses and completed with zero errors).
      Fixed by making the SAME Update button the user is actually
      clicking become the confirm action too: once an estimate comes
      back, `#cmp-map-update-btn`'s own label changes to "Confirm ~$X -
      click to run" and its `onclick` switches to the confirmed call, so
      repeated clicks on that one button eventually run the query
      regardless of whether the separate badge/button elsewhere was ever
      noticed - verified end-to-end (stubbed network): click 1 returns a
      cost estimate and relabels the button, click 2 on that same button
      runs the confirmed query and renders results.
  - **Follow-up, explicit: "the table still does not include columns i
    asked to add" (the neighbor-context/city-state data above had been
    built as a click-to-expand hidden row, not real columns) and
    "filtering by a column value should be above that column, not in a
    checkbox."** Both addressed by a genuine restructure, not a patch:
    - **City/state, Prev (+-N), Next (+-N) are now real, always-visible
      columns** - each starts as a "Load" link (still on-demand, per row,
      never eager for the whole batch - same cost reasoning as before);
      clicking it populates all three cells for that row at once from the
      one shared fetch. `precisionContextCellsHtml(segId)` is the single
      function that decides what every one of these three cells shows
      (a "Load" link, "Loading...", the real values, or an error badge)
      purely from `precisionContextCache`/`precisionContextLoading`'s
      current state - called fresh on every render, which is also what
      makes a loaded row survive the next poll tick for free (see the
      bug above). Prev/Next show each neighbor's own Model value only
      (closest first), joined by `middot`, with a hover tooltip giving
      that neighbor's street name/segment id/OSM/HERE - kept compact
      since N can be up to 10 per side.
    - **The "only with sign" filter and the "+-N" neighbor-count control
      both moved INSIDE the table's own header**, in a dedicated filter
      row directly above their respective columns (+-N sits above
      Prev, since it governs both Prev and Next and they're adjacent) -
      a plain native checkbox/number input, not a new widget. Since that
      header rebuilds along with the rest of the table on every poll
      tick, `renderPrecisionSegmentsTable()` captures both controls'
      live values (checked state, N) at the TOP of the function - same
      pattern already used for the scroll position - and re-applies them
      in the freshly-built markup, so neither silently resets every ~2s.
  - **Follow-up, explicit: "when showing numbers, include also
    percentage from the right class of items... is 870 higher or lower
    than it should be if the distribution was uniform?"** A raw
    disagreement count per functional class/severity bucket can't answer
    that by itself (FC2 might just be a much bigger class than FC1 to
    begin with) - needed the REAL population behind each bucket, not
    just what's plotted:
    - **By functional class**: `model_library.fetch_functional_class_population()` /
      `lane_library.fetch_lanes_functional_class_population()` - a plain
      `COUNT(*) GROUP BY functional_class` over entry_a's own ENTIRE
      table (speed limits) or `maps.road_segments_<state>` (lanes, which
      has no functional_class of its own - see that module's docstring).
      Confirmed live: ~0.28 GB for the nationwide table, a fraction of
      that per state - cheap enough for no $10 confirm gate, same
      posture as this app's other population-count queries (e.g. the
      RMSE gauges' `domain_counts`). Cached via `bq_cache`, keyed by the
      table's own `modified` timestamp (same invalidation convention
      `model_library._pair_cache_key` already uses). Served by
      `GET /models/compare/fc-population` (both sides of a pair share one
      road network, so only `key_a` is needed).
    - **By severity bucket**: reuses `reportState.pair.histogram` -
      already fetched for the Report (the FULL aggregate across every
      compared segment, not the capped sample) - zero extra query.
    - Both breakdowns now show `count (X% of what's shown)` plus, once
      the population loads, `Yx expected (over-/under-/about
      represented)` - "expected" = what that bucket's count would be if
      the shown total were split proportionally to that bucket's own
      share of the population, computed ONLY over the buckets actually
      present (so a class/bucket the user's own filters already exclude
      entirely never misreads as "under-represented" for simply not
      being there). `renderBreakdown()` renders once immediately with
      plain counts (fast first paint), then again once the population
      fetch resolves.
  - **Follow-up, real question: "'top 1,000 by size' - what do you
    mean? size=length?"** - genuinely ambiguous wording, now fixed in
    all 3 places it appears (`compare_map.html` x2, `_model_library_sidebar.html`):
    "size" meant the disagreement's own magnitude (`abs_diff`, what the
    underlying query's `ORDER BY` actually sorts by), not segment length
    - reworded to "top N by largest disagreement (|diff|)".
  - **Follow-up, real screenshot after a stale deployment got redeployed
    (the fixes above were never actually broken - the live site just
    hadn't picked up that day's pushes yet; always suspect this first
    when a just-pushed fix "still" doesn't show up, before re-debugging
    the same code again) plus four more explicit asks in the same
    message:**
    - **"Don't let me compare a model to itself - remove the model
      selected for A from the list of B and vice versa."**
      `populateModelSelects()` now builds each of `#cmp-model-a`/
      `#cmp-model-b`'s own option list EXCLUDING whatever the OTHER
      select currently holds, and `onModelPickChanged()` (fired by
      either select's `change` event) calls it again so both lists'
      exclusions stay live as the user picks - setting `.value`
      programmatically doesn't fire `change`, so no infinite loop risk.
    - **"You must show [city/state], no click required... minimize my
      need for clicks"** - directly overrides this feature's own earlier
      design (an explicit per-row "Load" link, justified by cost
      caution - see this section's earlier follow-up). City/state AND
      prev/next now auto-fetch for every row as it appears, no click at
      all: `renderPrecisionSegmentsTable()`'s own row-building pass
      collects which segment ids still need a lookup into a `toFetch`
      list (never firing the fetch synchronously mid-render, which would
      recursively re-enter itself), then AFTER the render completes,
      queues each one through `queuePrecisionContextFetch()`. That queue
      is capped at `PRECISION_FETCH_CONCURRENCY` (4) concurrent lookups,
      not fired all at once - segments can arrive in a burst (e.g. the
      very first render of a table that already has dozens of finished
      segments), and each lookup is itself several real BigQuery calls,
      so an uncapped burst would be both a cost spike and a BigQuery
      concurrency spike. A genuine error still shows a clickable "error -
      retry" badge (`retryPrecisionSegmentContext()`) - the one case
      where a click still makes sense, since there's nothing to
      auto-retry against a real failure. Changing the `+-N` input
      (`onPrecisionNeighborNChange()`) invalidates every already-loaded
      row's cache entry and re-queues them all, so a new N actually takes
      effect instead of already-loaded rows silently keeping the old N's
      data forever.
    - **"Where is the place to specify +/- roads before/after?"** - the
      `+-N` control (and the "only with sign" filter) live inside the
      table's own header, which scrolls out of view with the rest of the
      header once you scroll down a long list - genuinely hard to find
      again. Both header rows are now `position: sticky` (one pinned at
      `top:0`, the column-label row right under it at a fixed offset)
      so they stay visible the whole time the table is scrolled.
    - **"Make the table wider"** - an 11-column table doesn't fit this
      app's normal 900px content width (`.wrap`'s own `max-width`)
      without truncating columns. `#rpt-precision-table-wrap` (not the
      whole Quality Checker card - the explanatory text above it stays a
      normal, readable line length) now breaks out of that width via the
      standard "negative margin to the viewport, re-center with an inner
      max-width" pattern (valid here specifically because `.wrap` really
      is centered via `margin:auto`), capped at 1400px so it doesn't
      stretch edge-to-edge on an ultra-wide monitor. The table's own
      scroll box also gained `overflow-x:auto` as a safety net (a very
      small window could still need to scroll sideways) and a taller
      `max-height` (420px, was 260px) since there's more room now.

- **Lanes - the second real model in Archimedes** ("turn on the lanes
  model in the home page... compare lanes models for July and October
  2026, visualize a selected model (fc/state), visualize differences
  between models" - explicit). `HUB_MODELS`'s Lanes card now has an
  `href` (`/lanes`) like Speed Limits' own. **Read `lane_library.py`'s
  own module docstring before touching this** - confirmed live against
  BigQuery, not assumed:
  - **No lanes model registry exists** - no `calc_archive`-style archive
    table, no `calc.model_registry_*` procedures (every "lane" routine in
    `calc.INFORMATION_SCHEMA.ROUTINES` is the production pipeline itself -
    `detect_lanes*`/`prod_lanes*`/`lanes_full_pipeline`, not a
    registry/compare API). Archival is just plain dated table-name
    suffixes in `calc_out`: `lanes_features_<ST>` (live) and
    `lanes_features_<ST>_<YYYY>_<MM>` snapshots. States today: CO, IL,
    NC, ND (not nationwide) - only CO (2026-06+07) and ND (2026-07+10)
    have two dated periods to actually compare yet.
  - **The only comparable metric wired up is `number_of_lanes`**
    (`lanes_features_<ST>`, one row per `here_segment_id`+`direction`) -
    an explicit choice over the other 5 lanes table families (per-lane
    `lane_geom` geometry, traffic-count/speed aggregates, a 17M-row 15-min
    time series for ND alone), which aren't wired into compare/visualize
    here. `here_segment_id` joins 1:1 to `maps.road_segments_<ST>.id`
    (confirmed live) - that table, not any lanes table, is where
    `functional_class`/`shape_geom`/`street_name` live, so every
    fc-filtered or mapped lanes query joins it in.
  - **Reuses model_library.py's `ModelEntry`/`PairResult`/
    `ModelComparisonResult`/`StateEntry`/`PeriodEntry` shapes directly** -
    a lanes "model" is just a `ModelEntry` with a fixed tag
    (`lane_library.LANES_TAG`, since lanes has no per-period tag/variant
    the way speed limits has multiple archived tags) and
    `archived_details_table` pointed at the resolved `lanes_features`
    table. This is deliberate, not incidental: it's what let the Model
    Registry Compare sidebar's EXISTING 4-step flow (state -> period(s)
    -> 2-3 models -> column -> compare, plus the per-pair "plot on map"
    feature) work for lanes with no change to steps 1-3's own logic -
    only a `model_type` picker (new pill row above step 1, "Speed
    Limits"/"Lanes") and a `model_type` param threaded through every
    `/models/*` call, dispatched in `app.py` between the speed-limits
    functions (unchanged) and `lane_library`'s own
    (`list_lanes_states`/`list_lanes_periods`/`list_lanes_tags`/
    `list_lanes_common_columns`/`compare_lanes_pairs`/
    `fetch_lanes_pair_disagreement_map`). `compare_lanes_pairs()` and
    `compare_models()` share the exact same `on_event` protocol and
    output shape, so `app.py`'s `_run_compare_job` (now takes a
    `compare_fn` parameter) and the sidebar's existing polling/rendering
    code need no lanes-specific branching at all.
  - **Every real query this module runs is a plain JOIN it builds
    itself** - unlike `compare_models()`, which has to call the opaque
    `calc.model_registry_compare_models` procedure and therefore can't
    get a pre-flight cost estimate, lanes has no procedure to work
    around, so a dry-run estimate IS always possible here - gated the
    same $10-confirm way every other real ad-hoc query in this app uses
    (`bq_sql_console.COST_CONFIRMATION_THRESHOLD_USD`, reused rather than
    a second threshold). `lane_library._run_cost_gated_query()` is the
    one shared dry-run-then-maybe-run helper every lanes query function
    uses.
  - **`#state`/`#year`/`#month` on `/lanes`, not a `#table`/`#infer_field`
    concept** - a lanes model has no table-dropdown equivalent, so
    "Use this model"/the active-model feed (`setActiveModel`/
    `applyActiveModelToPage` in `_model_library_sidebar.html`) now stores
    `model_type` and explicitly skips touching `#table`/`#infer_field`
    for a lanes active model (it would be a real speed-limits table
    string like `calc_out.speed_limits_US_latest` being forced onto a
    page that was never queried against it - same class of bug the
    earlier "the selected table is not the one shown on the map" fix
    addressed, just for a new model type). `renderPageModelNote()`
    likewise shows nothing on a `#table` page for a lanes active model,
    rather than promising a "show it here"/"filled in below" note the
    page can't actually deliver on.
  - **`/lanes` mirrors `explore.html`'s own map+filters pattern** (map
    card first, filters card second, GET-form full-page-reload
    convention) - state/period/max-functional-class/direction filters,
    a single combined "Period" dropdown (not separate year/month pickers,
    since archived periods are sparse and not a clean year x month
    cross-product) that writes into hidden `#year`/`#month` fields and
    dispatches a synthetic `change` event on them so the sidebar's own
    "manual edit clears the active model" listener still fires. The map
    itself (`lane_library.fetch_lanes_visualize_points()`, via
    `GET /lanes/visualize-data`) has no disagreement to rank by (a single
    model, not a pair) - ordered by functional_class ascending then
    `here_segment_id`, capped (`VISUALIZE_DEFAULT_LIMIT`, 500) since
    returning/rendering every segment in a state (up to ~400K rows) is
    impractical either way; the same $10 cost-confirm gate applies here
    too, shown inline above the map.
  - `Dockerfile`'s `COPY` line needs `lane_library.py` - same "don't
    forget the new module" mistake this file already warns about more
    than once above (`templates/lanes.html` is covered by the existing
    `COPY templates/ templates/` line, no change needed there).
  - **Follow-up, real feedback on the compare modal's own inline map:
    "I need this on a full tab... the visualization is almost useless,
    I need coloring, on-map restriction tools, legend, etc."** Two
    changes, not one - a new standalone page, AND the top nav itself
    becoming model-aware ("the tabs will change with the model selected
    at the home page" - explicit):
    - **The top nav is no longer a fixed 5 links** - `app.py`'s
      `NAV_TABS` (keyed by model type) + `_current_nav_model_type()`
      (infers which model's tabs to show from the current request's path,
      defaulting to `speed_limits` for anything not `/lanes`-prefixed;
      reads the `model_type` query param instead when the path IS the
      shared `/models/compare-map` page) replace the old hardcoded
      `layout.html` nav markup - that template now just loops over
      `nav_tabs` (injected by `_inject_nav_context()`), so a future
      model's tab set is a `NAV_TABS` entry, never a template edit.
      Speed Limits keeps its original 5 (Quality/Explore/Agent/Deploy/
      Run) plus a new 6th, Compare; Lanes gets two, Explore + Compare
      (renamed from "Visualize" once `/lanes` itself became an Explore-
      style raw-data view - see the follow-up below). Both models'
      "Compare" tabs point at the SAME route with a different
      `model_type` query param - one implementation.
    - **`/models/compare-map`** (`compare_map.html`) is the new full
      page - a state -> model A -> model B -> column picker (backed by
      a new `/models/all`, which flattens list_periods+list_tags - or
      their lanes equivalents - across EVERY period for a state, unlike
      the sidebar's own steps which only ever fetch what a narrower
      prior step selected) feeding the SAME `/models/compare/map`
      endpoint the sidebar's inline map already used - no new map-data
      backend needed, just a bigger, better-equipped front end for it.
      `key_a`/`key_b`/`column`/`state` are optional query params: the
      sidebar's compare modal now has an "Open full map" link (opens in
      a new tab, next to "Plot on map") that prefills them so a pair
      already compared there goes straight to its map here; visited
      directly from the nav, the page's own picker starts from scratch -
      nothing is trusted though, since this route runs no BigQuery
      itself and the picker's own fetches / `/models/compare/map`'s
      existing key re-resolution are what actually touch it.
    - **Coloring + legend**: `fetch_pair_disagreement_map()`/
      `fetch_lanes_pair_disagreement_map()` both now add a `diff_bucket`
      field to every point, reusing each module's own existing
      `_diff_bucket()`/`_DIFF_BUCKET_LABELS` (the same buckets their
      compare report's own histogram already shows) - one source of
      truth for what a bucket means, not a second copy of the thresholds
      on the frontend. `compare_map.html` has a fixed color per bucket
      (a yellow-to-red severity ramp) and a legend built from the same
      label lists, excluding the zero/"exact match" bucket - the map's
      own query already guarantees it never appears (disagreements
      only), so that bucket's color/label exist in the frontend's own
      tables only for completeness, never actually rendered.
    - **On-map filter panel**: the fc/min-diff/limit/uncapped (+
      direction, lanes only - a new filter `fetch_lanes_pair_disagreement_map`/
      `/models/compare/map` now accept, with no speed-limits equivalent
      since that model has no per-direction dimension) controls are a
      floating card overlaid on the map itself (standard map-tool
      placement), not squeezed above a 320px canvas the way the modal's
      own inline version still is - clicking "Update" re-runs the same
      cost-estimate-then-maybe-run `/models/compare/map` call.
    - `Dockerfile` needs no change for this follow-up -
      `templates/compare_map.html` is covered by the existing
      `COPY templates/ templates/` line.
  - **Follow-up: "we need a visualization tab, perhaps Explore is the
    one, where we just see the data (different from Quality) - width
    assigned to different fcs, colors assigned to different speed
    limits (or number of lanes). Is this already done somewhere?"**
    Confirmed it wasn't: every existing map in this app (Explore's own
    sample map, Quality's issue map, the sign-checker result map, the
    original Lanes point view) plots points sized/colored by DISAGREEMENT
    magnitude or a flat accent color - none render the real road NETWORK
    styled by a segment's own raw attributes. The one place that already
    draws real segment geometry as a line (`quality.html`'s sign-detail
    mini-map, via `ST_ASGEOJSON(geom)` + a `lineCoords()`-style helper -
    see `precision_sample.py`'s own `segment_geojson` field) is a single-
    observation popup, not a network view - this is what both pages
    below adapt that same geometry-to-Leaflet-coordinates conversion
    into, at a capped, viewport-independent sample (same "capped sample,
    not an exhaustive render" philosophy every map in this app already
    follows, not a new pan/zoom-driven query pattern).
    - **Explore** (`/explore`) gained a `mode` GET param (`mismatches`,
      the original behavior, or `network`) - a real query-string filter
      like every other one on this page, so reloading/bookmarking a mode
      sticks. `quality_metrics.build_network_sample_query()`/
      `fetch_network_sample()` (new, mirroring `build_sample_mismatches_query`'s
      shape but with no metric/magnitude condition at all - there's
      nothing to compare here) return a capped
      (`app.py.NETWORK_SAMPLE_MAX_SEGMENTS`, 1500 - sized larger than
      `PREVIEW_MAX_SEGMENTS` since lines read fine at this volume where
      unclustered point markers wouldn't) sample ordered by
      `functional_class ASC` (major roads first), each row carrying
      `ST_ASGEOJSON(geom)` for real line rendering. `value_field`
      (what colors the line) defaults to the table's own currently-
      configured inferred field rather than adding a second "what to
      color by" selector - the existing Table/Inferred-field pickers do
      double duty. Styled width-by-`functional_class` (1=thickest) and
      color-by-speed-bucket (`<25`/`25-34`/`35-44`/`45-54`/`55-64`/`65+`,
      a fixed blue-to-red ramp) with a legend overlay, same floating-
      panel placement convention `/models/compare-map`'s own legend
      uses. Picking "Network" mode hides the Metric/threshold fields
      (nothing to compare), leaving Table/States in play for both modes.
    - **Lanes' `/lanes` page** (nav-labeled "Explore," see above) was
      ALREADY fetching `functional_class`/`number_of_lanes` per segment
      for its filters - `lane_library.fetch_lanes_visualize_points()`
      now also selects `ST_ASGEOJSON(r.shape_geom) AS geom_geojson`, and
      `lanes.html` draws `L.polyline` (width by functional_class, same
      convention as Explore) colored by a lane-count bucket
      (`1`/`2`/`3`/`4+`, a sequential blue ramp - lighter/fewer lanes to
      darker/more, deliberately NOT the red-for-high severity ramp the
      Compare map's diff buckets use, since more lanes isn't "worse")
      with a matching legend, instead of the flat-teal circleMarker
      points it drew before. A row with no usable line geometry still
      falls back to a point at its centroid rather than silently
      vanishing from the map.
    - `Dockerfile` needs no change for this follow-up either - both
      touched templates are covered by the existing `COPY templates/
      templates/` line, and no new Python module was added.

- `~/Claude/MooveAI/` already exists on the machine this is worked on and
  is where all local checkouts/deployments of this repo live - the repo
  is checked out at `~/Claude/MooveAI/eyalamir-gpts2/`, with
  `~/Claude/MooveAI/keys.env` sitting as a sibling one level above it
  (matches `DEFAULT_KEYS_FILE` in `find_bad_speed_limit.py` and
  `keys.env.example`). Don't `mkdir` it or suggest cloning fresh - assume
  it's already there and just `cd ~/Claude/MooveAI/eyalamir-gpts2` (not
  `~/eyalamir-gpts2` or any other location), then `git pull`.
- Cloud Run deployment: `speed_limit_check/deploy.sh` (see its header and
  README.md's "Deploying to Cloud Run" section). Known values already used
  for this project's deployment: `PROJECT_ID=moove-platform-testing-data`,
  `REGION=us-central1`, `BUCKET_NAME=archimedes-control`,
  `BUCKET_LOCATION=US`, `INVOKER_EMAIL=eyal@moove.ai`. Deployed service
  URL: `https://speed-limit-check-233134271134.us-central1.run.app`.
- **Access model: IAP, live and confirmed working** at
  `https://archimedes.moove.ai`, open to `domain:moove.ai` (everyone at
  the company) - confirmed 2026-09: instant access from an already-signed-in
  Chrome session, a Google sign-in prompt in incognito, and a correct
  "you don't have access" for a personal (non-moove.ai) Google account.
  Devops set this up **simpler than the manual load-balancer/Serverless-NEG
  runbook this file used to describe**: Cloud Run's native `--iap`
  integration, no separate static IP/DNS/managed-cert/NEG/backend-service
  chain needed for a single Cloud Run service. Don't reintroduce
  `--no-allow-unauthenticated` in `deploy.sh` - it would 403 the
  setIamPolicy call IAP itself now owns and abort the script under
  `set -euo pipefail`. Who's actually let in is controlled by
  `roles/iap.httpsResourceAccessor` on the service, not `roles/run.invoker` -
  `gcloud run services proxy` and the direct `.run.app` URL are the
  *pre-IAP* story, not how this is used day to day anymore (`deploy.sh`
  still offers an optional `INVOKER_EMAIL`/`run.invoker` grant as a
  fallback path, but it isn't what gates access once IAP is on).
  **`--iap` itself is alpha-track only as of this writing** (stable and
  beta both reject it) - explicitly decided NOT to use alpha/beta for
  this deploy (not vetted enough), so `deploy.sh`'s `gcloud run deploy`
  is plain stable-track with no `--iap` flag at all, on the theory that
  IAP is a persistent service-level setting a plain deploy doesn't reset
  (same as `--ingress` or other settings it isn't explicitly passed) -
  this is a reasonable but *unverified* assumption, not confirmed via
  gcloud docs or testing, so double-check `archimedes.moove.ai` still
  prompts sign-in after every deploy rather than trusting this blindly.
  If IAP ever needs to be (re-)enabled and the Console's "Security" tab
  isn't used instead, that still requires alpha - there's currently no
  stable-track way to do it from this script.
- **Terraform now owns this project's IAM grants** - bigquery.dataViewer,
  bigquery.jobUser, storage.objectAdmin on the cache bucket,
  secretmanager.secretAccessor, and run.invoker for INVOKER_EMAIL. Run
  `deploy.sh` for this project with `SKIP_IAM_GRANTS=1` going forward -
  without it, the script re-attempts grants Terraform already owns
  (harmless/additive, but noisy: it'll report them as failures needing an
  admin when they're actually already in place via Terraform).
  `deploy.sh` also had a bad role name fixed: `roles/cloudvision.user`
  doesn't exist (Vision ships no `roles/cloudvision.*` predefined role at
  all) - it's `roles/serviceusage.serviceUsageConsumer` now (Vision API
  calls are gated on `serviceusage.services.use` against the quota
  project).
  - **`roles/aiplatform.user` (for Gemini/Vertex AI - see the Custom test
    bullet above) is NOT yet one of the roles Terraform grants** - it's a
    new requirement this app didn't have before, added after Terraform's
    config was last set up for this project, so it isn't inherited for
    free the way the roles above are. Confirmed live: `eyal@moove.ai`
    (this project's day-to-day deployer) got `does not have permission to
    access projects instance [moove-platform-testing-data:setIamPolicy]`
    trying to grant it directly via `gcloud projects
    add-iam-policy-binding` - the same "can create resources, can't set
    IAM policy on the project" gap `deploy.sh`'s own comments already
    describe, not a one-off fluke. This grant needs to come from whoever
    manages this project's Terraform config (add it alongside the roles
    already listed above, for the same `speed-limit-check-runner`
    service account) or from someone who does have IAM-admin rights on
    the project - don't assume the deploying user's own account can
    self-serve this one just because it can for bucket/secret/service-
    account creation. This project's IAM policy also has *conditional*
    bindings already on it (from an unrelated Databricks integration) -
    `gcloud` refuses to add a new binding without an explicit
    `--condition=None`/condition choice once any conditional binding
    exists on the policy, which is why every project-level
    `add-iam-policy-binding` call in `deploy.sh` already carries
    `--condition=None` - don't drop that flag from a new one, `gcloud`
    will just prompt interactively instead of failing cleanly.
