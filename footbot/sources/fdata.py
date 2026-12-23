# -*- coding: utf-8 -*-
"""Source primaire : football-data.co.uk (CSV publics, gratuits).

- fixtures.csv : matchs a venir + cotes 1X2 / Over-Under 2.5 / Handicap asiatique
  multi-bookmakers + arbitre.
- mmz4281/{saison}/{DIV}.csv : historique complet par match : buts, xG (HxG/AxG),
  tirs (HS/AS), tirs cadrés (HST/AST), fautes (HF/AF), corners (HC/AC),
  cartons (HY/AY/HR/AR), arbitre + cotes de clôture -> bases du modele.
En-têtes vérifiés live le 2026-11-26 (sondes tools/probe*.py).
"""
import csv
import io
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from ..models import Match, MatchStats, Quote, utcnow
from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://www.football-data.co.uk"

# Familles de colonnes cotes (prefixes verifiés sur fixtures.csv / E0.csv)
_HDA_BOOKS = {"B365", "BFD", "BV", "BW", "PP", "SKB", "Max", "Avg", "BFE",
              "PSCH", "GB", "LB", "SO", "SB", "SY", "BS"}
_LONDON = ZoneInfo("Europe/London")


def _to_float(x) -> Optional[float]:
    try:
        v = float(str(x).strip())
        return v if v > 0 else None
    except Exception:
        return None


def _to_count(x) -> Optional[float]:
    """Compteur (buts, tirs, corners, cartons, xG) : 0.0 est une MESURE valide ;
    None = donnee absente. _to_float (v > 0) transformait tout zero en donnee
    manquante — un match 0-0, 1-0 ne resolvait JAMAIS le resultat fdata, et un
    xG nul etait efface."""
    try:
        v = float(str(x).strip())
    except Exception:
        return None
    if v != v or v in (float("inf"), float("-inf")) or v < 0:
        return None
    return v


def _to_xg(x) -> Optional[float]:
    """Alias historique de _to_count pour les colonnes xG (HxG/AxG)."""
    return _to_count(x)


def _to_ah_line(x) -> Optional[float]:
    """Ligne de handicap asiatique : peut être négative (domicile favori, ex.
    AHh=-0.5) ou nulle (match équilibré). _to_float la rejetait (v > 0), ce qui
    supprimait silencieusement TOUS les paris AH sur un favori à domicile."""
    try:
        v = float(str(x).strip())
    except Exception:
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def parse_fdata_date(s: str) -> Optional[date]:
    s = (s or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.year < 2000:
                dt = dt.replace(year=2000 + dt.year)
            return dt.date()
        except ValueError:
            continue
    return None


def parse_hhmm(s: str) -> Optional[Tuple[int, int]]:
    s = (s or "").strip()
    if not s:
        return None
    try:
        h, m = s.split(":")[:2]
        return int(h) % 24, int(m) % 60
    except Exception:
        return None


def kickoff_utc(date_str: str, time_str: Optional[str]) -> Optional[datetime]:
    d = parse_fdata_date(date_str)
    if not d:
        return None
    hm = parse_hhmm(time_str) or (20, 0)  # hypothese par defaut, signalee en risque
    try:
        local = datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=_LONDON)
        return local.astimezone(timezone.utc)
    except Exception:
        return None


def season_code(d: Optional[date] = None) -> str:
    """Code saison football-data ('2627') pour une date : la saison bascule en juillet.
    Remplace le '2627' code en dur (le bot devenait aveugle aux resultats et a
    l'historique dès le passage à la saison suivante)."""
    d = d or date.today()
    start = d.year if d.month >= 7 else d.year - 1
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


