import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .referee import Game

REPO = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class SavedGame:
    id: str
    opponent_id: str
    opponent_name: str
    game: Game
    version: int


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()
        if self.path.is_relative_to(REPO):
            raise ValueError("CSC_PLAY_DB must be outside the repository")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS games (
                    id TEXT PRIMARY KEY,
                    opponent_id TEXT NOT NULL,
                    opponent_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def connect(self):
        return sqlite3.connect(self.path)

    def create(self, opponent_id, opponent_name, game):
        game_id = uuid.uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO games (id, opponent_id, opponent_name, state) VALUES (?, ?, ?, ?)",
                       (game_id, opponent_id, opponent_name, json.dumps(vars(game))))
        return SavedGame(game_id, opponent_id, opponent_name, game, 0)

    @staticmethod
    def saved(row):
        game_id, opponent_id, opponent_name, state, version = row
        return SavedGame(game_id, opponent_id, opponent_name, Game.restore(json.loads(state)), version)

    def get(self, game_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT id, opponent_id, opponent_name, state, version FROM games WHERE id = ?",
                             (game_id,)).fetchone()
        return self.saved(row) if row else None

    def recent(self):
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT id, opponent_id, opponent_name, state, version FROM games
                ORDER BY updated_at DESC, rowid DESC LIMIT 20
            """).fetchall()
        return [self.saved(row) for row in rows]

    def save(self, saved):
        with closing(self.connect()) as db, db:
            result = db.execute("""
                UPDATE games SET state = ?, version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND version = ?
            """, (json.dumps(vars(saved.game)), saved.id, saved.version))
            return result.rowcount == 1
