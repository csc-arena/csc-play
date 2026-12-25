import json
import logging
import mimetypes
import os
import re
import secrets
import time
from collections import Counter
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from threading import BoundedSemaphore

from .adapters import DEFAULT_AKURU_MAX_MOVE_MS, RUNTIME, EngineError, opponents
from .referee import LETTERS, TIME_LIMITS, Game, IllegalMove, Move, Placement, load_words
from .store import REPO, open_store

LOG = logging.getLogger(__name__)
STATIC = REPO / "static"
GAME_PATH = re.compile(r"/api/games/([0-9a-f]{32})(?:/(validate|move|resign|hint))?")
MAX_BODY = 16 * 1024


class APIError(ValueError):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status = status
        self.details = details


def request_data(env):
    if env.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower() != "application/json":
        raise APIError(415, "Content-Type must be application/json")
    try:
        length = int(env.get("CONTENT_LENGTH") or 0)
    except ValueError as exc:
        raise APIError(400, "Invalid Content-Length") from exc
    if length > MAX_BODY:
        raise APIError(413, "Request body too large")
    if length <= 0:
        raise APIError(400, "A JSON object is required")
    try:
        data = json.loads(env["wsgi.input"].read(length))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise APIError(400, "Invalid JSON body") from exc
    if not isinstance(data, dict):
        raise APIError(400, "A JSON object is required")
    return data


