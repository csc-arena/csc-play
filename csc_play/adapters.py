import atexit
import json
import os
import re
import selectors
import signal
import subprocess
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path

from .referee import Move, Placement, inside

RUNTIME = Path("/home/ubuntu/csc-runtime")
MAX_LINE = 256
DEFAULT_AKURU_MAX_MOVE_MS = 30000


class EngineError(RuntimeError):
    pass


def parse_move(line, board):
    fields = line.split()
    if len(fields) not in (5, 6):
        raise EngineError("Invalid engine move response")
    action, row, col, direction, tiles, *score = fields
    try:
        row, col = int(row), int(col)
        if score:
            int(score[0])
    except ValueError as exc:
        raise EngineError("Invalid engine move response") from exc
    if action == "P" and tiles == "-":
        return Move("pass")
    if action in ("X", "E") and re.fullmatch(r"[A-Z?]{1,7}", tiles):
        return Move("exchange", tiles=tiles)
    if action != "M" or direction not in ("H", "V") or not re.fullmatch(r"[A-Za-z.]{1,15}", tiles):
        raise EngineError("Invalid engine move response")
    dr, dc = (0, 1) if direction == "H" else (1, 0)
    cells = []
    for offset, tile in enumerate(tiles):
        r, c = row + dr * offset, col + dc * offset
        if not inside(r, c) or (tile == ".") == (board[r][c] == "."):
            raise EngineError("Invalid engine placement")
        if tile != ".":
            cells.append(Placement(r, c, tile))
    if not cells:
        raise EngineError("Engine placement did not add tiles")
    return Move("play", tuple(cells))


def _read_line(stdout, timeout):
    deadline = time.monotonic() + timeout
    pending = b""
    with selectors.DefaultSelector() as selector:
        selector.register(stdout, selectors.EVENT_READ)
        while b"\n" not in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise EngineError("Engine timed out")
            chunk = os.read(stdout.fileno(), MAX_LINE + 1)
            if not chunk:
                raise EngineError("Engine exited without a move")
            pending += chunk
            if len(pending.split(b"\n", 1)[0]) > MAX_LINE:
                raise EngineError("Engine response exceeded 256 bytes")
    return pending.split(b"\n", 1)[0].decode("ascii")


def _kill_process(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


@dataclass(frozen=True)
class LineEngine:
    name: str
    command: tuple[str, ...]
    timeout: float = 90

    @property
    def available(self):
        binary = self.command[0]
        return Path(binary).is_file() and os.access(binary, os.X_OK)

    def move(self, board, rack, bag_count, unseen, **_):
        request = f"{bag_count} {rack or '-'} {unseen or '-'}\n" + "\n".join(board) + "\n"
        try:
            with subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, cwd="/", env={"PATH": os.defpath, "LANG": "C"},
                start_new_session=True,
            ) as process:
                try:
                    try:
                        process.stdin.write(request.encode("ascii"))
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                    line = _read_line(process.stdout, self.timeout)
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        except (OSError, UnicodeError) as exc:
            raise EngineError("Engine protocol I/O failed") from exc
        return parse_move(line, board)


