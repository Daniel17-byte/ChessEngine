# CSV DaniBot Training

Train a candidate directly from a `FEN,Move` CSV.

## Input format

Expected columns:

```csv
FEN,Move,Result,GameId
```

`Result` is optional but strongly recommended: it is the value-head target. Without
it the value head cannot be trained and is disabled automatically (see Notes).
Regenerate a CSV that has it with:

```bash
python main.py dataset pgn-to-csv \
  --input-pgn data/raw/lichess_2200plus.pgn \
  --output-csv lichess_2200plus_fen_move_result.csv \
  --skip-unfinished
```

The trainer supports:

- SAN moves, like `e4`, `Nf3`, `Qxd5`
- UCI moves, like `e2e4`, `g1f3`

The default input is `data/labeled/lichess_2500plus_sf_labeled.csv`. Use `--csv` to select another file.

## Main training command

```bash
source venv/bin/activate
python main.py train csv \
  --csv lichess_2200plus_fen_move.csv \
  --epochs 5 \
  --chunk-size 8192 \
  --batch-size 384 \
  --checkpoint-every-chunks 50 \
  --progress-every-chunks 10
```

## Resume after interruption

```bash
source venv/bin/activate
python main.py train csv --csv lichess_2200plus_fen_move.csv --resume
```

Resume state is stored in:

- `models/checkpoints/danibot2500_sf_resume.pt`

## Quick smoke test

```bash
source venv/bin/activate
python -m scripts.csv_training_smoke
```

This runs on a tiny subset of rows and saves smoke artifacts in `models/checkpoints/`.

## Validation

A fraction of whole *games* (not random rows) is held out via `--val-fraction`
(default `0.01`). Holding out whole games matters: consecutive CSV rows are
positions from the same game, so a random row split would leak near-identical
positions into validation and report inflated accuracy.

After each epoch the trainer prints held-out loss, top-1 and top-5 accuracy, and
warns when the train/val top-1 gap exceeds 5pp. The best-validation-loss weights
are saved alongside the final model as `models/experimental/danibot2500_sf_best.pth` — prefer that file for
play, since the last epoch is not necessarily the strongest.

New exports contain a stable `GameId` derived from the initial position and move
sequence. Validation assignment uses that ID, so reordering rows does not move a
game between splits. Legacy files without `GameId` still use a best-effort ply
boundary heuristic; regenerate them for reliable validation. Positions shared by
different games can still overlap between splits; this is not position-level deduplication.
Rows with an unknown/missing result are skipped when value training is enabled.

### Checkpoint compatibility and safe resume

Version 2 checkpoints fingerprint the CSV and move mapping and verify the training
configuration before loading. They preserve optimizer, Torch RNG and AMP scaler
state. Chunk shuffling is seeded per epoch; resuming reconstructs the same stream
and skips committed chunks *after* shuffling. This may spend time re-encoding the
already-consumed prefix, but does not skip or repeat training examples. Exact
numerical equivalence is tested on CPU; GPU kernels can be nondeterministic.

Checkpoints and weight files are each saved atomically. Old checkpoints are refused
rather than silently resumed with incompatible ordering. Keep old artifacts and
start a new run using `--no-resume` and **new model/checkpoint paths**; `--no-resume`
still loads existing weights if the selected model path already exists.

The dataset hash is calculated once at startup. Do not modify the dataset during a
run. Interrupted runs use the most recent committed checkpoint. This release does
not implement saving an in-flight batch when a process is terminated.

## Useful flags

| Flag | Default | Effect |
| --- | --- | --- |
| `--val-fraction` | `0.01` | Fraction of games held out; `0` disables validation |
| `--legal-mask` | off | Restrict the policy softmax to legal moves, matching inference. Sharper policy, extra CPU per position |
| `--label-smoothing` | `0.05` | Softens the single-move target — several moves are usually reasonable |
| `--shuffle-buffer` | `16` | Chunks mixed before batching, so a batch spans many games |
| `--prefetch` | `3` | Chunks encoded ahead on a loader thread, overlapping encode with training |
| `--warmup-steps` / `--min-lr` | `500` / `1e-5` | Per-step warmup + cosine decay (clamped to ≤10% of the run) |
| `--amp` | CUDA only | fp16 on CUDA. On MPS, bf16 autocast measured ~35% *slower*, so it is opt-in |

