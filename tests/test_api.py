import io
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator

from csc_play.adapters import AkuruEngine, EngineError, parse_move
from csc_play.app import PlayApp
from csc_play.referee import EMPTY


def request(app, method, path, data=None, *, raw=None):
    env = {}
    setup_testing_defaults(env)
    env.update(REQUEST_METHOD=method, PATH_INFO=path, QUERY_STRING="")
    if data is not None or raw is not None:
        body = json.dumps(data).encode() if raw is None else raw
        env.update(CONTENT_TYPE="application/json", CONTENT_LENGTH=str(len(body)))
        env["wsgi.input"] = io.BytesIO(body)
    response = []
    result = validator(app)(env, lambda status, headers: response.extend((status, dict(headers))))
    try:
        payload = b"".join(result)
    finally:
        result.close()
    status, headers = response
    if headers["Content-Type"] == "application/json":
        payload = json.loads(payload)
    return int(status.split()[0]), payload


class ApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "games.db"
        self.app = PlayApp(db_path=self.db)

    def get(self, path):
        return request(self.app, "GET", path)

    def post(self, path, data=None):
        return request(self.app, "POST", path, data)

    def new(self, opponent="csc-baseline", human_first=True):
        code, game = self.post("/api/games", {"opponent_id": opponent, "human_goes_first": human_first, "seed": 24})
        self.assertEqual(code, 201, game)
        return "/api/games/" + game["id"], game

    def assert_same_game(self, actual, expected):
        """Compare everything exactly except the running clocks."""
        self.assertEqual({**actual, "clock": None}, {**expected, "clock": None})
        self.assertEqual(actual["clock"]["minutes"], expected["clock"]["minutes"])
        for player, remaining in expected["clock"]["remaining_ms"].items():
            self.assertAlmostEqual(actual["clock"]["remaining_ms"][player], remaining, delta=2000)

    def test_health_opponents_and_empty_game_list(self):
        code, health = self.get("/api/health")
        self.assertEqual(code, 200, health)
        self.assertTrue(health["dictionary_ready"])
        code, opponents = self.get("/api/opponents")
        self.assertEqual(code, 200)
        self.assertEqual(opponents["opponents"][:4], [
            {"id": "csc-baseline", "name": "CSC Baseline", "available": True},
            {"id": "csc-fast", "name": "CSC Fast", "available": True},
            {"id": "csc-standard", "name": "CSC Standard", "available": True},
            {"id": "csc-deep", "name": "CSC Deep", "available": True},
        ])
        self.assertEqual(opponents["opponents"][4]["id"], "akuru")
        self.assertEqual(opponents["opponents"][4]["name"], "Akuru")
        self.assertEqual(opponents["opponents"][4]["available"], self.app.opponents["akuru"].available)
        self.assertEqual(self.get("/api/games"), (200, {"games": []}))

    def test_engine_opens_for_each_real_opponent_and_replies_to_pass(self):
        for name in ("csc-baseline", "csc-fast", "csc-standard", "csc-deep"):
            with self.subTest(opponent=name):
                path, game = self.new(name, False)
                self.assertEqual((game["current_player"], game["turn"]), ("human", 2))
                self.assertEqual(game["history"][0]["player"], "engine")
                self.assertNotEqual(game["board"], list(EMPTY))
                self.assertEqual(game["last_move"], game["history"][0]["placements"])
                code, state = self.post(path + "/move", {"type": "pass"})
                self.assertEqual(code, 200, state)
                self.assertEqual([move["player"] for move in state["moves"]], ["human", "engine"])
                self.assertEqual([move["turn"] for move in state["history"]], [1, 2, 3])

    def test_human_placement_preview_hint_reply_and_persistence(self):
        for name in ("csc-baseline", "csc-fast"):
            with self.subTest(opponent=name):
                path, game = self.new(name)
                self.assertEqual(game["board"], list(EMPTY))
                self.assertEqual((game["bag_count"], len(game["human_rack"])), (86, 7))
                self.assertEqual(sum(game["unseen_tile_counts"].values()), 93)
                self.assertNotIn("racks", game)
                self.assertNotIn("seed", game)
                code, hint = self.post(path + "/hint")
                self.assertEqual(code, 200, hint)
                move = hint["hint"]
                self.assertEqual(move["type"], "play")
                payload = {"type": "play", "placements": move["placements"]}
                code, preview = self.post(path + "/validate", payload)
                self.assertEqual(code, 200)
                self.assertEqual(preview, {"valid": True, "score": move["score"], "words": move["words"], "error": None,
                                           "bingo": len(move["placements"]) == 7})
                self.assert_same_game(self.get(path)[1], game)
                code, state = self.post(path + "/move", payload)
                self.assertEqual(code, 200, state)
                self.assertEqual(state["moves"][0]["score"], preview["score"])
                self.assertEqual(state["history"], state["moves"])
                self.assertEqual(state["current_player"], "human")
                self.assertEqual(state["turn"], 3)
                self.assertEqual(sum(state["unseen_tile_counts"].values()),
                                 state["bag_count"] + state["opponent_rack_count"])
                recreated = PlayApp(db_path=self.db)
                self.assert_same_game(request(recreated, "GET", path)[1],
                                      {key: val for key, val in state.items() if key != "moves"})
                self.assertIn(game["id"], [entry["id"] for entry in self.get("/api/games")[1]["games"]])

    def test_exchange_and_resignation(self):
        path, game = self.new()
        tile = game["human_rack"][0]
        code, state = self.post(path + "/move", {"type": "exchange", "tiles": [tile]})
        self.assertEqual(code, 200, state)
        self.assertEqual(state["moves"][0]["tiles"], tile)
        self.assertEqual(state["moves"][0]["exchange_count"], 1)
        code, state = self.post(path + "/resign")
        self.assertEqual(code, 200)
        self.assertEqual((state["status"], state["winner"], state["current_player"]), ("resigned", "engine", None))
        self.assertEqual(state["history"][-1]["type"], "resign")
        self.assert_history_scores(state)
        self.assertEqual(self.post(path + "/move", {"type": "pass"})[0], 409)

    def test_invalid_inputs_and_move_leave_game_unchanged(self):
        path, game = self.new()
        code, preview = self.post(path + "/validate", {"placements": []})
        self.assertEqual(code, 200)
        self.assertFalse(preview["valid"])
        self.assertEqual((preview["score"], preview["words"]), (0, []))
        self.assertTrue(preview["error"])
        self.assertEqual(self.post(path + "/move", {"type": "play", "placements": [
            {"row": 7, "col": 7, "tile": "?"}
        ]})[0], 422)
        self.assertEqual(self.post(path + "/move", {"type": "exchange", "tiles": ""})[0], 422)
        self.assert_same_game(self.get(path)[1], game)
        self.assertEqual(self.get("/api/games/" + "0" * 32)[0], 404)
        self.assertEqual(self.post("/api/games", {"opponent_id": "missing"})[0], 400)
        self.assertEqual(self.post("/api/games", {"opponent_id": "csc-fast", "seed": True})[0], 400)
        self.assertEqual(self.post("/api/games", {"opponent_id": "csc-fast", "human_goes_first": 1})[0], 400)
        self.assertEqual(request(self.app, "POST", "/api/games", raw=b"{")[0], 400)
        self.assertEqual(request(self.app, "POST", "/api/games", raw=b"x" * 16385)[0], 413)

    def test_engine_error_rolls_back_the_human_turn(self):
        extra = {"test-engine": {"name": "Test engine", "command": ["/bin/false"]}}
        self.app = PlayApp(db_path=self.db, extra_engines=json.dumps(extra))
        path, game = self.new("test-engine")
        self.assertEqual(self.post(path + "/move", {"type": "pass"}),
                         (502, {"error": "Engine exited without a move"}))
        self.assert_same_game(self.get(path)[1], game)
        code, info = self.get("/api/opponents")
        self.assertEqual(code, 200)
        self.assertIn({"id": "test-engine", "name": "Test engine", "available": True}, info["opponents"])

    def timed(self, minutes=5, opponent="csc-fast", human_first=True):
        code, game = self.post("/api/games", {"opponent_id": opponent, "human_goes_first": human_first, "seed": 24,
                                              "time_limit_minutes": minutes})
        self.assertEqual(code, 201, game)
        return "/api/games/" + game["id"], game

    def rewind(self, game, seconds):
        saved = self.app.store.get(game["id"])
        saved.game.clock["started"] -= seconds
        self.assertTrue(self.app.store.save(saved))

    def test_time_limit_choices(self):
        for minutes in (5, 10, 15, 20, 25):
            clock = self.timed(minutes)[1]["clock"]
            self.assertEqual(clock["minutes"], minutes)
            self.assertEqual(clock["remaining_ms"]["engine"], minutes * 60000)
            self.assertAlmostEqual(clock["remaining_ms"]["human"], minutes * 60000, delta=1000)
        self.assertEqual(self.new()[1]["clock"]["minutes"], 25)
        for bad in (0, 7, 30, "5", 5.0, True, None):
            self.assertEqual(self.post("/api/games", {"opponent_id": "csc-fast", "time_limit_minutes": bad})[0], 400)

    def test_game_saved_before_timers_stays_playable(self):
        path, game = self.new()
        saved = self.app.store.get(game["id"])
        del saved.game.clock
        self.assertTrue(self.app.store.save(saved))
        self.assertIsNone(self.get(path)[1]["clock"])
        code, state = self.post(path + "/move", {"type": "pass"})
        self.assertEqual((code, state["clock"]), (200, None), state)

    def test_move_charges_both_clocks_and_survives_reload(self):
        path, game = self.timed(opponent="csc-standard", human_first=False)
        self.assertLess(game["clock"]["remaining_ms"]["engine"], 300000)
        self.rewind(game, 60)
        code, state = self.post(path + "/move", {"type": "pass"})
        self.assertEqual(code, 200, state)
        remaining = state["clock"]["remaining_ms"]
        self.assertAlmostEqual(remaining["human"], 240000, delta=2000)
        self.assertLess(remaining["engine"], game["clock"]["remaining_ms"]["engine"])
        self.app = PlayApp(db_path=self.db)
        self.assertAlmostEqual(self.get(path)[1]["clock"]["remaining_ms"]["human"], remaining["human"], delta=1000)

    def test_expired_game_is_lost_and_rejects_moves(self):
        path, game = self.timed()
        self.rewind(game, 901)
        state = self.get(path)[1]
        self.assertEqual((state["status"], state["reason"], state["winner"]), ("finished", "time_forfeit", "engine"))
        self.assertEqual(self.get("/api/games")[1]["games"][0]["status"], "finished")
        self.assert_history_scores(state)
        code, conflict = self.post(path + "/move", {"type": "pass"})
        self.assertEqual((code, conflict["game"]), (409, state))

    def test_slow_engine_forfeits_on_time(self):
        path, game = self.timed()
        saved = self.app.store.get(game["id"])
        saved.game.clock["used"][1] = 899.999
        self.assertTrue(self.app.store.save(saved))
        code, state = self.post(path + "/move", {"type": "pass"})
        self.assertEqual(code, 200, state)
        self.assertEqual((state["reason"], state["winner"], len(state["moves"])), ("time_forfeit", "human", 1))
        self.assert_history_scores(state)

    def test_engine_failure_does_not_cost_the_human_time(self):
        extra = {"test-engine": {"name": "Test engine", "command": ["/bin/sh", "-c", "sleep 1"]}}
        self.app = PlayApp(db_path=self.db, extra_engines=json.dumps(extra))
        path, game = self.timed(opponent="test-engine")
        self.assertEqual(self.post(path + "/move", {"type": "pass"})[0], 502)
        self.assertGreater(self.get(path)[1]["clock"]["remaining_ms"]["human"], 299300)

    def test_missing_runtime_reports_unavailable(self):
        self.app = PlayApp(runtime=self.root)
        code, health = self.get("/api/health")
        self.assertEqual(code, 503)
        self.assertFalse(health["dictionary_ready"])
        self.assertEqual(health["dictionary_error"], f"CSW24 word list not found at {self.root / 'csw24.txt'}")
        self.assertEqual(self.get("/api/opponents")[1]["dictionary_error"], health["dictionary_error"])
        self.assertEqual(self.post("/api/games", {"opponent_id": "csc-fast"})[0], 503)

    def assert_history_scores(self, state):
        for player, score in state["scores"].items():
            self.assertEqual(sum(move["score"] for move in state["history"] if move["player"] == player), score)

    def test_stale_move_and_resignation_return_latest_state(self):
        path, game = self.new()
        move = {"type": "pass", "expected_turn": game["turn"]}
        self.assertEqual(self.post(path + "/move", move)[0], 200)
        latest = self.get(path)[1]
        for action, body in (("move", move), ("resign", {"expected_turn": game["turn"]})):
            code, conflict = self.post(path + "/" + action, body)
            self.assertEqual(code, 409)
            self.assert_same_game(conflict["game"], latest)
        self.assertEqual(self.post(path + "/move", {"type": "pass", "expected_turn": True})[0], 400)
        self.assertEqual(self.post(path + "/resign", {"expected_turn": latest["turn"]})[0], 200)
        code, conflict = self.post(path + "/resign", {"expected_turn": latest["turn"]})
        self.assertEqual(code, 409)
        self.assertEqual(conflict["game"], self.get(path)[1])

    def test_winning_bingo_logs_adjustments_and_highlights_human_play(self):
        path, initial = self.new()
        saved = self.app.store.get(initial["id"])
        saved.game.bag, saved.game.racks = "", ["?EELMPX", "Q"]
        self.assertTrue(self.app.store.save(saved))
        cells = [{"row": 7, "col": col, "tile": letter} if letter != "A" else
                 {"row": 7, "col": col, "tile": "?", "assigned": "A"}
                 for col, letter in enumerate("EXAMPLE", 4)]
        self.assertTrue(self.post(path + "/validate", {"placements": cells})[1]["bingo"])
        code, state = self.post(path + "/move", {"type": "play", "expected_turn": 1, "placements": cells})
        self.assertEqual(code, 200, state)
        self.assertEqual(state["last_move_player"], "human")
        self.assertEqual(state["last_move"], cells)
        self.assertEqual(state["history"][0]["coordinate"], "8E")
        self.assertTrue(state["history"][0]["bingo"])
        self.assertEqual([entry["score"] for entry in state["history"][-2:]], [10, -10])
        self.assert_history_scores(state)

    def test_six_scoreless_turns_log_both_rack_deductions(self):
        path, initial = self.new()
        saved = self.app.store.get(initial["id"])
        saved.game.racks = ["Q", "Z"]
        saved.game.scoreless_turns = 5
        self.assertTrue(self.app.store.save(saved))
        code, state = self.post(path + "/move", {"type": "pass", "expected_turn": 1})
        self.assertEqual(code, 200, state)
        self.assertEqual(state["reason"], "six_scoreless_turns")
        self.assertEqual([entry["score"] for entry in state["history"]], [0, -10, -10])
        self.assert_history_scores(state)

    def test_static_serving_confines_files_to_static_root(self):
        static = self.root / "static"
        static.mkdir()
        (static / "index.html").write_text("<title>CSC Play</title>")
        (static / "outside").symlink_to(self.db)
        with patch("csc_play.app.STATIC", static):
            self.assertEqual(self.get("/"), (200, b"<title>CSC Play</title>"))
            self.assertEqual(self.get("/outside"), (404, b"Not found"))
            self.assertEqual(self.get("/../games.db"), (404, b"Not found"))

    def test_store_rejects_stale_updates(self):
        path, game = self.new()
        before = self.app.store.get(game["id"])
        self.assertEqual(self.post(path + "/resign")[0], 200)
        self.assertFalse(self.app.store.save(before))