class FdataSource(SourceAdapter):
    name = "fdata"
    priority = 10

    # ---------- lecture CSV ----------
    def _rows(self, text: str) -> List[Dict[str, str]]:
        # NB : les CSV de football-data.co.uk demarrent par un BOM UTF-8 (\ufeff)
        # qui corrompt la premiere cle ('Div' -> '\ufeffDiv') : on normalise.
        rdr = csv.DictReader(io.StringIO((text or "").lstrip("\ufeff")))
        rows = []
        for r in rdr:
            clean = {(k or "").lstrip("\ufeff").strip(): (v or "") for k, v in r.items()}
            if clean.get("Div") and clean.get("HomeTeam") and clean.get("AwayTeam"):
                rows.append(clean)
        return rows

    # ---------- decouverte ----------
    def _divisions(self) -> set:
        """Divisions autorisees par la config (codes fdata : E0, SP1, ...).
        Liste vide = aucune restriction."""
        divs = self.cfg.get("sources.fdata.divisions", ["E0", "SP1"]) or []
        return {str(x).strip().upper() for x in divs if str(x).strip()}

    def fetch_day_matches(self, d: date) -> List[Match]:
        res = self.fetch.get(f"{BASE}/fixtures.csv", kind="fdata_fixtures", respect_robots=False)
        if res is None or res.status != 200:
            self._fail("fixtures.csv indisponible")
            return []
        self._ok()
        allowed = self._divisions()
        out = []
        for row in self._rows(res.text):
            # fixtures.csv contient TOUTES les divisions anglaises/écossaises/grecques...
            # sans ce filtre, la decouverte ramenait des matchs de ligues non
            # configurees (aucun historique -> skipped_no_model, budget gaspille).
            if allowed and (row.get("Div") or "").strip().upper() not in allowed:
                continue
            rdate = parse_fdata_date(row.get("Date", ""))
            if rdate != d:
                continue
            ko = kickoff_utc(row.get("Date", ""), row.get("Time"))
            hn, an = norm_team(row["HomeTeam"]), norm_team(row["AwayTeam"])
            m = Match(
                match_id=f"fd:{row['Div']}#{rdate.isoformat()}#{hn}#{an}",
                source=self.name, kickoff_utc=ko,
                home=row["HomeTeam"].strip(), away=row["AwayTeam"].strip(),
                home_norm=hn, away_norm=an,
                league=row["Div"].strip(),
                referee=(row.get("Referee") or "").strip() or None,
                alt_ids={self.name: f"{row['Div']}#{rdate.isoformat()}#{hn}#{an}"})
            m.raw = {}
            out.append(m)
        return out

    # ---------- cotes ----------
    @staticmethod
    def quotes_from_row(match_id: str, row: Dict[str, str], source: str = "fdata") -> List[Quote]:
        quotes = []
        now = utcnow()
        hdrs = list(row.keys())
        # 1X2 : colonnes finissant par H/D/A avec prefix bookmaker connu
        for h in hdrs:
            if not h:
                continue
            m = None
            for suf in ("H", "D", "A"):
                if h.endswith(suf):
                    m = h[:-len(suf)]
                    break
            if not m:
                continue
            closing = False
            if m.endswith("C") and m[:-1] in _HDA_BOOKS:
                closing, book = True, m[:-1]
            elif m in _HDA_BOOKS:
                book = m
            else:
                continue
            outcome = {"H": "HOME", "D": "DRAW", "A": "AWAY"}[h[-1]]
            odds = _to_float(row.get(h))
            if odds:
                quotes.append(Quote(match_id, "1X2", None, outcome, odds,
                                    f"{book}{'(cloture)' if closing else ''}", source,
                                    fetched_at=now))
        # Over/Under 2.5
        for h in hdrs:
            if h and h.endswith(">2.5"):
                book = h[:-4].removesuffix("C")
                odds = _to_float(row.get(h))
                if odds:
                    quotes.append(Quote(match_id, "TOTAL", 2.5, "OVER", odds,
                                        f"{book}{' (closing)' if h[:-4].endswith('C') else ''}",
                                        source, fetched_at=now))
            if h and h.endswith("<2.5"):
                book = h[:-4].removesuffix("C")
                odds = _to_float(row.get(h))
                if odds:
                    quotes.append(Quote(match_id, "TOTAL", 2.5, "UNDER", odds,
                                        f"{book}{' (closing)' if h[:-4].endswith('C') else ''}",
                                        source, fetched_at=now))
        # Handicap asiatique : ligne AHh (ouverture) et AHCh (cloture), cotes
        # *AHH/*AHA (ouverture) et *CAHH/*CAHA (cloture). Les DEUX passes sont
        # lues : la cloture porte le suffixe (cloture) -> exclue du consensus
        # live (engine.market._is_ignored_book) mais exploitee par le CLV.
        # (L'ancien `break` apres AHh rendait AHCh et les cotes de cloture
        #  inaccessibles, et melangeait cloture et ouverture sous le meme book.)
        for line_col, closing in (("AHh", False), ("AHCh", True)):
            line = _to_ah_line(row.get(line_col, ""))
            if line is None:
                continue
            for h in hdrs:
                if not h or not (h.endswith("AHH") or h.endswith("AHA")):
                    continue
                pre = h[:-3]
                col_closing = pre.endswith("C")
                if col_closing != closing:
                    continue
                book = pre[:-1] if col_closing else pre
                if book not in _HDA_BOOKS:
                    continue
                odds = _to_float(row.get(h))
                if not odds:
                    continue
                label = f"{book}(cloture)" if closing else book
                if h.endswith("AHH"):
                    quotes.append(Quote(match_id, "AH", line, "HOME", odds, label, source,
                                        fetched_at=now))
                else:
                    quotes.append(Quote(match_id, "AH", -line, "AWAY", odds, label, source,
                                        fetched_at=now))
        return quotes

    def fetch_odds(self, match) -> List[Quote]:
        res = self.fetch.get(f"{BASE}/fixtures.csv", kind="fdata_fixtures", respect_robots=False)
        if res is None:
            return []
        hn, an = match.home_norm, match.away_norm
        for row in self._rows(res.text):
            rdate = parse_fdata_date(row.get("Date", ""))
            if not rdate or not match.kickoff_utc:
                continue
            if abs((rdate - match.kickoff_utc.date()).days) > 1:
                continue
            if norm_team(row["HomeTeam"]) == hn and norm_team(row["AwayTeam"]) == an:
                return self.quotes_from_row(match.match_id, row)
        return []

    # ---------- historiques + arbitres ----------
    def ensure_history(self, log_progress: bool = True) -> bool:
        """Telecharge/parse les CSV de saison (cache 24h) et remplit team_stats + referee_stats.
        Retourne True si au moins une division a ete chargee."""
        divisions = sorted(self._divisions()) or ["E0", "SP1"]
        seasons = list(self.cfg.get("sources.fdata.history_seasons", []) or [])
        cur = season_code()
        if cur not in seasons:
            # la saison en cours est TOUJOURS suivie (rollover de saison automatique)
            seasons = [cur] + seasons
        loaded_any = False
        for season in seasons:
            for div in divisions:
                res = self.fetch.get(f"{BASE}/mmz4281/{season}/{div}.csv",
                                     kind="fdata_season", respect_robots=False)
                if res is None or res.status != 200:
                    self._fail(f"{div}/{season}")
                    continue
                self._ok()
                n = self._ingest_season(res.text, div)
                loaded_any = loaded_any or n > 0
                if log_progress and n:
                    self.log.info("fdata: %s %s -> %d matchs ingeres", div, season, n)
        return loaded_any

    def _ingest_season(self, text: str, div: str) -> int:
        rows = self._rows(text)
        by_team: Dict[str, List[MatchStats]] = {}
        refs: Dict[str, List[Tuple[float, float]]] = {}
        for row in rows:
            d = parse_fdata_date(row.get("Date", ""))
            if not d:
                continue
            hg, ag = _to_count(row.get("FTHG")) or 0.0, _to_count(row.get("FTAG")) or 0.0
            hn, an = norm_team(row["HomeTeam"]), norm_team(row["AwayTeam"])
            ref = (row.get("Referee") or "").strip() or None
            hs = MatchStats(
                date=d.isoformat(), league=div, opponent_norm=an, is_home=True,
                goals_for=hg, goals_against=ag,
                xg_for=_to_xg(row.get("HxG")), xg_against=_to_xg(row.get("AxG")),
                shots_for=_to_count(row.get("HS")), shots_against=_to_count(row.get("AS")),
                sot_for=_to_count(row.get("HST")), sot_against=_to_count(row.get("AST")),
                corners_for=_to_count(row.get("HC")), corners_against=_to_count(row.get("AC")),
                yellows=_to_count(row.get("HY")), opp_yellows=_to_count(row.get("AY")),
                reds=_to_count(row.get("HR")), opp_reds=_to_count(row.get("AR")),
                referee=ref)
            as_ = MatchStats(
                date=d.isoformat(), league=div, opponent_norm=hn, is_home=False,
                goals_for=ag, goals_against=hg,
                xg_for=_to_xg(row.get("AxG")), xg_against=_to_xg(row.get("HxG")),
                shots_for=_to_count(row.get("AS")), shots_against=_to_count(row.get("HS")),
                sot_for=_to_count(row.get("AST")), sot_against=_to_count(row.get("HST")),
                corners_for=_to_count(row.get("AC")), corners_against=_to_count(row.get("HC")),
                yellows=_to_count(row.get("AY")), opp_yellows=_to_count(row.get("HY")),
                reds=_to_count(row.get("AR")), opp_reds=_to_count(row.get("HR")),
                referee=ref)
            by_team.setdefault(hn, []).append(hs)
            by_team.setdefault(an, []).append(as_)
            if ref:
                refs.setdefault(ref, []).append(
                    ((hs.yellows or 0) + (as_.yellows or 0),
                     (hs.reds or 0) + (as_.reds or 0)))
        for team, rows_s in by_team.items():
            self.db.save_team_stats(team, rows_s)
        for ref, vals in refs.items():
            n = len(vals)
            ypm = sum(v[0] for v in vals) / n
            rpm = sum(v[1] for v in vals) / n
            self.db.save_referee("fdata", ref, n, ypm, rpm)
        return len(rows)

    def referee_profile(self, referee: str) -> Optional[Dict]:
        return self.db.referee("fdata", referee)

    # ---------- resultats (calibration) ----------
    def _save_closing_quotes(self, match_id: str, row: Dict[str, str]) -> int:
        """Persiste les cotes de CLOTURE du CSV de saison (colonnes *CH, *CAH,
        *C>2.5... absentes de fixtures.csv). Sans elles, le CLV (cote prise vs
        cote de cloture) n'aurait jamais de reference en production.
        Seules les lignes suffixees (cloture)/(closing) sont retenues : les
        colonnes d'ouverture du CSV de saison ne doivent pas ecraser les cotes
        live du meme bookmaker."""
        try:
            qs = [q for q in self.quotes_from_row(match_id, row)
                  if "(cloture)" in (q.bookmaker or "")
                  or "(closing)" in (q.bookmaker or "")]
            if not qs:
                return 0
            return self.db.save_quotes(qs)
        except Exception as e:
            self.log.debug("cotes cloture %s : %r", match_id, e)
            return 0

    def fetch_result(self, match) -> Optional[dict]:
        if not match.kickoff_utc:
            return None
        div = match.league if match.source == "fdata" or match.league in ("E0", "E1", "D1", "I1", "SP1", "F1") else None
        if not div:
            return None
        res = self.fetch.get(
            f"{BASE}/mmz4281/{season_code(match.kickoff_utc.date())}/{div}.csv",
            kind="fdata_season", respect_robots=False)
        if res is None:
            return None
        hn, an = match.home_norm, match.away_norm
        for row in self._rows(res.text):
            rdate = parse_fdata_date(row.get("Date", ""))
            if not rdate or rdate != match.kickoff_utc.date():
                continue
            if norm_team(row["HomeTeam"]) == hn and norm_team(row["AwayTeam"]) == an:
                hg, ag = _to_count(row.get("FTHG")), _to_count(row.get("FTAG"))
                if hg is not None and ag is not None:
                    # cotes de cloture : reference du CLV (avant le calcul,
                    # results_update appelle _record_clv juste apres le resultat)
                    self._save_closing_quotes(match.match_id, row)
                    out = {"home_goals": hg, "away_goals": ag}
                    # compteurs secondaires du CSV : reglent CORNERS / CARDS_Y /
                    # SHOTS / SHOTS_OT ; une colonne absente n'est pas inventee
                    for key, col in (("corners_home", "HC"), ("corners_away", "AC"),
                                     ("yellows_home", "HY"), ("yellows_away", "AY"),
                                     ("shots_home", "HS"), ("shots_away", "AS"),
                                     ("sot_home", "HST"), ("sot_away", "AST")):
                        v = _to_count(row.get(col))
                        if v is not None:
                            out[key] = v
                    return out
        return None
