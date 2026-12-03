FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY find_bad_speed_limit.py quality_metrics.py bq_cache.py batch_evaluator.py custom_metrics.py gemini_client.py bq_sql_console.py drive_search.py model_library.py lane_library.py precision_sample.py sign_registry.py adaptive_walk.py bq_writer.py preflight.py road_signs_report.py precision_recalc.py rmse_gauges.py run_maps.py app.py ./
COPY templates/ templates/
COPY static/ static/

# Cloud Run injects PORT; gunicorn binds to it. One worker (the app keeps
# job/progress state in an in-memory dict shared across requests - see
# README.md's Cloud Run deployment section for why this means
# --max-instances=1 at deploy time too) with several threads, since a run
# started by one request continues in a background thread that later
# /status polls need to reach while it's still working.
ENV PORT=8080
EXPOSE 8080
CMD exec gunicorn --bind :$PORT --workers 1 --worker-class gthread --threads 8 --timeout 120 app:app
