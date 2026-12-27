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
  match_id TEXT PRIMARY KEY, home_goals REAL, away_goals REAL, recorded_at TEXT,
  stats TEXT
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
CREATE TABLE IF NOT EXISTS calib_market (
  market_key TEXT, bucket INTEGER, n INTEGER, hits REAL, updated_at TEXT,
  PRIMARY KEY (market_key, bucket)
);
CREATE TABLE IF NOT EXISTS result_overrides (
  match_id TEXT PRIMARY KEY, home_goals REAL, away_goals REAL,
  note TEXT, created_utc TEXT
);
CREATE TABLE IF NOT EXISTS agent_findings (
  finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
  match_id TEXT, agent TEXT, kind TEXT, claim TEXT, stance TEXT,
  weight REAL, payload TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_findings ON agent_findings(match_id);
CREATE TABLE IF NOT EXISTS agent_scores (
  agent TEXT PRIMARY KEY, n_claims INTEGER, acc REAL, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS value_verdicts (
  match_id TEXT, market_key TEXT, verdict TEXT, value_score REAL,
  reasons TEXT, payload TEXT, scored INTEGER DEFAULT 0, created_at TEXT,
  PRIMARY KEY (match_id, market_key)
);
CREATE TABLE IF NOT EXISTS conscience_lessons (
  rule TEXT PRIMARY KEY, n_reject INTEGER, n_reject_wrong INTEGER,
  n_support INTEGER, n_support_wrong INTEGER, updated_at TEXT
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
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Migrations douces : ajoute les colonnes manquantes sans perte."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(recommendations)")}
        if "closing_odds" not in cols:
            self._conn.execute("ALTER TABLE recommendations ADD COLUMN closing_odds REAL")
        if "clv" not in cols:
            self._conn.execute("ALTER TABLE recommendations ADD COLUMN clv REAL")
        if "hit" not in cols:
            self._conn.execute("ALTER TABLE recommendations ADD COLUMN hit REAL")
        if "profit" not in cols:
            self._conn.execute("ALTER TABLE recommendations ADD COLUMN profit REAL")
        if "settled_at" not in cols:
            self._conn.execute("ALTER TABLE recommendations ADD COLUMN settled_at TEXT")
        ocols = {r["name"] for r in self._conn.execute("PRAGMA table_info(outcomes)")}
        if "stats" not in ocols:
            self._conn.execute("ALTER TABLE outcomes ADD COLUMN stats TEXT")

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
        """Meilleure cote REELLEMENT JOUABLE (max decimal) par (market_key, line,
        outcome). Les pseudo-books agreges (Max/Avg/Marathon) et les cotes de
        cloture sont exclus AVANT le max : ce ne sont pas des prix disponibles
        a la prise, et les laisser gagner faussait l'EV, l'edge, la diversite de
        bookmakers comptee par le selecteur et la cote affichee."""
        from .engine.market import is_ignored_book
        rows = self.query(
            """SELECT market_key, line, outcome, decimal_odds, bookmaker, source
               FROM quotes WHERE match_id=?""", (match_id,))
        out: Dict[Tuple[str, Optional[float], str], Dict] = {}
        for r in rows:
            try:
                odds = float(r["decimal_odds"] or 0)
            except (TypeError, ValueError):
                continue
            if odds <= 1.0 or is_ignored_book(r["bookmaker"] or ""):
                continue
            key = (r["market_key"], r["line"], r["outcome"])
            cur = out.get(key)
            if cur is None or odds > float(cur["odds"]):
                out[key] = {"market_key": r["market_key"], "line": r["line"],
                            "outcome": r["outcome"], "odds": odds,
                            "bookmaker": r["bookmaker"], "source": r["source"]}
        return out

    def all_quotes(self, match_id: str) -> List[Dict]:
        """Dernière cote par (marché, ligne, issue, bookmaker) — base du
        consensus de-vig (une seule ligne par book, la plus récente)."""
        return [dict(r) for r in self.query(
            """SELECT market_key, line, outcome, decimal_odds, bookmaker, source,
                      MAX(fetched_at) AS fetched_at
               FROM quotes WHERE match_id=?
               GROUP BY market_key, line, outcome, bookmaker""", (match_id,))]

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
                        "outcome": getattr(rec, "outcome", ""),
                        "conscience": getattr(rec, "conscience", {}),
                        "agents": getattr(rec, "agents", [])}, ensure_ascii=False),
            rec.created_at.isoformat()))

    def sent(self, match_id: str, market_key: str) -> bool:
        return bool(self.query("SELECT 1 FROM sent_messages WHERE match_id=? AND market_key=?",
                               (match_id, market_key)))

    def mark_sent(self, match_id: str, market_key: str, message_id: str) -> None:
        self.exec("INSERT OR REPLACE INTO sent_messages VALUES (?,?,?,?)",
                  (match_id, market_key, str(message_id), _now_iso()))

    def save_outcome(self, match_id: str, hg: float, ag: float,
                     stats: Optional[dict] = None) -> None:
        """Enregistre le resultat. `stats` : compteurs secondaires optionnels
        (corners_home/away, yellows_home/away, shots_home/away, sot_home/away)
        qui permettent de regler CORNERS / CARDS_Y / SHOTS / SHOTS_OT."""
        st = json.dumps(stats, ensure_ascii=False, sort_keys=True) if stats else None
        self.exec(
            "INSERT OR REPLACE INTO outcomes (match_id, home_goals, away_goals, "
            "recorded_at, stats) VALUES (?,?,?,?,?)",
            (match_id, hg, ag, _now_iso(), st))

    def outcome_stats(self, match_id: str) -> Optional[dict]:
        """Compteurs secondaires persistes pour ce match (dict) ou None."""
        rows = self.query("SELECT stats FROM outcomes WHERE match_id=?", (match_id,))
        if not rows or not rows[0]["stats"]:
            return None
        try:
            d = json.loads(rows[0]["stats"])
        except Exception:
            return None
        return d if isinstance(d, dict) and d else None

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
        """Matchs en attente de résultat : inclut les matchs passés 'live'
        (posé par la fusion quand ESPN voit le match en cours) — sinon un match
        passé live n'était JAMAIS résolu (ni calibration ni apprentissage)."""
        return [dict(r) for r in self.query(
            """SELECT m.* FROM matches m
               WHERE m.kickoff_utc < ? AND m.status IN ('scheduled','live')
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

    def calib_bin_market(self, market_key: str, bucket: int):
        """Bucket de calibration propre a un marche (1X2 / TOTAL / AH...)."""
        rows = self.query(
            "SELECT n, hits FROM calib_market WHERE market_key=? AND bucket=?",
            (str(market_key), int(bucket)))
        if not rows:
            return None
        return (rows[0]["n"], rows[0]["hits"])

    def calib_update_market(self, market_key: str, bucket: int, p: float, hit: float) -> None:
        self.exec(
            """INSERT INTO calib_market(market_key, bucket, n, hits, updated_at)
               VALUES (?,?,1,?,?)
               ON CONFLICT(market_key, bucket) DO UPDATE SET n = n + 1,
                 hits = hits + excluded.hits, updated_at = excluded.updated_at""",
            (str(market_key), int(bucket), float(hit), _now_iso()))

    # ---------- CLV (Closing Line Value) ----------
    def set_clv(self, match_id: str, market_key: str, closing_odds: float,
                clv: float) -> None:
        self.exec(
            "UPDATE recommendations SET closing_odds=?, clv=? "
            "WHERE match_id=? AND market_key=?",
            (float(closing_odds), float(clv), match_id, market_key))

    def clv_stats(self) -> Dict[str, float]:
        """Stats CLV : n paris mesures, CLV moyen, nb de clotures battues."""
        rows = self.query(
            "SELECT COUNT(*) AS n, AVG(clv) AS avg_clv, "
            "SUM(CASE WHEN clv > 0 THEN 1 ELSE 0 END) AS beat "
            "FROM recommendations WHERE clv IS NOT NULL")
        if not rows:
            return {"n": 0, "avg": 0.0, "beat": 0}
        r = rows[0]
        return {"n": int(r["n"] or 0), "avg": float(r["avg_clv"] or 0.0),
                "beat": int(r["beat"] or 0)}

    # ---------- reglement des recos (performance en production) ----------
    def settle_recommendation(self, match_id: str, market_key: str,
                              hit: float, profit: float) -> None:
        """Enregistre le reglement d'une reco (hit 1/0.5/0, profit en unites)."""
        self.exec(
            "UPDATE recommendations SET hit=?, profit=?, settled_at=? "
            "WHERE match_id=? AND market_key=?",
            (float(hit), float(profit), _now_iso(), match_id, market_key))

    def perf_rows(self) -> List[Dict[str, Any]]:
        """Recos reglees + drapeau 'sent' (poussee Telegram, initial ou maj)."""
        rows = self.query(
            "SELECT r.*, CASE WHEN EXISTS ("
            " SELECT 1 FROM sent_messages s WHERE s.match_id = r.match_id"
            " AND (s.market_key = r.market_key OR s.market_key = r.market_key || '|UPD')"
            ") THEN 1 ELSE 0 END AS sent "
            "FROM recommendations r WHERE r.hit IS NOT NULL")
        return [dict(r) for r in rows]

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

    # ---------- agents IA / conscience (findings, scores, verdicts, lecons) ----------
    def add_agent_finding(self, agent: str, match_id: str, kind: str, claim: str,
                          stance: str, weight: float, payload: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO agent_findings
                   (match_id, agent, kind, claim, stance, weight, payload, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (match_id, agent, kind, claim, stance, float(weight), payload, _now_iso()))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def agent_findings(self, match_id: str) -> List[Dict]:
        return [dict(r) for r in self.query(
            "SELECT * FROM agent_findings WHERE match_id=? ORDER BY finding_id",
            (match_id,))]

    def clear_agent_findings(self, match_id: str) -> None:
        self.exec("DELETE FROM agent_findings WHERE match_id=?", (match_id,))

    def agent_score(self, agent: str) -> Optional[Dict]:
        rows = self.query("SELECT * FROM agent_scores WHERE agent=?", (agent,))
        return dict(rows[0]) if rows else None

    def agent_bump(self, agent: str, hit_adj: float, lr: float = 0.12) -> None:
        """Mise a jour EMWA de la precision de l'agent : acc = acc + lr*(hit - acc).
        hit_adj in [0..1] (1 reussite, 0 echec, 0.5 push/indetermine).
        Premiere observation : prior neutre 0.5 (l'agent ne nait ni bon ni mauvais)."""
        hit_adj = min(1.0, max(0.0, float(hit_adj)))
        first_acc = 0.5 + float(lr) * (hit_adj - 0.5)
        self.exec(
            """INSERT INTO agent_scores(agent, n_claims, acc, updated_at)
               VALUES (?,1,?,?)
               ON CONFLICT(agent) DO UPDATE SET
                 n_claims = n_claims + 1,
                 acc = max(0.0, min(1.0, agent_scores.acc + ? * (? - agent_scores.acc))),
                 updated_at = excluded.updated_at""",
            (agent, first_acc, _now_iso(), float(lr), hit_adj))

    def save_verdict(self, match_id: str, market_key: str, verdict: str,
                     value_score: float, reasons: List[str], payload: Dict) -> None:
        self.exec(
            """INSERT OR REPLACE INTO value_verdicts
               (match_id, market_key, verdict, value_score, reasons, payload, scored, created_at)
               VALUES (?,?,?,?,?,?,0,?)""",
            (match_id, market_key, verdict, float(value_score),
             json.dumps(reasons, ensure_ascii=False),
             json.dumps(payload, ensure_ascii=False), _now_iso()))

    def verdict_for(self, match_id: str, market_key: str) -> Optional[Dict]:
        rows = self.query("SELECT * FROM value_verdicts WHERE match_id=? AND market_key=?",
                          (match_id, market_key))
        return dict(rows[0]) if rows else None

    def verdicts_recent(self, limit: int = 50) -> List[Dict]:
        return [dict(r) for r in self.query(
            """SELECT v.*, m.home, m.away, m.kickoff_utc AS ko
               FROM value_verdicts v LEFT JOIN matches m ON m.match_id = v.match_id
               ORDER BY v.created_at DESC LIMIT ?""", (int(limit),))]

    def unscored_verdicts(self) -> List[Dict]:
        """Verdicts non encore evalues dont le match a un resultat connu."""
        return [dict(r) for r in self.query(
            """SELECT v.* FROM value_verdicts v
               JOIN outcomes o ON o.match_id = v.match_id
               WHERE v.scored = 0 LIMIT 200""")]

    def mark_verdict_scored(self, match_id: str, market_key: str) -> None:
        self.exec("UPDATE value_verdicts SET scored=1 WHERE match_id=? AND market_key=?",
                  (match_id, market_key))

    def lesson_bump(self, rule: str, field: str) -> None:
        """field in {n_reject, n_reject_wrong, n_support, n_support_wrong}."""
        cols = {"n_reject", "n_reject_wrong", "n_support", "n_support_wrong"}
        if field not in cols:
            raise ValueError("champ lecon inconnu : %s" % field)
        self.exec(
            """INSERT INTO conscience_lessons(rule, {f}, updated_at) VALUES (?,1,?)
               ON CONFLICT(rule) DO UPDATE SET {f} = {f} + 1,
                 updated_at = excluded.updated_at""".format(f=field),
            (rule, _now_iso()))

    def lessons(self) -> Dict[str, Dict]:
        return {r["rule"]: dict(r) for r in self.query("SELECT * FROM conscience_lessons")}

    def agent_findings_cleanup(self, keep_days: int = 120) -> int:
        """Purge anti-crevasse : supprime les findings anciens (DB qui grossit)."""
        cur = self._conn.execute(
            """DELETE FROM agent_findings WHERE created_at < datetime('now', ?)""",
            ("-%d days" % int(keep_days),))
        self._conn.commit()
        return int(cur.rowcount or 0)