## Notes

- The policy head is trained from the CSV move.
- The value head is trained on the game result from the side-to-move's perspective
  when the CSV has a `Result` column. If it does not, the value loss is switched
  off entirely rather than regressed toward `0` — an all-zero target actively
  teaches the network that every position is a draw, which makes the value output
  useless to MCTS.
- Final model defaults to `models/experimental/danibot2500_sf.pth`, compatible with `ChessAI`;
  the best-validation checkpoint is `models/experimental/danibot2500_sf_best.pth`.

## Run from Admin

Select **CSV supervised training**, a CSV from the ai-engine root, batch size and
epoch count. Quick check defaults to at most 512 training rows per epoch. Tiny
datasets may have no validation rows; this checks execution, not playing strength.

Each CSV run creates outputs/training_runs/<run_id>/ with model.pth, resume.pt, output.log,
run.json, and model_best.pth when validation improves. The active danibot.pth is
not overwritten. Admin can resume stopped or failed CSV runs using their saved
configuration and paths. Missing checkpoints and unknown/completed workers are
rejected. Compatibility is checked by the trainer before loading; failure details
are saved in the run history.

GET /api/admin/training/datasets lists available datasets.
GET /api/admin/training/runs returns the last 50 runs, persisted across restarts.
Managed jobs use durable supervision and a shared POSIX lock (see below). Legacy
jobs without a process receipt still appear as unknown after restart. Legacy trainers receive history
entries but retain their existing model output paths.

--json-metrics emits structured training and validation events, persisted by the
Admin worker and forwarded through live status updates.

## Resume and comparison in Admin

Use **Resume checkpoint** on a stopped/failed CSV run. This reuses the original
epoch budget, dataset, batch size and row limit; it does not extend training.
The attempt count increases and output.log is appended. Old/incompatible
checkpoints are rejected by the trainer without falling back to a fresh model.

Validation curves are persisted with the run, limited to the latest 2000 metric
events. Replayed events replace points at the same phase/epoch/row count. Select
run A and run B under **Compare CSV runs** to plot validation loss and top-1.
Only validation events with actual held-out rows are plotted. Comparisons across
different datasets/splits are not evidence of model improvement.

POST /api/admin/training/runs/<id>/resume resumes a run;
GET /api/admin/training/runs/<id>/metrics returns its metric series.

## Active model and rollback

The Admin **Active model** section can promote the best-validation or final weights
from a completed CSV run. Promotion verifies the checkpoint's move-mapping hash,
loads the weights strictly into ChessNet, checks finite tensors and a forward pass,
then creates a content-addressed snapshot under model_registry/. The active/previous
manifest is replaced atomically; the legacy danibot.pth is preserved.

On the first promotion, an existing valid danibot.pth is snapshotted for rollback.
If no previous weights exist, rollback is unavailable. Model switching is blocked
while the API reports training in progress. External CLI jobs are not coordinated
by this lock. A registered snapshot is separate from files rewritten by trainers.

New ChessAI instances use the registered model; existing games retain their loaded
weights. Model compatibility is not evidence of playing strength: use a controlled
benchmark before promotion. A malformed registry or damaged registered snapshot
fails explicitly rather than selecting different weights silently.

GET /api/admin/models shows active/previous metadata.
POST /api/admin/models/promote accepts run_id and variant (best/final).
POST /api/admin/models/rollback restores the previous snapshot.
These endpoints inherit the existing Admin gateway/authentication setup; this
change does not add a separate authentication layer to the Python API.

## Paired policy benchmark

