import unittest
from collections import Counter

from csc_play.referee import EMPTY, TILES, Game, IllegalMove, Move, Placement, score_placement


def play(row, col, letters):
    return Move("play", tuple(Placement(row, col + i, tile) for i, tile in enumerate(letters)))


class ClockTests(unittest.TestCase):
    def game(self, scores=(0, 0), minutes=5):
        game = Game(24, True)
        game.scores = list(scores)
        game.start_clock(minutes, 1000)
        return game

    def test_only_the_player_to_move_loses_time(self):
        game = self.game()
        game.stop_clock(1020)
        game.apply(Move("pass"), set())
        self.assertEqual((game.remaining(0, 1050), game.remaining(1, 1050)), (280, 270))

    def test_overtime_penalty_rounds_up_and_can_change_the_winner(self):
        for used, penalty in ((300.9, 0), (301, 10), (360, 10), (361, 20)):
            with self.subTest(used=used):
                game = self.game((60, 65))
                game.bag, game.racks = "", ["AT", "E"]
                game.stop_clock(1000 + used)
                game.apply(play(7, 7, "AT"), {"AT"})
                self.assertEqual(game.scores, [65 - penalty, 64])
                self.assertEqual(game.winner, "engine" if penalty else "human")
                self.assertEqual([entry["score"] for entry in game.history if entry.get("reason") == "overtime"],
                                 [-penalty] if penalty else [])

    def test_ten_minutes_over_forfeits_under_wespa_scoring(self):
        for scores, final in (((250, 400), [150, 400]), ((400, 250), [150, 250]), ((0, 30), [0, 130])):
            with self.subTest(scores=scores):
                game = self.game(scores)
                game.check_clock(1899.9)
                self.assertEqual(game.status, "active")
                game.check_clock(5000)
                self.assertEqual((game.status, game.reason, game.winner), ("finished", "time_forfeit", "engine"))
                self.assertEqual(game.scores, final)
                self.assertEqual(sum(entry["score"] for entry in game.history), sum(final) - sum(scores))
                self.assertEqual(game.remaining(0, 9000), -600)

    def test_engine_budget_shrinks_with_the_clock(self):
        game = self.game()
        self.assertLess(game.engine_seconds(1000) * 12, 300)
        self.assertEqual(game.engine_seconds(1301), 0)
        self.assertEqual(self.game(minutes=25).engine_seconds(1000), 30)


