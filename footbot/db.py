# -*- coding: utf-8 -*-
"""Stockage SQLite (WAL) : matchs, cotes, preuves, stats historiques,
recommandations, messages envoyes (anti-doublon), sante des sources, kv/cache."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

_SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
  match_id TEXT PRIMARY KEY,
  source TEXT, kickoff_utc TEXT, home TEXT, away TEXT,
  home_norm TEXT, away_norm TEXT, league TEXT, league_label TEXT,
  referee TEXT, status TEXT, alt_ids TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS quotes (
  match_id TEXT, market_key TEXT, line REAL, outcome TEXT,
  decimal_odds REAL, bookmaker TEXT, source TEXT, fetched_at TEXT,
  PRIMARY KEY (match_id, market_key, line, outcome, bookmaker)
);
CREATE INDEX IF NOT EXISTS idx_quotes_match ON quotes(match_id);
CREATE TABLE IF NOT EXISTS evidence (
  evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
  match_id TEXT, kind TEXT, label TEXT, value TEXT, source TEXT,
  url TEXT, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_evidence_match ON evidence(match_id);
CREATE TABLE IF NOT EXISTS team_stats (
  team_norm TEXT, date TEXT, league TEXT, opponent_norm TEXT, is_home INTEGER,
  payload TEXT, fetched_at TEXT,
  PRIMARY KEY (team_norm, date, opponent_norm, is_home)
);
CREATE TABLE IF NOT EXISTS referee_stats (
  league TEXT, referee TEXT, n_matches INTEGER, yellows_per_match REAL,
  reds_per_match REAL, updated_at TEXT,
  PRIMARY KEY (league, referee)
);
CREATE TABLE IF NOT EXISTS recommendations (
  match_id TEXT, market_key TEXT, line REAL, selection TEXT, odds REAL,
  model_prob REAL, edge REAL, ev REAL, confidence REAL, stake_units REAL,
  payload TEXT, created_at TEXT,
  PRIMARY KEY (match_id, market_key)
);
CREATE TABLE IF NOT EXISTS sent_messages (
  match_id TEXT, market_key TEXT, message_id TEXT, sent_at TEXT,
  PRIMARY KEY (match_id, market_key)
);
CREATE TABLE IF NOT EXISTS outcomes (
  match_id TEXT PRIMARY KEY, home_goals REAL, away_goals REAL, recorded_at TEXT
);
CREATE TABLE IF NOT EXISTS source_health (
  source TEXT PRIMARY KEY, ok INTEGER, err INTEGER, last_ok TEXT, last_err TEXT,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS external_elos (
  source TEXT, team_norm TEXT, club TEXT, country TEXT, level TEXT,
  elo REAL, rank INTEGER, updated_at TEXT,
  PRIMARY KEY (source, team_norm)
);
CREATE TABLE IF NOT EXISTS odds_history (
  match_id TEXT, market_key TEXT, line REAL, outcome TEXT,
  decimal_odds REAL, bookmaker TEXT, source TEXT, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_odds_hist
  ON odds_history(match_id, market_key, line, outcome, bookmaker);
CREATE TABLE IF NOT EXISTS calib (
  bucket INTEGER PRIMARY KEY, n INTEGER, hits REAL, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS result_overrides (
  match_id TEXT PRIMARY KEY, home_goals REAL, away_goals REAL,
  note TEXT, created_utc TEXT
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class DB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ---------- generiques ----------
    def exec(self, sql: str, params: Tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def query(self, sql: str, params: Tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params))

    def kv_set(self, key: str, value: Any) -> None:
        self.exec("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)",
                  (key, json.dumps(value, ensure_ascii=False)))

    def kv_get(self, key: str, default=None):
        rows = self.query("SELECT value FROM kv WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except Exception:
            return default

    # ---------- matchs ----------
    def upsert_match(self, m) -> None:
        self.exec(
            """INSERT OR REPLACE INTO matches
               (match_id, source, kickoff_utc, home, away, home_norm, away_norm,
                league, league_label, referee, status, alt_ids, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (m.match_id, m.source,
             m.kickoff_utc.isoformat() if m.kickoff_utc else None,
             m.home, m.away, m.home_norm, m.away_norm, m.league, m.league_label,
             m.referee, m.status, json.dumps(m.alt_ids), _now_iso()))

    def get_match(self, match_id: str):
        rows = self.query("SELECT * FROM matches WHERE match_id=?", (match_id,))
        return dict(rows[0]) if rows else None

    def matches_in_window(self, start_iso: str, end_iso: str, statuses=("scheduled", "live")):
        q = "SELECT * FROM matches WHERE kickoff_utc IS NOT NULL AND kickoff_utc>=? " \
            "AND kickoff_utc<=? AND status IN (%s) ORDER BY kickoff_utc" % ",".join("?" * len(statuses))
        return [dict(r) for r in self.query(q, (start_iso, end_iso, *statuses))]

    # ---------- cotes ----------
    def save_quotes(self, quotes) -> int:
        n = 0
        for q in quotes:
            try:
                self.exec(
                    """INSERT OR REPLACE INTO quotes
                       (match_id, market_key, line, outcome, decimal_odds, bookmaker,
                        source, fetched_at) VALUES (?,?,?,?,?,?,?,?)""",
                    (q.match_id, q.market_key, q.line, q.outcome, float(q.decimal_odds),
                     q.bookmaker, q.source, q.fetched_at.isoformat()))
                n += 1
            except Exception:
                continue
        return n

    def best_quotes(self, match_id: str) -> Dict[Tuple[str, Optional[float], str], Dict]:
        """Meilleure cote (max decimal) par (market_key, line, outcome)."""
        rows = self.query(
            """SELECT market_key, line, outcome, MAX(decimal_odds) AS odds, bookmaker, source
               FROM quotes WHERE match_id=? GROUP BY market_key, line, outcome""",
            (match_id,))
        return {(r["market_key"], r["line"], r["outcome"]): dict(r) for r in rows}

    def quotes_fetched_at(self, match_id: str) -> Optional[str]:
        rows = self.query("SELECT MAX(fetched_at) AS t FROM quotes WHERE match_id=?", (match_id,))
        return rows[0]["t"] if rows and rows[0]["t"] else None

    # ---------- preuves ----------
    def add_evidence(self, ev) -> int:
        cur = self._conn.execute(
            """INSERT INTO evidence(match_id, kind, label, value, source, url, fetched_at)
               VALUES (?,?,?,?,?,?,?)""",
            (ev.match_id, ev.kind, ev.label, json.dumps(ev.value, ensure_ascii=False),
             ev.source, ev.url, ev.fetched_at.isoformat()))
        self._conn.commit()
        return cur.lastrowid

    def evidence_for(self, match_id: str):
        out = []
        for r in self.query("SELECT * FROM evidence WHERE match_id=? ORDER BY evidence_id DESC LIMIT 40",
                            (match_id,)):
            d = dict(r)
            try:
                d["value"] = json.loads(d["value"])
            except Exception:
                pass
            out.append(d)
        return out

    # ---------- stats equipes / arbitres ----------
    def save_team_stats(self, team_norm: str, rows) -> None:
        for s in rows:
            self.exec(
                """INSERT OR REPLACE INTO team_stats
                   (team_norm, date, league, opponent_norm, is_home, payload, fetched_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (team_norm, s.date, s.league, s.opponent_norm, int(bool(s.is_home)),
                 json.dumps(s.__dict__, ensure_ascii=False), _now_iso()))

    def merge_team_stats(self, team_norm: str, rows) -> int:
        """Fusion NON destructive (xG Understat/FBref vs ESPN) : complete les
        champs manquants des lignes existantes (meme cle match) sans jamais
        ecraser une valeur deja connue (corners/tirs ESPN restent, le xG s'ajoute)."""
        n = 0
        for s in rows:
            try:
                found = self.query(
                    "SELECT payload FROM team_stats WHERE team_norm=? AND date=? "
                    "AND opponent_norm=? AND is_home=?",
                    (team_norm, s.date, s.opponent_norm, int(bool(s.is_home))))
                if not found:
                    self.save_team_stats(team_norm, [s])
                    n += 1
                    continue
                d = json.loads(found[0]["payload"] or "{}")
                changed = False
                for k, v in s.__dict__.items():
                    if k in ("date", "league", "opponent_norm", "is_home"):
                        continue
                    cur = d.get(k)
                    if v is not None and (cur is None or cur == ""):
                        d[k] = v
                        changed = True
                if changed:
                    self.exec(
                        "UPDATE team_stats SET payload=?, fetched_at=? WHERE "
                        "team_norm=? AND date=? AND opponent_norm=? AND is_home=?",
                        (json.dumps(d, ensure_ascii=False), _now_iso(),
                         team_norm, s.date, s.opponent_norm, int(bool(s.is_home))))
                    n += 1
            except Exception:
                continue
        return n

    def team_history(self, team_norm: str, limit: int = 20):
        rows = self.query(
            "SELECT payload FROM team_stats WHERE team_norm=? ORDER BY date DESC LIMIT ?",
            (team_norm, limit))
        from .models import MatchStats
        out = []
        for r in rows:
            try:
                d = json.loads(r["payload"])
                out.append(MatchStats(**d))
            except Exception:
                continue
        return out

    def save_referee(self, league: str, referee: str, n: int, ypm: float, rpm: float) -> None:
        self.exec("INSERT OR REPLACE INTO referee_stats VALUES (?,?,?,?,?,?)",
                  (league, referee, n, ypm, rpm, _now_iso()))

    def referee(self, league: str, referee: str):
        if not referee:
            return None
        rows = self.query("SELECT * FROM referee_stats WHERE league=? AND referee=?",
                          (league, referee))
        return dict(rows[0]) if rows else None

    # ---------- recommandations / envois / resultats ----------
    def save_recommendation(self, rec) -> None:
        self.exec(
            """INSERT OR REPLACE INTO recommendations
               (match_id, market_key, line, selection, odds, model_prob, edge, ev,
                confidence, stake_units, payload, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (rec.match_id, rec.market_key, rec.line, rec.selection, rec.odds,
             rec.model_prob, rec.edge, rec.ev, rec.confidence, rec.stake_units,
             json.dumps({"alternates": rec.alternates, "risks": rec.risks,
                        "bookmaker": rec.bookmaker,
                        "outcome": getattr(rec, "outcome", "")}, ensure_ascii=False),
            rec.created_at.isoformat()))

    def sent(self, match_id: str, market_key: str) -> bool:
        return bool(self.query("SELECT 1 FROM sent_messages WHERE match_id=? AND market_key=?",
                               (match_id, market_key)))

    def mark_sent(self, match_id: str, market_key: str, message_id: str) -> None:
        self.exec("INSERT OR REPLACE INTO sent_messages VALUES (?,?,?,?)",
                  (match_id, market_key, str(message_id), _now_iso()))

    def save_outcome(self, match_id: str, hg: float, ag: float) -> None:
        self.exec("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?)",
                  (match_id, hg, ag, _now_iso()))

    # ---------- corrections manuelles (bouton Telegram / /corriger) ----------
    def set_result_override(self, match_id: str, hg: float, ag: float,
                            note: str = "manual") -> None:
        """Resultat impose par l'utilisateur : fait foi sur les sources auto."""
        self.exec(
            """INSERT OR REPLACE INTO result_overrides
               (match_id, home_goals, away_goals, note, created_utc)
               VALUES (?,?,?,?,?)""",
            (match_id, float(hg), float(ag), note, _now_iso()))

    def get_result_override(self, match_id: str):
        rows = self.query("SELECT * FROM result_overrides WHERE match_id=?", (match_id,))
        return dict(rows[0]) if rows else None

    def pending_outcomes(self, before_iso: str):
        return [dict(r) for r in self.query(
            """SELECT m.* FROM matches m
               WHERE m.kickoff_utc < ? AND m.status='scheduled'
               AND m.match_id NOT IN (SELECT match_id FROM outcomes) LIMIT 200""",
            (before_iso,))]

    def recommendations_without_outcome(self):
        return [dict(r) for r in self.query(
            """SELECT * FROM recommendations
               WHERE match_id IN (SELECT match_id FROM outcomes)
               AND match_id NOT IN (SELECT match_id FROM sent_messages WHERE market_key LIKE '%RES%')""")]

    # ---------- ratings externes (ClubElo) ----------
    def upsert_external_elos(self, source: str, rows) -> int:
        n = 0
        now = _now_iso()
        with self._lock:
            for r in rows:
                try:
                    self._conn.execute(
                        """INSERT OR REPLACE INTO external_elos
                           (source, team_norm, club, country, level, elo, rank, updated_at)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (source, r.get("norm") or "", r.get("club") or "",
                         r.get("country") or "", r.get("level") or "",
                         float(r.get("elo") or 0.0), r.get("rank"), now))
                    n += 1
                except Exception:
                    continue
            self._conn.commit()
        return n

    def external_elos(self, source: Optional[str] = None) -> Dict[str, Dict]:
        q = "SELECT * FROM external_elos"
        params: Tuple = ()
        if source:
            q += " WHERE source=?"
            params = (source,)
        return {r["team_norm"]: dict(r) for r in self.query(q, params)}

    # ---------- historique des cotes (drift / mouvement de marche) ----------
    def append_odds_history(self, quotes) -> int:
        """Snapshot append-only borne : insere seulement si la cote a change pour
        (match, marche, ligne, issue, bookmaker) ou si le dernier point > 24 h."""
        n = 0
        now = _now_iso()
        with self._lock:
            for q in quotes:
                try:
                    key = (q.match_id, q.market_key, q.line, q.outcome, q.bookmaker)
                    row = self._conn.execute(
                        """SELECT decimal_odds, fetched_at FROM odds_history
                           WHERE match_id=? AND market_key=? AND line IS ? AND outcome=?
                             AND bookmaker=? ORDER BY fetched_at DESC LIMIT 1""",
                        key).fetchone()
                    if row:
                        changed = abs(float(row["decimal_odds"]) - float(q.decimal_odds)) > 1e-9
                        try:
                            old = datetime.fromisoformat(row["fetched_at"])
                            recent = (datetime.now(timezone.utc) - old).total_seconds() < 24 * 3600
                        except Exception:
                            recent = False
                        if not changed and recent:
                            continue
                    self._conn.execute(
                        """INSERT INTO odds_history
                           (match_id, market_key, line, outcome, decimal_odds, bookmaker,
                            source, fetched_at) VALUES (?,?,?,?,?,?,?,?)""",
                        (q.match_id, q.market_key, q.line, q.outcome,
                         float(q.decimal_odds), q.bookmaker, q.source, now))
                    n += 1
                except Exception:
                    continue
            self._conn.commit()
        return n

    def odds_history_for(self, match_id: str, limit: int = 400):
        return [dict(r) for r in self.query(
            """SELECT * FROM odds_history WHERE match_id=?
               ORDER BY fetched_at DESC LIMIT ?""", (match_id, limit))]

    # ---------- calibration (Beta-Binomial par bucket) ----------
    def calib_bin(self, bucket: int):
        rows = self.query("SELECT n, hits FROM calib WHERE bucket=?", (int(bucket),))
        if not rows:
            return None
        return (rows[0]["n"], rows[0]["hits"])

    def calib_update(self, bucket: int, p: float, hit: float) -> None:
        self.exec(
            """INSERT INTO calib(bucket, n, hits, updated_at) VALUES (?,1,?,?)
               ON CONFLICT(bucket) DO UPDATE SET n = n + 1,
                 hits = hits + excluded.hits, updated_at = excluded.updated_at""",
            (int(bucket), float(hit), _now_iso()))

    # ---------- sante sources ----------
    def record_health(self, source: str, ok: bool, error: str = "") -> None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM source_health WHERE source=?", (source,)).fetchone()
            if row:
                okc = row["ok"] + (1 if ok else 0)
                errc = row["err"] + (0 if ok else 1)
                self._conn.execute(
                    "UPDATE source_health SET ok=?, err=?, last_ok=?, last_err=?, last_error=? WHERE source=?",
                    (okc, errc,
                     _now_iso() if ok else row["last_ok"],
                     _now_iso() if not ok else row["last_err"],
                     error[:300] if not ok else row["last_error"], source))
            else:
                self._conn.execute(
                    "INSERT INTO source_health VALUES (?,?,?,?,?,?)",
                    (source, 1 if ok else 0, 0 if ok else 1,
                     _now_iso() if ok else None, None if ok else _now_iso(),
                     error[:300] if not ok else ""))
            self._conn.commit()

    def health(self) -> Dict[str, Dict]:
        return {r["source"]: dict(r) for r in self.query("SELECT * FROM source_health")}