class EngineProtocolTests(unittest.TestCase):
    def test_play_through_blank_and_exchange_alias(self):
        board = list(EMPTY)
        board[7] = ".......A......."
        move = parse_move("M 7 7 H .t 123", board)
        self.assertEqual((move.type, move.placements), ("play", ((7, 8, "t"),)))
        self.assertEqual(parse_move("X 0 0 H AB?", board).tiles, "AB?")
        self.assertEqual(parse_move("P 0 0 H -", board).type, "pass")
        with self.assertRaisesRegex(EngineError, "Invalid engine placement"):
            parse_move("M 7 7 H A.", board)

    def test_akuru_unavailable_when_required_files_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dawg = root / "csw24.dawg"
            gaddag = root / "csw24.gaddag"
            engine = AkuruEngine("Akuru", (sys.executable,), required_files=(dawg, gaddag))
            self.assertFalse(engine.available)
            dawg.write_bytes(b"x")
            self.assertFalse(engine.available)
            gaddag.write_bytes(b"y")
            self.assertTrue(engine.available)
            engine.close()

    def test_akuru_persistent_worker_reuses_process_and_sends_scores(self):
        script = (
            "import os, sys\n"
            "log = sys.argv[1]\n"
            "while True:\n"
            "    header = sys.stdin.readline()\n"
            "    if not header:\n"
            "        break\n"
            "    rows = [sys.stdin.readline().strip() for _ in range(15)]\n"
            "    with open(log, 'a') as f:\n"
            "        f.write(f'{os.getpid()}|{header.strip()}|{len(rows)}\\n')\n"
            "    sys.stdout.write('P 0 0 H - 0\\n')\n"
            "    sys.stdout.flush()\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "calls.log"
            engine = AkuruEngine("Akuru", (sys.executable, "-c", script, str(log)), max_workers=1)
            self.addCleanup(engine.close)
            m1 = engine.move(list(EMPTY), "AEINRST", 86, "ABC", seed=42, turn=0, seat=0,
                             own_score=10, opp_score=25, scoreless_turns=0)
            m2 = engine.move(list(EMPTY), "AEINRST", 80, "DEF", seed=42, turn=2, seat=1,
                             own_score=55, opp_score=40, scoreless_turns=5)
            self.assertEqual((m1.type, m2.type), ("pass", "pass"))
            lines = log.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            pid1, hdr1, rows1 = lines[0].split("|")
            pid2, hdr2, rows2 = lines[1].split("|")
            self.assertEqual(pid1, pid2)
            self.assertEqual(hdr1, "42 0 0 10 25 86 AEINRST ABC 0")
            self.assertEqual(hdr2, "42 2 1 55 40 80 AEINRST DEF 5")
            self.assertEqual((rows1, rows2), ("15", "15"))

            # Simulate an idle worker dying between moves; next move should respawn cleanly.
            os.killpg(int(pid1), signal.SIGKILL)
            m3 = engine.move(list(EMPTY), "AEINRST", 70, "GHI", seed=42, turn=4, seat=0, own_score=60, opp_score=50)
            self.assertEqual(m3.type, "pass")
            pid3 = log.read_text().splitlines()[2].split("|")[0]
            self.assertNotEqual(pid1, pid3)

    def test_health_stays_ready_when_akuru_files_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            for name in ("csc-engine", "greedy-engine"):
                binary = root / "bin" / name
                binary.write_text("#!/bin/sh\n")
                binary.chmod(0o700)
            words = root / "csw24.txt"
            words.write_text("AA\nAB\n")
            app = PlayApp(runtime=root, db_path=root / "games.db", word_list=words)
            code, health = request(app, "GET", "/api/health")
            self.assertEqual(code, 200, health)
            self.assertEqual(health["status"], "ready")
            akuru = next(e for e in health["opponents"] if e["id"] == "akuru")
            self.assertFalse(akuru["available"])
            self.assertEqual(request(app, "POST", "/api/games", {"opponent_id": "akuru"})[0], 503)
