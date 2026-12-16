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
`CSC_PLAY_DB` override the default dictionary and database paths.

## JSON API

| Method and path | Result |
| --- | --- |
| `GET /api/health` | Runtime readiness |
| `GET /api/opponents` | Configured opponents and their availability |
| `GET /api/games` | Recent game summaries |
| `POST /api/games` | Create with `opponent_id`, `human_goes_first` (boolean or `"random"`), and optional integer `seed` |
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

## Add an opponent

Set `CSC_EXTRA_ENGINES_JSON` to an object keyed by opponent ID, for example
`{"akuru":{"name":"Akuru","command":["/absolute/path/to/akuru-wrapper"]}}`.
Only configure trusted executables; commands are never taken from API requests.
The executable reads `BAG_COUNT RACK_OR_DASH UNSEEN_OR_DASH` and 15 board
rows on stdin. It writes one flushed line to stdout:
`ACTION ROW COL H|V TILES [SCORE]`. Use `M` for placement, `E` (or `X`)
for exchange, or `P` with a dash for pass. Lowercase letters are assigned
blanks and dots are play-through markers in a placement. The optional engine
score is ignored; CSC Play independently validates and scores the move.

## Verify

```sh
python3 -m unittest discover -s tests -v
```

The real-engine tests use the default runtime assets outside this repository.