class RefereeTests(unittest.TestCase):
    def test_initial_tiles_and_seed(self):
        game = Game(24, False)
        self.assertEqual(len(game.bag), 86)
        self.assertEqual([len(rack) for rack in game.racks], [7, 7])
        self.assertEqual(Counter(game.bag + "".join(game.racks)), Counter(TILES))
        self.assertEqual(vars(game), vars(Game(24, False)))
        self.assertEqual(game.player(game.seat), "engine")

    def test_go_out_transfers_opponent_rack_value_under_wespa(self):
        game = Game(24, False)
        game.bag, game.racks = "", ["AT", "?Q"]
        game.scores = [60, 85]
        turn = game.apply(play(7, 7, "AT"), {"AT"})
        self.assertEqual(turn["score"], 4)
        self.assertEqual([entry["score"] for entry in game.history[1:]], [10, -10])
        self.assertEqual(game.scores, [74, 75])
        self.assertEqual((game.status, game.reason, game.winner), ("finished", "played_out", "human"))

    def test_six_scoreless_turns_deduct_both_racks(self):
        game = Game(24, True)
        game.racks, game.scores = ["QA", "Z?"], [20, 20]
        for _ in range(5):
            game.apply(Move("pass"), set())
        self.assertEqual(game.status, "active")
        move = game.apply(Move("pass"), set())
        self.assertEqual(game.scoreless_turns, 6)
        self.assertEqual(game.scores, [9, 10])
        self.assertEqual(move["score"], 0)
        self.assertEqual([entry["score"] for entry in game.history[-2:]], [-11, -10])
        self.assertEqual(game.reason, "six_scoreless_turns")

    def test_zero_point_blank_play_increments_scoreless_turns(self):
        game = Game(24, True)
        game.bag = ""
        game.racks = ["??ABCDE", "Q"]
        game.scores = [30, 30]
        game.scoreless_turns = 5
        move = game.apply(play(7, 7, "at"), {"AT"})
        self.assertEqual(move["score"], 0)
        self.assertEqual(move["coordinate"], "8H")
        self.assertEqual(game.board[7][7:9], "at")
        self.assertEqual(move["placements"][0], {"row": 7, "col": 7, "tile": "?", "assigned": "A"})
        self.assertEqual((game.scoreless_turns, game.status, game.reason), (6, "finished", "six_scoreless_turns"))
        self.assertEqual([entry["score"] for entry in game.history[-2:]], [-10, -10])

    def test_zero_point_blank_play_out_wins_over_six_scoreless_turns(self):
        game = Game(24, True)
        game.bag = ""
        game.racks = ["??", "Q"]
        game.scores = [20, 20]
        game.scoreless_turns = 5
        game.apply(play(7, 7, "at"), {"AT"})
        self.assertEqual((game.status, game.reason, game.winner), ("finished", "played_out", "human"))
        self.assertEqual(game.scores, [30, 10])

    def test_exchange_requires_seven_tiles_in_bag(self):
        game = Game(24, True)
        game.bag, game.racks[0] = "BBBBBB", "AA"
        with self.assertRaisesRegex(IllegalMove, "at least seven"):
            game.apply(Move("exchange", tiles="A"), set())
        self.assertEqual((game.bag, game.racks[0], game.history), ("BBBBBB", "AA", []))
        game.bag += "B"
        move = game.apply(Move("exchange", tiles="A"), set())
        self.assertEqual(move["exchange_count"], 1)
        self.assertEqual((len(game.bag), game.racks[0], game.scoreless_turns), (7, "AB", 1))
        self.assertEqual(Counter(game.bag), Counter("ABBBBBB"))
        self.assertEqual(game.seat, 1)
        self.assertEqual(game.player(game.seat), "engine")

    def test_crosswords_get_premiums_and_must_be_valid(self):
        board = list(EMPTY)
        board[6] = ".......AI......"
        placements = play(7, 7, "AT").placements
        result = score_placement(board, "AT", placements, {"AT", "AA", "IT"})
        self.assertEqual((result.score, result.words, result.leave), (10, ["AT", "AA", "IT"], ""))
        with self.assertRaisesRegex(IllegalMove, "IT is not in the dictionary"):
            score_placement(board, "AT", placements, {"AT", "AA"})

    def test_single_tile_forms_a_vertical_word_using_an_existing_blank(self):
        board = list(EMPTY)
        board[7] = ".......a......."
        result = score_placement(board, "T", (Placement(8, 7, "T"),), {"AT"})
        self.assertEqual((result.score, result.words), (1, ["AT"]))
        self.assertEqual(result.coordinate, "H8")

    def test_seven_new_tiles_score_50_point_bonus(self):
        result = score_placement(EMPTY, "EXAMPLE", play(7, 4, "EXAMPLE").placements, {"EXAMPLE"})
        self.assertEqual((result.score, result.leave), (86, ""))
        self.assertTrue(result.bingo)

    def test_invalid_placement_does_not_change_board(self):
        game = Game(24, True)
        game.racks[0] = "AA"
        examples = [
            (Move("play"), "one and seven"),
            (play(0, 0, "AA"), "cover the center"),
            (Move("play", (Placement(7, 7, "A"), Placement(7, 9, "A"))), "leave a gap"),
            (Move("play", (Placement(7, 7, "A"), Placement(7, 7, "A"))), "distinct"),
            (play(7, 7, "AT"), "not on the rack"),
        ]
        for move, message in examples:
            with self.subTest(move=move), self.assertRaisesRegex(IllegalMove, message):
                game.apply(move, {"AA", "AT"})
        self.assertEqual((game.board, game.racks[0], game.history), (list(EMPTY), "AA", []))