Admin's **Candidate vs active model** runs a completed CSV candidate against a
frozen snapshot of the active model. Select best/final, 1–12 opening pairs and
a ply cap. Each starting position is played twice with candidate colors swapped.
Choose policy-only (one legal-move-masked policy forward pass per move) or MCTS
with a fixed simulation budget. Both sides use deterministic CPU execution and
one Torch thread. This evaluates the chosen protocol, not every production strategy.

Reports persist in outputs/benchmark_runs/<id>/report.json and include both model hashes,
mapping/source hashes, library versions, exact starting positions, UCI move
sequences and move timings. The API saves history/status and supports stopping.
Completed games are saved after each game, so cancellation can leave an incomplete
color pair. Managed processes from an earlier API instance are recovered from their receipts;
older processes without receipts remain unknown.

Ply-capped games are unscored, never silently counted as draws. Score uses only
finished games and can be biased by truncation; the small fixed opening suite
is a diagnostic, not statistical evidence of improvement or an Elo rating.
No model is promoted automatically. Admin model switches check the engine guard;
managed training, benchmarks and Elo reserve the shared engine lock. External
CLI jobs remain outside this guard.

CLI example (use separate report paths):

```sh
python main.py evaluate compare --candidate candidate.pth --baseline baseline.pth \
  --mapping resources/move_mapping.json --pairs 4 --max-plies 200 --output report.json
```

Endpoints: GET /api/admin/benchmarks, POST /api/admin/benchmarks/start,
POST /api/admin/benchmarks/stop, GET /api/admin/benchmarks/<id>/report.

## MCTS and paired uncertainty (protocol v2)

Add `--mode mcts --simulations 64` to the benchmark CLI, or select MCTS in Admin.
The API accepts 1–256 simulations per move; the UI offers practical presets. Both
models receive the same budget. Root noise and tree reuse are disabled, and each
model's evaluation cache/tree is reset before every game. Reported timings include
encoding and inference/search; timing itself is not deterministic.

The fixed suite now includes 12 legal starting positions, each tested with both
colors. Reports identify each opening pair and include a separate paired score.
Only pairs with both games finished and scored enter that statistic. With at least
four such pairs, a seeded percentile bootstrap (2000 resamples, 2.5%/97.5% empirical
quantiles) reports an interval. Capped/incomplete pairs are counted as excluded.

This interval describes variation among the observed opening pairs. Curated
openings, small samples and exclusion of capped games limit interpretation; a
zero-width interval can occur when all observed pair scores agree and is not proof
of zero uncertainty about general playing strength. There is no Elo conversion or
automatic promotion rule. Historical v1 reports remain readable.

## Durable process supervision (macOS/Linux)

New Admin jobs run through job_supervisor.py in a detached session. The supervisor
records process.json and process.log inside each run directory, independently of
the API process. Restarting only the API does not terminate the trainer. The
original API continues parsing stdout through a file-backed stream while alive.

A shared job_runtime/engine.lock and per-run process.lock use POSIX flock. Lock
descriptors are inherited by the supervisor and job, preventing another managed
training/benchmark job from starting while the resource is held. This coordinates
API workers on the same host/filesystem; it is not a distributed scheduler.
The Elo estimator also reserves this lock until its worker finishes cleanup.
Externally started CLI jobs remain outside this guard.

After restart, status/history endpoints inspect receipts. Finished jobs recover
completed/failed/stopped status; a missing owner lock with an unfinished receipt
is marked interrupted. The CSV resume button supports interrupted runs. Legacy
jobs with no receipt remain unknown. Stop requests create a per-run stop.request
file; the supervisor signals its own child process group and escalates after five
seconds. The API never signals a saved PID.

