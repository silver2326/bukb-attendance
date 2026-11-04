"""Compatibility contract for Supabase PostgreSQL SQL adaptation."""
import os
import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from db_backend import POSTGRES_SCHEMA, CompatRow, PostgresConnection


class FakeCursor:
    rowcount = 2
    def fetchone(self):
        return {'count': 2}
    def fetchall(self):
        return [{'id': 1, 'name': 'test'}]
    def __iter__(self):
        yield {'id': 1, 'name': 'test'}


class FakeConn:
    def __init__(self):
        self.queries = []
    def execute(self, q, params=()):
        self.queries.append((q, params))
        return FakeCursor()


def test_row_and_parameterized_query_adapter():
    con = PostgresConnection.__new__(PostgresConnection)
    con._conn = FakeConn()
    cursor = con.execute('SELECT count(*) FROM users WHERE username=?', ('silver',))
    assert con._conn.queries[0] == ('SELECT count(*) FROM users WHERE username=%s', ('silver',))
    assert cursor.fetchone()[0] == 2
    assert cursor.fetchall()[0]['name'] == 'test'
    assert cursor.rowcount == 2


def test_case_insensitive_order_and_non_public_schema():
    con = PostgresConnection.__new__(PostgresConnection)
    con._conn = FakeConn()
    con.execute('SELECT u.name FROM users u ORDER BY u.name COLLATE NOCASE')
    assert con._conn.queries[0][0].endswith('ORDER BY LOWER(u.name)')
    assert 'CREATE SCHEMA IF NOT EXISTS bukb' in POSTGRES_SCHEMA
    assert 'one_device_per_day' in POSTGRES_SCHEMA
    assert 'app_settings' in POSTGRES_SCHEMA