def placements(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 7:
        raise IllegalMove("Provide between one and seven placements")
    cells = []
    for cell in value:
        if not isinstance(cell, dict):
            raise IllegalMove("Each placement must be an object")
        row, col, tile = cell.get("row"), cell.get("col"), cell.get("tile")
        assigned = cell.get("assigned")
        if type(row) is not int or type(col) is not int:
            raise IllegalMove("Row and column must be integers")
        if not isinstance(tile, str) or len(tile) != 1 or tile not in LETTERS:
            raise IllegalMove("Tile must be A–Z or ?")
        if tile == "?":
            if not isinstance(assigned, str) or not re.fullmatch(r"[A-Z]", assigned):
                raise IllegalMove("A blank needs an assigned letter A–Z")
            tile = assigned.lower()
        elif assigned is not None:
            raise IllegalMove("Only blanks can have an assigned letter")
        cells.append(Placement(row, col, tile))
    return tuple(cells)


def human_move(data):
    kind = data.get("type")
    if kind == "play":
        return Move("play", placements(data.get("placements")))
    if kind == "exchange":
        tiles = data.get("tiles")
        if isinstance(tiles, list) and all(isinstance(tile, str) and len(tile) == 1 for tile in tiles):
            tiles = "".join(tiles)
        if not isinstance(tiles, str):
            raise IllegalMove("Exchange tiles must be a string or an array of tiles")
        return Move("exchange", tiles=tiles)
    if kind == "pass":
        return Move("pass")
    raise IllegalMove("Move type must be play, exchange, or pass")


def summary(saved):
    game = saved.game
    return {
        "id": saved.id, "opponent_id": saved.opponent_id, "opponent_name": saved.opponent_name,
        "status": game.status, "reason": game.reason, "winner": game.winner,
        "scores": {game.player(i): score for i, score in enumerate(game.scores)},
        "turn": len(game.history) + 1 if game.status == "active" else None,
        "current_player": game.player(game.seat) if game.status == "active" else None,
    }


def clock(game):
    if not game.clock:
        return None
    now = time.time()
    return {"minutes": game.clock["minutes"],
            "remaining_ms": {game.player(i): round(game.remaining(i, now) * 1000) for i in (0, 1)}}


def state(saved):
    game = saved.game
    unseen = Counter(game.unseen(game.human_seat))
    last = next((move for move in reversed(game.history) if move["type"] == "play"), None)
    return {
        **summary(saved),
        "board": game.board, "human_rack": game.racks[game.human_seat],
        "bag_count": len(game.bag), "opponent_rack_count": len(game.racks[1 - game.human_seat]),
        "unseen_tile_counts": {letter: unseen[letter] for letter in LETTERS},
        "human_goes_first": game.human_seat == 0,
        "scoreless_turns": game.scoreless_turns, "history": game.history_entries(),
        "last_move": last["placements"] if last else [],
        "last_move_player": last["player"] if last else None,
        "clock": clock(game),
    }


class PlayApp:
    def __init__(self, *, runtime=RUNTIME, db_path=None, database_url=None, word_list=None,
                 extra_engines=None, max_engine_slots=2, akuru_data=None, akuru_dawg=None,
                 akuru_gaddag=None, akuru_max_move_ms=DEFAULT_AKURU_MAX_MOVE_MS):
        runtime = Path(runtime).resolve()
        word_list = Path(word_list or runtime / "csw24.txt").resolve()
        if runtime.is_relative_to(REPO) or word_list.is_relative_to(REPO):
            raise ValueError("Runtime assets must be outside the repository")
        self.store = open_store(db_path or runtime / "csc-play.db", database_url=database_url)
        self.word_list = word_list
        slots = max(1, int(max_engine_slots))
        self.opponents = opponents(
            runtime, word_list, extra_engines,
            akuru_data=akuru_data, akuru_dawg=akuru_dawg, akuru_gaddag=akuru_gaddag,
            akuru_max_move_ms=akuru_max_move_ms, akuru_max_workers=slots,
        )
        self.engine_slots = BoundedSemaphore(slots)

    def words(self):
        if not self.word_list.is_file():
            load_words.cache_clear()
            raise APIError(503, f"CSW24 word list not found at {self.word_list}")
        try:
            return load_words(self.word_list)
        except (OSError, ValueError) as exc:
            raise APIError(503, f"CSW24 word list is unreadable or invalid at {self.word_list}") from exc

    def opponent_list(self, words_ready):
        return [{"id": key, "name": engine.name, "available": words_ready and engine.available}
                for key, engine in self.opponents.items()]

    def engine_move(self, opponent_id, game):
        engine = self.opponents.get(opponent_id)
        if not engine or not engine.available:
            raise APIError(503, "The opponent engine is not available")
        if not self.engine_slots.acquire(blocking=False):
            raise APIError(503, "The engines are busy; try again")
        try:
            return engine.move(
                game.board, game.racks[game.seat], len(game.bag), game.unseen(game.seat),
                seed=game.seed, turn=len(game.history), seat=game.seat,
                own_score=game.scores[game.seat], opp_score=game.scores[1 - game.seat],
                scoreless_turns=game.scoreless_turns,
            )
        except EngineError as exc:
            raise APIError(502, str(exc)) from exc
        finally:
            self.engine_slots.release()

    def engine_turn(self, opponent_id, game, words):
        if game.clock:
            game.clock["started"] = time.time()
        move = self.engine_move(opponent_id, game)
        game.stop_clock(time.time())
        if game.status != "active":
            return None
        try:
            return game.apply(move, words)
        except IllegalMove as exc:
            raise APIError(502, "The engine proposed an illegal move") from exc

    def create(self, data):
        opponent_id = data.get("opponent_id")
        if not isinstance(opponent_id, str) or opponent_id not in self.opponents:
            raise APIError(400, "Unknown opponent ID")
        goes_first = data.get("human_goes_first", "random")
        if goes_first == "random":
            goes_first = bool(secrets.randbits(1))
        elif type(goes_first) is not bool:
            raise APIError(400, "human_goes_first must be true, false, or random")
        seed = data.get("seed", secrets.randbits(32))
        if type(seed) is not int or not 0 <= seed < 2**32:
            raise APIError(400, "Seed must be an integer from 0 to 4294967295")
        minutes = data.get("time_limit_minutes", TIME_LIMITS[-1])
        if type(minutes) is not int or minutes not in TIME_LIMITS:
            raise APIError(400, "time_limit_minutes must be 5, 10, 15, 20, or 25")
        words = self.words()
        engine = self.opponents[opponent_id]
        if not engine.available:
            raise APIError(503, "The opponent engine is not available")
        game = Game(seed, goes_first)
        game.start_clock(minutes, time.time())
        if not goes_first:
            self.engine_turn(opponent_id, game, words)
        return state(self.store.create(opponent_id, engine.name, game))

    def action(self, saved, action, env, now):
        game = saved.game
        if game.status != "active":
            raise APIError(409, "Game already ended", game=state(saved))
        if game.seat != game.human_seat:
            raise APIError(409, "It is not the human's turn", game=state(saved))
        if action in ("move", "resign"):
            data = request_data(env) if action == "move" or env.get("CONTENT_LENGTH") not in (None, "", "0") else {}
            if "expected_turn" in data:
                turn = data["expected_turn"]
                if type(turn) is not int or turn < 1:
                    raise APIError(400, "expected_turn must be a positive integer")
                if turn != len(game.history) + 1:
                    raise APIError(409, "The turn changed; the latest game is shown", game=state(saved))
        if action == "resign":
            game.stop_clock(now)
            game.resign()
            self.save(saved)
            return state(saved)
        words = self.words()
        if action == "validate":
            data = request_data(env)
            try:
                preview = game.preview(placements(data.get("placements")), words)
            except IllegalMove as exc:
                return {"valid": False, "score": 0, "words": [], "error": str(exc), "bingo": False}
            return {"valid": True, "score": preview.score, "words": preview.words, "error": None,
                    "bingo": preview.bingo}
        if action == "hint":
            move = self.engine_move("csc-fast", game)
            hint = {"type": move.type, "placements": [cell.record() for cell in move.placements],
                    "score": 0, "words": []}
            try:
                if move.type == "play":
                    preview = game.preview(move.placements, words)
                    hint.update(score=preview.score, words=preview.words)
                elif move.type == "exchange":
                    hint["tiles"] = move.tiles
                    game.exchange_leave(move.tiles)
            except IllegalMove as exc:
                raise APIError(502, "The engine proposed an illegal hint") from exc
            return {"hint": hint}
        game.stop_clock(now)
        moves = [game.apply(human_move(data), words)]
        if game.status == "active":
            try:
                reply = self.engine_turn(saved.opponent_id, game, words)
            except APIError:
                self.refund_clock(saved, now)
                raise
            if reply:
                moves.append(reply)
        self.save(saved)
        return {**state(saved), "moves": moves}

    def refund_clock(self, saved, since):
        """Do not charge the human for an engine failure that undid their turn."""
        original = self.store.get(saved.id) if saved.game.clock else None
        if original and original.version == saved.version:
            original.game.clock["started"] += max(0, time.time() - since)
            self.store.save(original)

    def save(self, saved):
        if not self.store.save(saved):
            raise APIError(409, "The turn changed; the latest game is shown",
                           game=state(self.store.get(saved.id)))

    def api(self, env, method, path):
        if path in ("/api/health", "/api/opponents"):
            if method != "GET":
                raise APIError(405, "Method not allowed")
            dictionary_error = None
            try:
                self.words()
                words_ready = True
            except APIError as exc:
                words_ready = False
                dictionary_error = str(exc)
            entries = self.opponent_list(words_ready)
            if path == "/api/opponents":
                return 200, {"opponents": entries, "dictionary_error": dictionary_error}
            ready = all(engine["available"] for engine in entries[:4])
            return (200 if ready else 503), {
                "status": "ready" if ready else "unavailable",
                "dictionary_ready": words_ready, "opponents": entries, "dictionary_error": dictionary_error,
            }
        now = time.time()
        if path == "/api/games":
            if method == "GET":
                games = self.store.recent()
                for saved in games:
                    saved.game.check_clock(now)
                return 200, {"games": [summary(saved) for saved in games]}
            if method == "POST":
                return 201, self.create(request_data(env))
            raise APIError(405, "Method not allowed")
        match = GAME_PATH.fullmatch(path)
        if match:
            game_id, action = match.groups()
            if method != ("POST" if action else "GET"):
                raise APIError(405, "Method not allowed")
            saved = self.store.get(game_id)
            if saved is None:
                raise APIError(404, "Game not found")
            saved.game.check_clock(now)
            return 200, self.action(saved, action, env, now) if action else state(saved)
        raise APIError(404, "Route not found")

    def __call__(self, env, start_response):
        method, path = env["REQUEST_METHOD"], env.get("PATH_INFO", "")
        if path.startswith("/api/"):
            try:
                status, value = self.api(env, method, path)
            except APIError as exc:
                status, value = exc.status, {"error": str(exc), **exc.details}
            except IllegalMove as exc:
                status, value = 422, {"error": str(exc)}
            except Exception:
                LOG.exception("CSC Play request failed")
                status, value = 500, {"error": "Internal server error"}
            return respond(start_response, status, json.dumps(value).encode(), "application/json", method)

        target = (STATIC / (path.lstrip("/") or "index.html")).resolve()
        if method in ("GET", "HEAD") and target.is_relative_to(STATIC) and target.is_file():
            media = ("application/manifest+json" if target == STATIC / "manifest.json"
                     else mimetypes.guess_type(str(target))[0] or "application/octet-stream")
            return respond(start_response, 200, target.read_bytes(), media, method)
        return respond(start_response, 404, b"Not found", "text/plain", method)


def respond(start_response, status, body, media, method):
    start_response(f"{status} {HTTPStatus(status).phrase}", [
        ("Content-Type", media), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
    ])
    return [b"" if method == "HEAD" else body]


@lru_cache(maxsize=1)
def from_env():
    return PlayApp(
        runtime=os.environ.get("CSC_PLAY_RUNTIME", RUNTIME),
        db_path=os.environ.get("CSC_PLAY_DB"),
        database_url=os.environ.get("DATABASE_URL"),
        word_list=os.environ.get("CSC_PLAY_WORD_LIST"),
        extra_engines=os.environ.get("CSC_EXTRA_ENGINES_JSON"),
        max_engine_slots=int(os.environ.get("CSC_PLAY_MAX_ENGINE_SLOTS", "2")),
        akuru_data=os.environ.get("CSC_PLAY_AKURU_DATA_DIR"),
        akuru_dawg=os.environ.get("CSC_PLAY_AKURU_DAWG"),
        akuru_gaddag=os.environ.get("CSC_PLAY_AKURU_GADDAG"),
        akuru_max_move_ms=int(os.environ.get("CSC_PLAY_AKURU_MAX_MOVE_MS", str(DEFAULT_AKURU_MAX_MOVE_MS))),
    )


def app(env, start_response):
    return from_env()(env, start_response)