process.log is authoritative across API restarts. output.log is only a mirror
while the API reader is alive. Recovery imports complete CSV metric lines from the
final 1 MiB of the process log during running jobs and at completion; older events
remain in the full log and previously persisted series. Invalid/incomplete events
are skipped, and unchanged snapshots do not rewrite metadata. Recovered status
includes epoch progress, metrics and the original start time through REST and the
initial WebSocket event. Benchmarks recover summaries from report.json. The UI polls status as a
fallback when no API thread remains to emit WebSocket events.

This recovers from API restarts, not loss of the supervisor/host. If the supervisor
is killed while its child survives, the inherited resource lock continues to
block overlapping jobs; file-based stop requires the supervisor to be alive.
A full host restart interrupts the job; resume uses the last committed checkpoint.

The live log reader buffers incomplete lines, including split UTF-8 characters,
before parsing metrics. On exit it also delivers a final line without a newline.
Resume offsets count bytes, so previous non-ASCII diagnostics are skipped correctly.

## Local and Docker connectivity

The AI service listens on port 5050 using Gunicorn with debug/reloader disabled. Compose
publishes localhost:5050 to container port 5050, and the gateway uses
http://ai-engine:5050 internally. This matches the Admin WebSocket default of
http://localhost:5050; Admin REST requests still use the gateway on port 8080.
The previous Compose host port 5001 no longer applies. Recreate the AI and gateway
containers after rebuilding to apply this configuration. The configured server does not replace HTTPS, network controls or deployment testing.

## Elo worker lifecycle

The legacy Elo estimator accepts 1–100 games per level and levels 0–20. It reserves
the same engine lock as managed training/benchmarks before starting its thread.
Stop requests set a cancellation event; the UI continues to show the worker as
running until its engines have closed. Cancellation is checked between moves and
after the current model/Stockfish call returns. Cancelled games are not scored and
cancellation does not produce a final Elo estimate. Engine cleanup and lock release
also run on errors, including failure to initialize Stockfish.

Use STOCKFISH_PATH to select an executable, or put stockfish on PATH. Common macOS
and Linux locations are tried as fallback. This does not install Stockfish.

Unlike managed CSV training, Elo remains an in-process worker: it has no restart
recovery, persistent run history, or cross-worker stop routing. Use one API worker
for its controls. The legacy level-to-Elo interpolation remains a heuristic,
not a calibrated strength estimate. Prefer paired benchmark reports for comparing
candidates.

Elo games still in progress after 150 plies are counted as capped, not draws.
Only finished games contribute to the score (wins plus half the draws divided by
scored games). Each level reports capped and scored_games, and win_rate is null
when no games are scored. Such levels do not trigger early termination or enter
the Elo interpolation. If every level is unscored, estimated_elo stays null.
Results update after each game; cancellation preserves finished games but never
scores the interrupted one. Excluding capped games can bias the estimate.

Failure to configure Stockfish's skill level or a missing/illegal engine move now
fails the evaluation explicitly, rather than substituting a different move or
silently evaluating at another skill setting. Admin labels the result heuristic
and shows unfinished games separately from draws.

## Reproducible dataset audit

Run from ai-engine (no PyTorch/GPU required by the auditor):

```sh
./venv/bin/python main.py dataset audit lichess_2200plus_fen_move.csv \
  --max-rows 20000 --output outputs/reports/legacy_2200_prefix.json
./venv/bin/python main.py dataset pgn-to-csv \
  --input-pgn data/raw/lichess_2500plus.pgn --output-csv pilot_2500_result_gameid.csv \
  --move-format uci --max-games 200 --skip-unfinished --progress-every 0
./venv/bin/python main.py dataset audit pilot_2500_result_gameid.csv \
  --move-format uci --output outputs/reports/pilot_2500.json
```

Omit --max-rows for a full audit. The report marks prefix scans explicitly and
records the full source SHA-256, mapping SHA-256, seed and split fraction.
The default seed 1234 and validation fraction 0.01 match the trainer. The split
function is shared with training. Legacy CSVs without GameId have an unknown
split in this report; the auditor does not claim the heuristic split is reliable.

