import random
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

SIZE = 15
CENTER = (7, 7)
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ?"
TILES = "AAAAAAAAABBCCDDDDEEEEEEEEEEEEFFGGGHHIIIIIIIIIJKLLLLMMNNNNNNOOOOOOOOPPQRRRRRRSSSSTTTTTTUUUUVVWWXYYZ??"
POINTS = dict(zip(LETTERS, (1, 3, 3, 2, 1, 4, 2, 4, 1, 8, 5, 1, 3, 1, 1, 3, 10, 1, 1, 1, 1, 4, 4, 8, 4, 10, 0)))
PREMIUMS = (
    "T..d...T...d..T", ".D...t...t...D.", "..D...d.d...D..", "d..D...d...D..d",
    "....D.....D....", ".t...t...t...t.", "..d...d.d...d..", "T..d...D...d..T",
    "..d...d.d...d..", ".t...t...t...t.", "....D.....D....", "d..D...d...D..d",
    "..D...d.d...D..", ".D...t...t...D.", "T..d...T...d..T",
)
EMPTY = ("." * SIZE,) * SIZE
TIME_LIMITS = (5, 10, 15, 20, 25)
OVERTIME_LIMIT = 10 * 60
MAX_ENGINE_SECONDS = 30


class IllegalMove(ValueError):
    pass


class Placement(NamedTuple):
    row: int
    col: int
    letter: str

    def record(self):
        cell = {"row": self.row, "col": self.col, "tile": rack_tile(self.letter)}
        if self.letter.islower():
            cell["assigned"] = self.letter.upper()
        return cell


@dataclass(frozen=True)
class Move:
    type: str
    placements: tuple[Placement, ...] = ()
    tiles: str = ""


@dataclass(frozen=True)
class Play:
    board: list[str]
    leave: str
    score: int
    words: list[str]
    coordinate: str
    bingo: bool


@lru_cache(maxsize=4)
def load_words(path):
    with open(path, encoding="ascii") as source:
        words = frozenset(word for word in source.read().split() if re.fullmatch("[A-Z]{2,15}", word))
    if not words:
        raise ValueError("The word list is empty")
    return words


def rack_tile(letter):
    return "?" if letter.islower() else letter


def points(tiles):
    return sum(POINTS[rack_tile(letter)] for letter in tiles)


def inside(row, col):
    return 0 <= row < SIZE and 0 <= col < SIZE


def remove_tiles(rack, tiles):
    available, used = Counter(rack), Counter(tiles)
    if used - available:
        raise IllegalMove("Move uses tiles not on the rack")
    return "".join(sorted((available - used).elements()))


def word_line(board, row, col, dr, dc):
    def occupied(r, c):
        return inside(r, c) and board[r][c] != "."

    while occupied(row - dr, col - dc):
        row, col = row - dr, col - dc
    cells = []
    while occupied(row, col):
        cells.append((row, col))
        row, col = row + dr, col + dc
    return cells


def score_placement(board, rack, placements, words):
    if not 1 <= len(placements) <= 7:
        raise IllegalMove("Place between one and seven tiles")
    new = {}
    result = [list(row) for row in board]
    for row, col, letter in placements:
        if not inside(row, col):
            raise IllegalMove("Placement leaves the board")
        if not re.fullmatch("[A-Za-z]", letter):
            raise IllegalMove("Invalid placement tile")
        if result[row][col] != ".":
            raise IllegalMove("Each placement must use a distinct, empty square")
        new[row, col] = result[row][col] = letter

    rows, cols = {r for r, c in new}, {c for r, c in new}
    if len(rows) > 1 and len(cols) > 1:
        raise IllegalMove("Place all tiles in one row or column")
    row, col = min(new)
    dr, dc = (0, 1) if len(rows) == 1 else (1, 0)
    main = word_line(result, row, col, dr, dc)
    if not new.keys() <= set(main):
        raise IllegalMove("Placement cannot leave a gap")
    lines = [main, *(word_line(result, r, c, dc, dr) for r, c in sorted(new))]
    lines = [line for line in lines if len(line) >= 2]
    if not lines:
        raise IllegalMove("A play must form a word of at least two letters")
    if tuple(board) == EMPTY:
        if CENTER not in new:
            raise IllegalMove("The first play must cover the center")
    elif not any(cell not in new for line in lines for cell in line):
        raise IllegalMove("Placement must connect to an existing word")

    leave = remove_tiles(rack, map(rack_tile, new.values()))
    formed = []
    score = 50 if len(new) == 7 else 0
    for line in lines:
        word = "".join(result[r][c] for r, c in line).upper()
        if word not in words:
            raise IllegalMove(f"{word} is not in the dictionary")
        formed.append(word)
        subtotal, multiplier = 0, 1
        for r, c in line:
            premium = PREMIUMS[r][c] if (r, c) in new else "."
            subtotal += points(result[r][c]) * {"d": 2, "t": 3}.get(premium, 1)
            multiplier *= {"D": 2, "T": 3}.get(premium, 1)
        score += subtotal * multiplier
    horizontal = len(rows) == 1 and len(main) >= 2
    start_row, start_col = lines[0][0]
    column, row_number = chr(65 + start_col), start_row + 1
    coordinate = f"{row_number}{column}" if horizontal else f"{column}{row_number}"
    return Play(["".join(row) for row in result], leave, score, formed, coordinate, len(new) == 7)


