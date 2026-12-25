import json
import os
import re
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .referee import Move, Placement, inside

RUNTIME = Path("/home/ubuntu/csc-runtime")
MAX_LINE = 256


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


@dataclass(frozen=True)
class LineEngine:
    name: str
    command: tuple[str, ...]
    timeout: float = 90
    takes_seconds: bool = False

    @property
    def available(self):
        binary = self.command[0]
        return Path(binary).is_file() and os.access(binary, os.X_OK)

    def move(self, board, rack, bag_count, unseen, seconds=None):
        command = self.command
        if self.takes_seconds and seconds is not None:
            command += (f"{seconds:.3f}",)
        request = f"{bag_count} {rack or '-'} {unseen or '-'}\n" + "\n".join(board) + "\n"
        try:
            with subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, cwd="/", env={"PATH": os.defpath, "LANG": "C"},
                start_new_session=True,
            ) as process:
                try:
                    try:
                        process.stdin.write(request.encode("ascii"))
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                    line = self.read_line(process.stdout)
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        except (OSError, UnicodeError) as exc:
            raise EngineError("Engine protocol I/O failed") from exc
        return parse_move(line, board)

    def read_line(self, stdout):
        deadline = time.monotonic() + self.timeout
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


def opponents(runtime, word_list, extra_json):
    engine = str(runtime / "bin/csc-engine")
    word_list = str(word_list)
    entries = {
        "csc-baseline": LineEngine("CSC Baseline", (str(runtime / "bin/greedy-engine"), word_list)),
        "csc-fast": LineEngine("CSC Fast", (engine, word_list, "0")),
        "csc-standard": LineEngine("CSC Standard", (engine, word_list, "8"), takes_seconds=True),
        "csc-deep": LineEngine("CSC Deep", (engine, word_list, "20"), takes_seconds=True),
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