Checks cover malformed rows, invalid board states, illegal/unmapped moves, missing
or unknown results, empty GameIds, contradictory results for the same GameId,
duplicates and shared train/validation positions. policy_usable counts legal,
mapped examples independently of results; value_usable also requires a known
result. eligible_split_rows excludes unknown results when a Result column exists,
matching trainer filtering. Boards are checked more strictly than the current
trainer with python-chess is_valid().

Position comparison ignores FEN clocks and retains pieces, turn, castling and
legal en-passant rights. Shared openings can occur even with different GameIds;
they are reported without automatically removing examples. Duplicate examples
require the same normalized position, UCI move and result. SQLite indexes live
in a temporary directory to avoid retaining all positions in RAM. Inputs are
read-only; the JSON report is replaced atomically.

The generated pilot contains 200 games / 18,030 valid positions. With the default
split it has 17,928 training rows and 102 validation rows, with six shared
positions. It is a workflow pilot, not an independent test set or a representative
strength benchmark. The first 20,000 legacy rows were legal/mapped but had neither
Result nor GameId. Reports are saved in dataset_reports; the generated pilot CSV
is ignored by Git and appears in Admin's root-level dataset list.

## Separate train, validation and test sets

```sh
./venv/bin/python main.py dataset prepare pilot_2500_result_gameid.csv \
  --output-dir data/processed/prepared_datasets/pilot_2500_v1
```

The output directory must not exist. Preparation validates every input row and
refuses conflicting results, pre-partitioned inputs or any empty output split.
It publishes a complete directory only after success. The manifest records source
and mapping hashes, output hashes, fractions, counts and filtering rules.

Default assignment is deterministic by GameId: 10% validation, 10% test, remaining
80% training (actual proportions depend on game hashes). Each game stays in one
set. Within each split, identical position/move/result examples are deduplicated;
positions seen in train are removed from validation and test, then positions in
remaining validation are removed from test. Position identity uses the same
clock-independent FEN key as the auditor. Filtering changes the evaluation
distribution and can remove shared opening lines; it is not a general guarantee
of statistical independence or playing strength.

The bundle includes train.csv, validation.csv, test.csv, development.csv (train
plus validation), and manifest.json. The trainer now respects an explicit Split
column: train and validation rows keep their assignments regardless of --seed or
--val-fraction, and test rows are never consumed by training or epoch validation.
Keep --val-fraction positive to enable epoch validation; zero still disables it.
Use development.csv, not train.csv, when validation is desired. The implicit split
for legacy CSVs is unchanged, and dataset hashes still protect resume contracts.

The local pilot has 14,309 train positions (163 games), 1,115 validation positions
(14 games), and 1,807 test positions (23 games), with zero shared normalized
positions. Deduplication/purging removed 799 rows. Its development.csv was copied
to pilot_2500_prepared.csv for Admin selection; the test file remains outside the
root-level selector. Admin labels prepared splits explicitly. A copy of the
manifest is tracked in outputs/reports/pilot_2500_prepared_manifest.json.

A real CPU smoke run consumed 32 training and 32 validation positions, enabled
the value head, and saved isolated weights/checkpoint under the system temporary
directory. No live weights changed. This is an integration check only. The test
set has not been used for checkpoint selection or evaluated; a dedicated held-out
evaluation command and a larger representative experiment remain to be added.

## Administrator access and persistent Docker state

All `/api/admin` REST routes require a server-verified administrator session,
except the session endpoint used to unlock the panel. Socket.IO connections also
require that session. Ordinary user login alone does not grant administrator
access. This is a separate installation-level credential, not per-user roles.

A local key has been generated in `ai-engine/.admin-token` with owner-only file
permissions. It is ignored by Git and excluded from the Docker build context.
Open that local file to obtain the key and enter it in the Admin unlock form;
the UI clears the input after login and does not store the key in browser storage.
On another installation, generate at least 32 random characters in that file.
The API also accepts `CHESS_ADMIN_TOKEN`, or `CHESS_ADMIN_TOKEN_FILE` for a file
at a different location. Missing/short credentials leave Admin locked.

