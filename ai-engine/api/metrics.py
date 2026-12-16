"""Metrics for the single, threaded game worker. Never label by player or game ID."""
from time import perf_counter

from flask import Response, g, request
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, ProcessCollector, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST

from models.production_models import MODELS


def install_metrics(app, sessions, default_id, training, benchmark, elo):
    registry = CollectorRegistry()
    ProcessCollector(registry=registry)
    requests = Counter("chess_http_requests", "Completed HTTP requests", ["endpoint", "status"], registry=registry)
    latency = Histogram("chess_http_duration_seconds", "HTTP duration", ["endpoint"], registry=registry)
    moves = Histogram("chess_ai_move_seconds", "Time in Game.ai_move", ["model", "strategy"],
                      buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2, 4, 8, 15, 30, 60), registry=registry)
    failures = Counter("chess_ai_move_errors", "Exceptions from Game.ai_move", registry=registry)
    inflight = Gauge("chess_ai_moves_in_progress", "Concurrent AI moves", registry=registry)
    Gauge("chess_game_sessions", "Resident game sessions excluding the default board",
          registry=registry).set_function(lambda: max(0, len(sessions) - int(default_id in sessions)))
    jobs = Gauge("chess_job_running", "Worker-reported job state", ["kind"], registry=registry)
    jobs.labels("training").set_function(lambda: int(training["is_training"]))
    jobs.labels("benchmark").set_function(lambda: int(benchmark["running"]))
    jobs.labels("elo").set_function(lambda: int(elo["is_running"]))

    @app.before_request
    def begin_request():
        g.metric_start = perf_counter()

    @app.after_request
    def record_request(response):
        if request.endpoint not in ("metrics", "health") and hasattr(g, "metric_start"):
            endpoint = request.endpoint or "unmatched"
            requests.labels(endpoint, str(response.status_code)).inc()
            latency.labels(endpoint).observe(perf_counter() - g.metric_start)
        return response

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), content_type=CONTENT_TYPE_LATEST)

    @app.get("/healthz")
    def health():
        return {"status": "UP"}

    def measured_move(game, side):
        bot = getattr(game, "ai_white" if side else "ai_black", None)
        strategy = getattr(bot, "default_strategy", None)
        model = getattr(bot, "model_id", None)
        if strategy == "stockfish":
            model = "stockfish"
        elif model not in MODELS:
            model = "other"
        if strategy not in ("model", "mcts", "stockfish", "pure_model", "tactical", "hybrid"):
            strategy = "other"
        with inflight.track_inprogress(), failures.count_exceptions(), moves.labels(model, strategy).time():
            return game.ai_move(side)

    return measured_move
