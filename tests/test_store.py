import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from csc_play.referee import Game
from csc_play.store import PostgresStore, Store, open_store


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.rowcount = 0
        self._result = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=()):
        text = " ".join(sql.split())
        if text.startswith("CREATE TABLE"):
            return
        if text.startswith("INSERT INTO games"):
            game_id, opponent_id, opponent_name, state = params
            self.rows[game_id] = [game_id, opponent_id, opponent_name, state, 0]
            self.rowcount = 1
        elif text.startswith("SELECT id, opponent_id, opponent_name, state, version FROM games WHERE id = %s"):
            row = self.rows.get(params[0])
            self._result = [tuple(row)] if row else []
        elif text.startswith("SELECT id, opponent_id, opponent_name, state, version FROM games ORDER BY"):
            self._result = [tuple(row) for row in self.rows.values()]
        elif text.startswith("UPDATE games SET state = %s"):
            state, game_id, version = params
            row = self.rows.get(game_id)
            if row and row[4] == version:
                row[3] = state
                row[4] = version + 1
                self.rowcount = 1
            else:
                self.rowcount = 0
        else:
            raise AssertionError(f"Unexpected SQL: {text}")

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows
        self.commits = 0

    def cursor(self):
        return FakeCursor(self.rows)

    def commit(self):
        self.commits += 1


class StoreTests(unittest.TestCase):
    def test_open_store_uses_sqlite_when_database_url_is_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = open_store(Path(tmp) / "play.db", database_url=None)
            self.assertIsInstance(store, Store)
            saved = store.create("csc-fast", "CSC Fast", Game(1, True))
            self.assertEqual(store.get(saved.id).version, 0)
            self.assertTrue(store.save(saved))
            self.assertFalse(store.save(saved))
            self.assertEqual(store.get(saved.id).version, 1)

    def test_postgres_store_crud_and_optimistic_lock(self):
        rows = {}
        conn = FakeConnection(rows)
        init_calls = []

        class FakePool:
            def __init__(self, dsn, *, min_size, max_size, open, check):
                init_calls.append((dsn, min_size, max_size, open, check))

            @staticmethod
            def check_connection(conn):
                pass

            @contextmanager
            def connection(self):
                yield conn

            def close(self):
                pass

        fake_module = types.SimpleNamespace(ConnectionPool=FakePool)
        with mock.patch.dict(sys.modules, {"psycopg_pool": fake_module}):
            store = open_store(database_url="postgresql://user:pass@host/db?sslmode=require")
            self.assertIsInstance(store, PostgresStore)
            self.assertEqual(init_calls, [("postgresql://user:pass@host/db?sslmode=require", 0, 8, True,
                                           FakePool.check_connection)])
            saved = store.create("csc-fast", "CSC Fast", Game(7, True))
            self.assertEqual(saved.version, 0)
            loaded = store.get(saved.id)
            self.assertEqual(loaded.id, saved.id)
            self.assertEqual(len(store.recent()), 1)
            self.assertTrue(store.save(loaded))
            self.assertFalse(store.save(loaded))
            self.assertEqual(store.get(saved.id).version, 1)
            store.close()


if __name__ == "__main__":
    unittest.main()