Compose mounts the key using a Docker secret. Local Python startup reads the
same `.admin-token` by default. Sessions use a signed HttpOnly, SameSite=Strict
cookie and expire after eight hours. Lock Admin clears the cookie and disconnects
its sockets; socket connections also expire at the session deadline. Rotating the
key requires restarting the API and invalidates existing signed sessions.

Use the same hostname consistently for UI, gateway and socket service (for
example localhost throughout). Default allowed origins are localhost:3000 and
127.0.0.1:3000; configure CHESS_ADMIN_ORIGINS for another deployment. Use HTTPS
and CHESS_SECURE_COOKIES=1 outside local development. This change protects Admin;
it is not a full audit or replacement of ordinary user/account authorization.

Compose now stores training_runs, benchmark_runs, model_registry and job_runtime
in named volumes. These survive container replacement; removing volumes (for
example with `docker compose down -v`) deletes that state. Back up these volumes
and keep the training datasets available for checkpoint resume. Existing host
run/model directories are not automatically imported into the volumes: back up
and migrate them deliberately before switching an existing installation. No
containers or volumes were recreated during this change.

The AI port is published on loopback only. Host virtual environments, compiled
macOS extensions, local credentials and generated run directories are excluded
from its Docker image. Data/checkpoint durability is separate from process
survival: restarting the container terminates its jobs, which may then require
resume from a committed checkpoint.

These volumes cover managed CSV candidates and their checkpoints. Legacy CLI
trainers that write directly to /app/danibot.pth or /app/checkpoints are not moved
into these volumes by this configuration; configure persistent output paths for
those workflows separately.

## HTTP and WebSocket server

Install requirements, then run on macOS/Linux:

```sh
./venv/bin/python serve.py
```

This binds to 127.0.0.1:5050. Docker runs the same entry point with
`--bind 0.0.0.0:5050`, behind the loopback host port mapping. `python -m api.app` also
hands off to this launcher. Gunicorn 27.0.1 and simple-websocket 1.1.0 are explicit
requirements. The container uses Python 3.11, which supports hashlib.file_digest
used by checkpoint identity checks (Python 3.10 did not).

The checked-in gunicorn.conf.py uses one gthread worker with 32 threads, no preload,
a 120-second worker timeout and a 15-second graceful shutdown timeout. PyTorch
loads in the worker after fork. Do not increase the process count without moving
in-memory games, sessions and Elo controls to shared storage and coordinating
Socket.IO workers. Each open WebSocket uses thread capacity; this configuration
has not been load-tested. The machine-global Gunicorn control socket is disabled.

This follows Flask-SocketIO's supported threaded Gunicorn deployment:
https://flask-socketio.readthedocs.io/en/stable/deployment.html

The real gateway integration script passed against this server for authenticated
REST, WebSocket, polling and logout. Its server log and graceful shutdown had no
tracebacks or previous Werkzeug start_response assertions. The Docker image itself
has not been built/run here, and browser UI and load testing remain outstanding.

### Dispozitiv explicit pentru training

Trainerul acceptă `--device auto` (implicit), `--device cpu`, `--device mps` sau
`--device cuda`. Aceeași alegere este disponibilă în Admin pentru antrenarea CSV și
este salvată în configurația rulării. Pentru macOS cu MTLCompilerService indisponibil,
folosește CPU; opțiunea `CHESS_INFERENCE_DEVICE` controlează separat jocul contra AI.
O alegere explicită MPS/CUDA indisponibilă produce eroare, fără fallback ascuns.

Validarea locală din 8 decembrie 2026: 128 poziții train / 128 validation, o epocă pe
CPU, checkpoint și best model salvate, apoi încărcarea checkpoint-ului complet.
Aceasta este o verificare tehnică, nu o evaluare a forței modelului.
