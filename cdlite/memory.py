"""SQLite memory with provenance and FTS5 recall when available."""
from __future__ import annotations
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STOPWORDS = frozenset("a about above after again against all am an and any are as at be because been before being below between both but by could did do does doing down during each few for from further had has have having he her here hers herself him himself his how i if in into is it its itself let me more most my nor not of on once only or other our ours ourselves out over own s same she should so some such t than that the their theirs them themselves then there these they this those through to too under until up very was we were what when where which while who whom why with you your yours yourself yourselves".split())
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _terms(text: str) -> list[str]:
    return _TOKEN_RE.findall(str(text).lower())

@dataclass
class Turn:
    """One stored conversation turn."""
    id: int
    ts: str
    role: str
    text: str

@dataclass
class Recall:
    """One recalled fact, always carrying its provenance."""
    text: str
    source: str
    ts: str
    score: float
    id: int | None = None

class Memory:
    """SQLite-backed turns and facts."""
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)  # face page turns run on its server thread
        self._conn.row_factory = sqlite3.Row
        self._fts = False
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL); CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 1.0);")
        try: self._conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(fact_id UNINDEXED, text)"); self._fts = True
        except sqlite3.Error: self._fts = False
        self._conn.commit()

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def add_turn(self, role: str, text: str) -> int:
        """Store one conversation turn and return its id."""
        cursor = self._conn.execute("INSERT INTO turns (ts, role, text) VALUES (?, ?, ?)", (_now(), str(role), str(text)))
        self._conn.commit()
        return int(cursor.lastrowid)

    def recent_turns(self, n: int = 10) -> list[Turn]:
        """Return the most recent ``n`` turns in chronological order."""
        if n <= 0:
            return []
        rows = self._conn.execute("SELECT id, ts, role, text FROM turns ORDER BY id DESC LIMIT ?", (int(n),)).fetchall()
        turns = [Turn(int(r["id"]), str(r["ts"]), str(r["role"]), str(r["text"])) for r in rows]
        turns.reverse()
        return turns

    def remember(self, text: str, source: str, confidence: float = 1.0) -> int:
        """Store a fact with its source and return the fact id."""
        cursor = self._conn.execute("INSERT INTO facts (ts, text, source, confidence) VALUES (?, ?, ?, ?)", (_now(), str(text), str(source), float(confidence)))
        fact_id = int(cursor.lastrowid)
        if self._fts:
            self._conn.execute("INSERT INTO facts_fts (fact_id, text) VALUES (?, ?)", (fact_id, str(text)))
        self._conn.commit()
        return fact_id

    def recall(self, query: str, k: int = 5) -> list[Recall]:
        """Recall facts matching ``query``, best first. Stopword-only queries return []."""
        if k <= 0:
            return []
        terms = [t for t in _terms(query) if t not in STOPWORDS]
        if not terms:
            return []
        if self._fts:
            try:
                return self._recall_fts(terms, int(k))
            except sqlite3.Error:
                pass
        return self._recall_like(terms, int(k))

    def _recall_fts(self, terms: list[str], k: int) -> list[Recall]:
        match = " OR ".join('"' + term.replace('"', "") + '"' for term in terms)
        rows = self._conn.execute("SELECT f.id, f.text, f.source, f.ts, bm25(facts_fts) AS rank FROM facts_fts JOIN facts f ON f.id = facts_fts.fact_id WHERE facts_fts MATCH ? ORDER BY rank ASC LIMIT ?", (match, k)).fetchall()
        return [Recall(str(r["text"]), str(r["source"]), str(r["ts"]), -float(r["rank"]) if r["rank"] is not None else 0.0, id=int(r["id"])) for r in rows]

    def _recall_like(self, terms: list[str], k: int) -> list[Recall]:
        """Score facts by term overlap. Used without FTS5."""
        scored = []
        for row in self._conn.execute("SELECT id, text, source, ts FROM facts ORDER BY id"):
            hits = sum(1 for term in terms if term in str(row["text"]).lower())
            if hits:
                scored.append(Recall(str(row["text"]), str(row["source"]), str(row["ts"]), float(hits), id=int(row["id"])))
        scored.sort(key=lambda r: (-r.score, r.id or 0))
        return scored[:k]

    def facts(self, limit: int = 200) -> list[Recall]:
        """Every stored fact, newest first, with its provenance."""
        rows = self._conn.execute("SELECT id, text, source, ts FROM facts ORDER BY id DESC LIMIT ?", (max(0, int(limit)),)).fetchall()
        return [Recall(str(r["text"]), str(r["source"]), str(r["ts"]), 0.0, id=int(r["id"])) for r in rows]

    def forget(self, fact_id: int) -> bool:
        """Delete one fact. Returns True when a fact was removed."""
        if self._fts:
            self._conn.execute("DELETE FROM facts_fts WHERE fact_id = ?", (int(fact_id),))
        cursor = self._conn.execute("DELETE FROM facts WHERE id = ?", (int(fact_id),))
        self._conn.commit()
        return cursor.rowcount > 0
