"""SQLite journal: opportunities, paper trades, audit log, settings."""

import json
import sqlite3
from datetime import datetime, timezone

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS opportunities (
  id INTEGER PRIMARY KEY, ts TEXT, scan_id TEXT, ticker TEXT, event_ticker TEXT, category TEXT,
  side TEXT, price REAL, p_est REAL, p_low REAL, p_high REAL, ev REAL, ev_conservative REAL,
  decision TEXT, validation TEXT, sources TEXT, model TEXT);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY, ts TEXT, mode TEXT, ticker TEXT, event_ticker TEXT, grp TEXT,
  category TEXT, side TEXT, count REAL, price REAL, fee REAL, slippage REAL, cost REAL,
  p_est REAL, p_low REAL, p_high REAL, market_mid REAL, ev REAL, thesis TEXT, sources TEXT,
  status TEXT DEFAULT 'open', result TEXT, exit_price REAL, pnl REAL, closed_ts TEXT, notes TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Journal:
    def __init__(self, path=DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)

    def audit(self, kind, payload):
        self.con.execute("INSERT INTO audit_log(ts, kind, payload) VALUES (?,?,?)",
                         (now(), kind, json.dumps(payload, default=str)))
        self.con.commit()

    def get(self, key, default=None):
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, json.dumps(value)))
        self.con.commit()

    def insert(self, table, row: dict):
        row = {k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v) for k, v in row.items()}
        cols = ",".join(row)
        cur = self.con.execute(f"INSERT INTO {table}({cols}) VALUES ({','.join('?' * len(row))})",
                               tuple(row.values()))
        self.con.commit()
        return cur.lastrowid

    def update(self, table, id_, **fields):
        sets = ",".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), id_))
        self.con.commit()

    def rows(self, sql, *args):
        return [dict(r) for r in self.con.execute(sql, args)]