class Game:
    clock = None

    def __init__(self, seed, human_goes_first):
        bag = list(TILES)
        random.Random(seed).shuffle(bag)
        self.seed = seed
        self.human_seat = 0 if human_goes_first else 1
        self.bag = "".join(bag)
        self.racks = [self.draw(7), self.draw(7)]
        self.board = list(EMPTY)
        self.scores = [0, 0]
        self.scoreless_turns = 0
        self.history = []
        self.status = "active"
        self.reason = None
        self.winner = None

    @classmethod
    def restore(cls, state):
        game = cls.__new__(cls)
        vars(game).update(state)
        return game

    @property
    def seat(self):
        return len(self.history) % 2

    def player(self, seat):
        return "human" if seat == self.human_seat else "engine"

    def draw(self, count):
        drawn, self.bag = self.bag[:count], self.bag[count:]
        return "".join(sorted(drawn))

    def unseen(self, seat):
        return "".join(sorted(self.bag + self.racks[1 - seat]))

    def start_clock(self, minutes, now):
        self.clock = {"minutes": minutes, "used": [0, 0], "started": now}

    def remaining(self, seat, now):
        """Seconds left on a player's clock, negative in overtime."""
        used = self.clock["used"][seat]
        if self.status == "active" and seat == self.seat:
            used += max(0, now - self.clock["started"])
        return self.clock["minutes"] * 60 - min(used, self.clock["minutes"] * 60 + OVERTIME_LIMIT)

    def stop_clock(self, now):
        """Charge the current player up to now, ending the game if they forfeit on time."""
        if not self.clock or self.status != "active":
            return
        seat, remaining = self.seat, self.remaining(self.seat, now)
        self.clock["used"][seat] = self.clock["minutes"] * 60 - remaining
        self.clock["started"] = now
        if remaining <= -OVERTIME_LIMIT:
            self.forfeit(seat)

    def check_clock(self, now):
        if self.clock and self.status == "active" and self.remaining(self.seat, now) <= -OVERTIME_LIMIT:
            self.stop_clock(now)

    def forfeit(self, seat):
        """WESPA 5.3.3: the forfeiter loses by at least 100 and neither score is negative."""
        other = 1 - seat
        lost = min(self.scores) - 100
        lift = 100 if lost < 0 else 0
        adjustments = [0, 0]
        adjustments[seat] = lost + lift - self.scores[seat]
        adjustments[other] = lift
        self.status, self.reason, self.winner = "finished", "time_forfeit", self.player(other)
        self.scores = [score + delta for score, delta in zip(self.scores, adjustments)]
        self.history.extend(self.adjustment_entries(
            {self.player(i): delta for i, delta in enumerate(adjustments) if delta}, len(self.history) + 1))

    def overtime_penalties(self):
        if not self.clock:
            return [0, 0]
        overtime = [max(0, int(used - self.clock["minutes"] * 60)) for used in self.clock["used"]]
        return [-10 * -(-seconds // 60) for seconds in overtime]

    def engine_seconds(self, now):
        """Spread the engine's remaining time over the turns it is likely to have left."""
        turns = (len(self.bag) + sum(map(len, self.racks))) / 9 + 2
        return min(MAX_ENGINE_SECONDS, max(0, self.remaining(self.seat, now)) / turns)

    def preview(self, placements, words):
        return score_placement(self.board, self.racks[self.seat], placements, words)

    def exchange_leave(self, tiles):
        if len(self.bag) < 7:
            raise IllegalMove("Exchange requires at least seven tiles in the bag")
        if not re.fullmatch(r"[A-Z?]{1,7}", tiles):
            raise IllegalMove("Exchange requires between one and seven rack tiles")
        return remove_tiles(self.racks[self.seat], tiles)

    def adjustment_entries(self, adjustments, turn, reason=None):
        return [{"type": "adjustment", "player": player, "turn": turn, "score": delta,
                 "reason": reason or self.reason, "words": [], "placements": []}
                for player, delta in adjustments.items()]

    def resignation_entry(self, turn):
        return {"type": "resign", "player": "human", "turn": turn,
                "score": 0, "words": [], "placements": []}

    def history_entries(self):
        if self.history and "adjustments" in self.history[-1]:
            last = self.history[-1]
            return self.history + self.adjustment_entries(last["adjustments"], last["turn"])
        if self.status == "resigned" and (not self.history or self.history[-1]["type"] != "resign"):
            return self.history + [self.resignation_entry(len(self.history) + 1)]
        return self.history

    def apply(self, move, words):
        if self.status != "active":
            raise IllegalMove("Game already ended")
        seat = self.seat
        score, formed, cells = 0, [], []
        record = {"player": self.player(seat), "type": move.type, "turn": len(self.history) + 1}
        if move.type == "play":
            play = self.preview(move.placements, words)
            self.board, score, formed = play.board, play.score, play.words
            self.racks[seat] = "".join(sorted(play.leave + self.draw(7 - len(play.leave))))
            self.scoreless_turns = 0 if score > 0 else self.scoreless_turns + 1
            cells = [cell.record() for cell in sorted(move.placements)]
            record.update(coordinate=play.coordinate, bingo=play.bingo)
        elif move.type == "exchange":
            leave = self.exchange_leave(move.tiles)
            self.racks[seat] = "".join(sorted(leave + self.draw(len(move.tiles))))
            bag = list(self.bag + move.tiles)
            random.Random(f"{self.seed}:{record['turn']}").shuffle(bag)
            self.bag = "".join(bag)
            record["exchange_count"] = len(move.tiles)
            if seat == self.human_seat:
                record["tiles"] = move.tiles
            self.scoreless_turns += 1
        elif move.type == "pass":
            self.scoreless_turns += 1
        else:
            raise IllegalMove("Unknown move type")

        self.scores[seat] += score
        adjustments = [0, 0]
        if move.type == "play" and not self.bag and not self.racks[seat]:
            self.reason = "played_out"
            opp_points = points(self.racks[1 - seat])
            adjustments[seat] = opp_points
            adjustments[1 - seat] = -opp_points
        elif self.scoreless_turns == 6:
            self.reason = "six_scoreless_turns"
            adjustments = [-points(rack) for rack in self.racks]
        if self.reason:
            self.status = "finished"
            penalties = self.overtime_penalties()
            self.scores = [sum(parts) for parts in zip(self.scores, adjustments, penalties)]
            if self.scores[0] != self.scores[1]:
                self.winner = self.player(int(self.scores[1] > self.scores[0]))
        record.update(score=score, words=formed, placements=cells)
        self.history.append(record)
        if self.reason:
            self.history.extend(self.adjustment_entries(
                {self.player(i): delta for i, delta in enumerate(adjustments)}, record["turn"]))
            self.history.extend(self.adjustment_entries(
                {self.player(i): delta for i, delta in enumerate(penalties) if delta}, record["turn"], "overtime"))
        return record

    def resign(self):
        if self.status != "active":
            raise IllegalMove("Game already ended")
        self.status, self.reason, self.winner = "resigned", "resignation", "engine"
        self.history.append(self.resignation_entry(len(self.history) + 1))
