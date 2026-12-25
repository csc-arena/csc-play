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
        db = sqlite3.connect(self.path, timeout=5.0)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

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


class PostgresStore:
    def __init__(self, dsn, *, min_size=0, max_size=8):
        try:
            from psycopg_pool import ConnectionPool
        except ImportError as exc:
            raise RuntimeError("psycopg_pool is required when DATABASE_URL is set") from exc
        # An idle database can close pooled connections, so test each one before use.
        self.pool = ConnectionPool(dsn, min_size=min_size, max_size=max_size, open=True,
                                   check=ConnectionPool.check_connection)
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS games (
                    id TEXT PRIMARY KEY,
                    opponent_id TEXT NOT NULL,
                    opponent_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.commit()

    def close(self):
        self.pool.close()

    def create(self, opponent_id, opponent_name, game):
        game_id = uuid.uuid4().hex
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO games (id, opponent_id, opponent_name, state) VALUES (%s, %s, %s, %s)",
                (game_id, opponent_id, opponent_name, json.dumps(vars(game))),
            )
            conn.commit()
        return SavedGame(game_id, opponent_id, opponent_name, game, 0)

    def get(self, game_id):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, opponent_id, opponent_name, state, version FROM games WHERE id = %s",
                (game_id,),
            )
            row = cur.fetchone()
        return Store.saved(row) if row else None

    def recent(self):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT id, opponent_id, opponent_name, state, version FROM games
                ORDER BY updated_at DESC, id DESC LIMIT 20
            """)
            rows = cur.fetchall()
        return [Store.saved(row) for row in rows]

    def save(self, saved):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("""
                UPDATE games SET state = %s, version = version + 1, updated_at = NOW()
                WHERE id = %s AND version = %s
            """, (json.dumps(vars(saved.game)), saved.id, saved.version))
            updated = cur.rowcount == 1
            conn.commit()
        return updated


def open_store(db_path=None, database_url=None):
    if database_url:
        return PostgresStore(database_url)
    return Store(db_path)