class AkuruEngine:
    def __init__(self, name, command, *, required_files=(), timeout=90, max_workers=2):
        self.name = name
        self.command = tuple(command)
        self.required_files = tuple(Path(path) for path in required_files)
        self.timeout = timeout
        self.max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._idle = []
        self._closed = False
        ref = weakref.ref(self)
        atexit.register(lambda r=ref: r() and r().close())

    @property
    def available(self):
        binary = self.command[0]
        if not (Path(binary).is_file() and os.access(binary, os.X_OK)):
            return False
        return all(path.is_file() for path in self.required_files)

    def _spawn(self):
        return subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd="/", env={"PATH": os.defpath, "LANG": "C"},
            start_new_session=True,
        )

    def _acquire(self):
        with self._lock:
            while self._idle:
                process = self._idle.pop()
                if process.poll() is None:
                    return process, True
                _kill_process(process)
        return self._spawn(), False

    def _release(self, process):
        keep = False
        with self._lock:
            if not self._closed and process.poll() is None and len(self._idle) < self.max_workers:
                self._idle.append(process)
                keep = True
        if not keep:
            _kill_process(process)

    def close(self):
        with self._lock:
            self._closed = True
            workers, self._idle = self._idle, []
        for process in workers:
            _kill_process(process)

    def move(self, board, rack, bag_count, unseen, *, seed=0, turn=0, seat=0,
             own_score=0, opp_score=0, scoreless_turns=0):
        request = (
            f"{seed} {turn} {seat} {own_score} {opp_score} {bag_count} "
            f"{rack or '-'} {unseen or '-'} {scoreless_turns}\n"
            + "\n".join(board)
            + "\n"
        ).encode("ascii")
        for attempt in range(2):
            try:
                process, reused = self._acquire()
            except OSError as exc:
                raise EngineError("Engine protocol I/O failed") from exc
            try:
                process.stdin.write(request)
                process.stdin.flush()
                line = _read_line(process.stdout, self.timeout)
                move = parse_move(line, board)
            except BrokenPipeError as exc:
                _kill_process(process)
                if reused and attempt == 0:
                    continue
                raise EngineError("Engine protocol I/O failed") from exc
            except EngineError:
                _kill_process(process)
                if reused and attempt == 0 and process.returncode is not None:
                    continue
                raise
            except (OSError, UnicodeError) as exc:
                _kill_process(process)
                raise EngineError("Engine protocol I/O failed") from exc
            self._release(process)
            return move
        raise EngineError("Engine protocol I/O failed")


def opponents(runtime, word_list, extra_json, *, akuru_data=None, akuru_dawg=None,
              akuru_gaddag=None, akuru_max_move_ms=DEFAULT_AKURU_MAX_MOVE_MS, akuru_max_workers=2):
    engine = str(runtime / "bin/csc-engine")
    word_path = Path(word_list)
    word_list = str(word_path)
    data_dir = Path(akuru_data) if akuru_data else runtime / "akuru-data"
    dawg = Path(akuru_dawg) if akuru_dawg else word_path.with_suffix(".dawg")
    gaddag = Path(akuru_gaddag) if akuru_gaddag else word_path.with_suffix(".gaddag")
    entries = {
        "csc-baseline": LineEngine("CSC Baseline", (str(runtime / "bin/greedy-engine"), word_list)),
        "csc-fast": LineEngine("CSC Fast", (engine, word_list, "0")),
        "csc-standard": LineEngine("CSC Standard", (engine, word_list, "8")),
        "csc-deep": LineEngine("CSC Deep", (engine, word_list, "20")),
        "akuru": AkuruEngine(
            "Akuru",
            (
                str(runtime / "bin/akuru-engine"),
                "--data-dir", str(data_dir),
                "--dawg", str(dawg),
                "--gaddag", str(gaddag),
                "--lexicon", "csw24",
                "--max-move-ms", str(max(0, int(akuru_max_move_ms))),
            ),
            required_files=(
                dawg,
                gaddag,
                data_dir / "strategy/csw/superleaves",
                data_dir / "strategy/default/bogowin",
            ),
            max_workers=max(1, int(akuru_max_workers)),
        ),
    }
    if extra_json is None:
        return entries
    extra = json.loads(extra_json)
    if not isinstance(extra, dict):
        raise ValueError("CSC_EXTRA_ENGINES_JSON must be an object keyed by opponent ID")
    for opponent_id, config in extra.items():
        if opponent_id in entries or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", opponent_id):
            raise ValueError("Invalid or duplicate extra opponent ID")
        if not isinstance(config, dict) or set(config) != {"name", "command"}:
            raise ValueError("Each extra engine needs a name and command")
        name, command = config["name"], config["command"]
        if (not isinstance(name, str) or not name.strip() or not isinstance(command, list)
                or not command or not all(isinstance(arg, str) and "\x00" not in arg for arg in command)
                or not Path(command[0]).is_absolute()):
            raise ValueError("Extra engine commands must start with an absolute executable path")
        entries[opponent_id] = LineEngine(name, tuple(command))
    return entries
