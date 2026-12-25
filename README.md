# CSC Play

Play a 15×15 word game against the CSC engines using CSW24 and WESPA scoring.

## Run CSC Play

Requires Python 3.10+ on a POSIX host. Put an authorized CSW24 text file at
`/home/ubuntu/csc-runtime/csw24.txt` and build the executables from their source
repositories. Keep the word list, binaries, and game database outside this checkout.

```sh
mkdir -p /home/ubuntu/csc-runtime/bin
make -C /home/ubuntu/repos/csc-engine build/engine
install -m 700 /home/ubuntu/repos/csc-engine/build/engine /home/ubuntu/csc-runtime/bin/csc-engine
g++ -std=c++20 -O3 /home/ubuntu/repos/csc-arena/arena/greedy_engine.cpp -o /home/ubuntu/csc-runtime/bin/greedy-engine
python3 -m csc_play.server
```

Open `http://localhost:8080` to play. The threaded server listens on
`0.0.0.0:8080` by default. Set `HOST` and `PORT` for a different address,
or use the WSGI callable `csc_play.app:app` with your own server. Use a
managed reverse proxy for TLS and connection limits when hosting it.
`CSC_PLAY_RUNTIME` changes the runtime directory; `CSC_PLAY_WORD_LIST` and
`CSC_PLAY_DB` override the default dictionary and database paths. Set
`DATABASE_URL` to a PostgreSQL connection string (e.g. Neon) to use shared
PostgreSQL storage instead of local SQLite, and `CSC_PLAY_MAX_ENGINE_SLOTS`
(default `2`) to tune concurrent engine subprocesses per container.

## Deploy on Google Cloud Run + Neon

The repository includes a multi-stage `Dockerfile` (building `csc-engine`,
`greedy-engine`, and `akuru-engine` statically into `/csc-runtime/bin/` and
serving `csc_play.app:app` with Gunicorn), a keyless GitHub Actions workflow at
`.github/workflows/deploy-cloud-run.yml` (using Workload Identity Federation),
a one-time GCP bootstrap script at `deploy/setup-wif.sh`, and a direct deploy
script at `deploy/cloud-run.sh`.

1. **Create a Neon PostgreSQL database** at https://neon.tech in a region close to
   your Cloud Run region and copy its **pooled** `DATABASE_URL` connection string.
2. **Upload your authorized `csw24.txt`** to a private Google Cloud Storage bucket
   (never committed to Git or baked into the Docker image). To enable the
   **Akuru** opponent, also upload `csw24.dawg` and `csw24.gaddag` built from
   the exact same word list alongside `csw24.txt` in that bucket (mounted at
   `/data`). If `csw24.dawg` or `csw24.gaddag` is absent, Akuru shows as
   unavailable and the four CSC opponents continue working normally.
3. **Bootstrap keyless GitHub Actions (Workload Identity Federation)** once from
   Google Cloud Shell (https://shell.cloud.google.com):

```sh
GCP_PROJECT_ID=your-gcp-project \
GCS_LEXICON_BUCKET=your-private-bucket \
NEON_DATABASE_URL='postgresql://...' \
REGION=asia-southeast1 \
./deploy/setup-wif.sh
```

   Then add the 4 printed values (`GCP_PROJECT_ID`,
   `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `GCS_LEXICON_BUCKET`)
   as GitHub repository secrets and trigger **Deploy to Cloud Run** in the
   Actions tab.

   Or deploy directly with `gcloud`:

```sh
GCS_LEXICON_BUCKET=your-private-bucket \
DATABASE_URL_SECRET=csc-play-database-url:latest \
REGION=asia-southeast1 \
./deploy/cloud-run.sh
```

### Updating pinned engine binaries

`Dockerfile` compiles `csc-engine`, `greedy-engine`, and `akuru-engine` from
pinned commit SHAs (`CSC_ENGINE_REF` in `csc-arena/csc-engine`,
`CSC_ARENA_REF` in `csc-arena/csc-arena`, `QUACKLE_REF` in `quackle/quackle`,
and `AKURU_REF` in `raditha-codev/akuru`). Changes to `csc-play` deploy
automatically on the next **Deploy to Cloud Run** run; when an engine changes
upstream, bump the corresponding `ARG` SHA in `Dockerfile` and re-run the
workflow.

`akuru-engine` runs as a persistent subprocess pool (up to
`CSC_PLAY_MAX_ENGINE_SLOTS` workers) so it loads the DAWG, GADDAG, and strategy
tables once rather than per move. It applies an internal per-move safeguard
(`CSC_PLAY_AKURU_MAX_MOVE_MS`, default `30000` ms) to avoid hitting adapter or
HTTP request timeouts during deep endgame searches; this is an engine safeguard,
not a per-move game clock rule. Override Akuru asset paths with
`CSC_PLAY_AKURU_DATA_DIR`, `CSC_PLAY_AKURU_DAWG`, and `CSC_PLAY_AKURU_GADDAG`.

Local Docker test (mounting a local `csw24.txt` read-only):

```sh
docker build -t csc-play .
docker run --rm -p 127.0.0.1:8080:8080 \
  --mount type=bind,src=/absolute/path/to/csw24.txt,dst=/data/csw24.txt,readonly \
  csc-play
```

## JSON API

| Method and path | Result |
| --- | --- |
| `GET /api/health` | Runtime readiness |
| `GET /api/opponents` | Configured opponents and their availability |
| `GET /api/games` | Recent game summaries |
| `POST /api/games` | Create with `opponent_id`, `human_goes_first` (boolean or `"random"`), optional integer `seed`, and optional `time_limit_minutes` (5, 10, 15, 20, or 25; default 25) |
| `GET /api/games/{id}` | Game state, including human rack, board, unseen tile counts, and history |
| `POST /api/games/{id}/validate` | Preview `placements` without changing the game |
| `POST /api/games/{id}/move` | Apply a `play`, `exchange`, or `pass` and return state plus the moves played |
| `POST /api/games/{id}/resign` | Resign the game |
| `POST /api/games/{id}/hint` | Suggest a move without changing the game |

Send JSON for game creation, validation, and moves. A play uses
`{"type":"play","placements":[{"row":7,"col":7,"tile":"?","assigned":"A"}]}`;
coordinates are zero-based. Non-blank tiles omit `assigned`. An exchange sends
`{"type":"exchange","tiles":"AB?"}`. A pass sends `{"type":"pass"}`.
The unseen counts combine the tiles in the bag and opposing rack; the API
does not expose the split beyond the two totals. The API has no accounts or
per-user isolation; only expose it to audiences that can share the same games.

## Game timer

`time_limit_minutes` is each player's total for all their moves; there is no
limit on a single move. Only the player to move loses time, and the human clock
keeps running while the page is closed. State includes `clock` (`null` for games
created before timers) with `minutes` and `remaining_ms` for `human` and
`engine`; negative values are overtime. WESPA rules apply: 10 points per minute
or part minute of overtime, deducted when the game ends, and a loss at 10
minutes over. An engine failure does not cost the human any time.

## Add an opponent

Set `CSC_EXTRA_ENGINES_JSON` to an object keyed by opponent ID, for example
`{"custom-bot":{"name":"Custom Bot","command":["/absolute/path/to/bot-wrapper"]}}`.
Only configure trusted executables; commands are never taken from API requests.
The executable reads `BAG_COUNT RACK_OR_DASH UNSEEN_OR_DASH` and 15 board
rows on stdin. It writes one flushed line to stdout:
`ACTION ROW COL H|V TILES [SCORE]`. Use `M` for placement, `E` (or `X`)
for exchange, or `P` with a dash for pass. Lowercase letters are assigned
blanks and dots are play-through markers in a placement. The optional engine
score is ignored; CSC Play independently validates and scores the move.
In timed games the engine's response time is charged to its clock.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

The real-engine tests use the default runtime assets outside this repository.
