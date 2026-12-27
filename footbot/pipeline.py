# -*- coding: utf-8 -*-
"""Pipeline applicatif : decouverte -> collecte -> analyse -> resultats.

Principes :
- AUCUNE donnee inventee : si une information manque, elle est declaree manquante
  (completeness) et le match peut finir en NO-BET.
- Fusion dedupliquee des sources sur (date locale, equipes normalisees) avec
  similarite >= 0.72 ; l'horaire exact d'ESPN est prioritaire sur l'horaire fdata.
- Budgets stricts : cap de matchs analyses et de requetes de collecte par cycle.
"""
import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .engine.elo import compute_elos, load_elos, store_elos, supremacy
from .engine.goals import build_score_matrix, market_probs_from_matrix
from .engine.props import PropsModel
from .engine.selector import select_best
from .engine.audit import audit_recommendation
from .engine.sharp import (assess_integrity, integrity_payload,
                           integrity_summary, select_anchor)
from .engine.weather import assess_weather, weather_payload, weather_summary
from .engine.strength import TeamProfile, build_profiles
from .engine.absences import absence_factors, count_absences
from .engine.calibration import Calibrator
from .engine.perf import profit_units
from .crossref import corroboration_bonus
from .evidence import EvidenceStore, completeness_score, now_utc
from .models import Evidence, Match, MatchStats, Quote, utcnow
from .normalize import league_label, norm_team, similar

DEFAULT_LEAGUE_MEANS = {"team": 1.35, "home": 1.50, "away": 1.20}


def match_from_row(row: dict) -> Match:
    """Reconstruit un Match depuis une ligne de la table matches."""
    try:
        ko = datetime.fromisoformat(row["kickoff_utc"]) if row["kickoff_utc"] else None
    except Exception:
        ko = None
    if ko is not None and ko.tzinfo is None:
        ko = ko.replace(tzinfo=timezone.utc)
    try:
        alt = json.loads(row.get("alt_ids") or "{}")
    except Exception:
        alt = {}
    return Match(match_id=row["match_id"], source=row.get("source") or "",
                 kickoff_utc=ko, home=row.get("home") or "", away=row.get("away") or "",
                 home_norm=row.get("home_norm") or "", away_norm=row.get("away_norm") or "",
                 league=row.get("league") or "", league_label=row.get("league_label") or "",
                 referee=row.get("referee"), status=row.get("status") or "scheduled",
                 alt_ids=alt)


def local_date(dt: Optional[datetime], tz: ZoneInfo) -> Optional[date]:
    if dt is None:
        return None
    return dt.astimezone(tz).date()


def _blend_goals(s: MatchStats, xg_weight: float) -> Tuple[float, float]:
    # xG = 0.0 est une mesure valide (None = inconnu) : ne pas l'effacer.
    g = (xg_weight * s.xg_for + (1 - xg_weight) * s.goals_for) \
        if s.xg_for is not None else s.goals_for
    ga = (xg_weight * s.xg_against + (1 - xg_weight) * s.goals_against) \
        if s.xg_against is not None else s.goals_against
    return max(0.0, g), max(0.0, ga)


def _league_of(histories: Dict[str, List[MatchStats]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for team, rows in histories.items():
        counts: Dict[str, int] = {}
        for s in rows:
            counts[s.league] = counts.get(s.league, 0) + 1
        if counts:
            out[team] = max(counts.items(), key=lambda kv: kv[1])[0]
    return out


def league_means(histories: Dict[str, List[MatchStats]], league_of: Dict[str, str],
                 xg_weight: float) -> Dict[str, Dict[str, float]]:
    acc: Dict[str, Dict[str, List[float]]] = {}
    for team, rows in histories.items():
        lg = league_of.get(team, "GEN")
        bucket = acc.setdefault(lg, {"team": [], "home": [], "away": []})
        for s in rows:
            g, ga = _blend_goals(s, xg_weight)
            bucket["team"].extend([g, ga])
            bucket["home" if s.is_home else "away"].append(g)
    out: Dict[str, Dict[str, float]] = {}
    for lg, b in acc.items():
        out[lg] = {
            "team": (sum(b["team"]) / len(b["team"])) if b["team"] else 0.0,
            "home": (sum(b["home"]) / len(b["home"])) if b["home"] else 0.0,
            "away": (sum(b["away"]) / len(b["away"])) if b["away"] else 0.0,
        }
    return out


def _mean_of(vals: List[float], default: float) -> float:
    vals = [v for v in vals if v > 0]
    return (sum(vals) / len(vals)) if vals else default


def _lambdas(hp: TeamProfile, ap: TeamProfile, lg: str, means: Dict[str, Dict[str, float]],
             home_adv_factor: float) -> Tuple[float, float]:
    m = means.get(lg) or {}
    mu_team = _mean_of([m.get("team", 0.0)], DEFAULT_LEAGUE_MEANS["team"]) if m else DEFAULT_LEAGUE_MEANS["team"]
    mu_home = _mean_of([m.get("home", 0.0)], DEFAULT_LEAGUE_MEANS["home"]) if m else DEFAULT_LEAGUE_MEANS["home"]
    mu_away = _mean_of([m.get("away", 0.0)], DEFAULT_LEAGUE_MEANS["away"]) if m else DEFAULT_LEAGUE_MEANS["away"]
    if hp.has_venue_split and ap.has_venue_split:
        lh = mu_home * hp.att_home * ap.def_away
        la = mu_away * ap.att_away * hp.def_home
    else:
        s = math.sqrt(max(0.5, home_adv_factor))
        lh = mu_team * hp.att * ap.dfn * s
        la = mu_team * ap.att * hp.dfn / s
    return max(0.05, lh), max(0.05, la)


def _blend_elo(lh: float, la: float, sup: Optional[float], w: float) -> Tuple[float, float]:
    """Blend profils-ligue / Elo : deplace l'ecart (lh - la) vers la suprematie
    attendue issue de l'Elo (sup = buts dom - buts ext, bornee), en gardant le
    total de buts approximativement constant. sup=None -> aucun changement."""
    if sup is None:
        return lh, la
    cur = lh - la
    target = (1.0 - w) * cur + w * sup
    tot = lh + la
    delta = target - cur
    fh = (lh / tot) if tot > 0 else 0.5
    lh2 = max(0.05, lh + delta * fh)
    la2 = max(0.05, la - delta * (1.0 - fh))
    return lh2, la2


def _external_sup(ext_elos: Dict[str, Dict], home_norm: str, away_norm: str,
                  hfa: float) -> Optional[float]:
    """Suprematie (buts dom - buts ext) issue des ratings Elo EXTERNES (ClubElo)
    si les deux equipes y figurent. None sinon (jamais de donnee inventee)."""
    a, b = ext_elos.get(home_norm), ext_elos.get(away_norm)
    if not a or not b:
        return None
    try:
        eh, ea = float(a.get("elo") or 0), float(b.get("elo") or 0)
        if eh <= 0 or ea <= 0:
            return None
        return supremacy(eh, ea, hfa=hfa)
    except Exception:
        return None


def _hit_of(market_key: str, line, outcome: str, hg: float, ag: float,
            stats: Optional[dict] = None):
    """Resolution d'un pari : 1.0 gagne / 0.5 push / 0.0 perdu.
    Retourne None si le marche n'est pas resolvable avec les donnees disponibles.
    Lignes en quarts (x.25/x.75) : settlement en deux demi-mises
    (ligne-0.25 / ligne+0.25) pour TOTAL, TEAM_TOTAL, AH et marches secondaires.
    AH : la ligne portée par la cote est le handicap de l'équipe pariée
    (convention des sources : fdata AWAY = -AHh, ESPN sign=-1).
    Marches secondaires (CORNERS, CARDS_Y, SHOTS, SHOTS_OT) : resolus seulement
    si `stats` fournit les deux compteurs du marche (ex. corners_home/away) ;
    sans compteurs, retourne None (le marche reste non evalue, jamais invente)."""
    def _quarter(c: float) -> bool:
        return abs(round(c * 4) - c * 4) < 1e-9 and round(c * 4) % 2 == 1

    def _over_hit(value: float, ln: float, over: bool) -> float:
        if abs(value - ln) < 1e-9:
            return 0.5
        won = (value > ln) if over else (value < ln)
        return 1.0 if won else 0.0

    if market_key == "1X2":
        if hg == ag:
            return 1.0 if outcome == "DRAW" else 0.0
        win = "HOME" if hg > ag else "AWAY"
        return 1.0 if outcome == win else 0.0
    if market_key == "BTTS":
        both = hg > 0 and ag > 0
        return 1.0 if (outcome == "YES") == both else 0.0
    if market_key in ("TOTAL", "TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY") and line is not None:
        if market_key == "TOTAL":
            value = hg + ag
        else:
            value = hg if market_key == "TEAM_TOTAL_HOME" else ag
        c = float(line)
        over = outcome == "OVER"
        if _quarter(c):
            # ex. OVER 2.25 avec 2 buts = demi-mise push (2.0) + demi-mise perdue (2.5) = 0.25
            return (_over_hit(value, c - 0.25, over) + _over_hit(value, c + 0.25, over)) / 2.0
        return _over_hit(value, c, over)
    if market_key == "AH" and line is not None:
        def comp(c: float, out: str) -> float:
            # c = handicap de l'equipe pariee (perspective de cette equipe)
            adj = ((hg - ag) + c) if out == "HOME" else ((ag - hg) + c)
            if adj > 0:
                return 1.0
            if adj == 0:
                return 0.5
            return 0.0
        c = float(line)
        if _quarter(c):
            return (comp(c - 0.25, outcome) + comp(c + 0.25, outcome)) / 2.0
        return comp(c, outcome)
    if market_key in ("CORNERS", "CARDS_Y", "SHOTS", "SHOTS_OT") and line is not None:
        if not isinstance(stats, dict):
            return None  # pas de compteurs secondaires : non reglable
        pair = _SECONDARY_STATS[market_key]
        h, a = stats.get(pair[0]), stats.get(pair[1])
        if h is None or a is None or outcome not in ("OVER", "UNDER"):
            return None
        try:
            value = float(h) + float(a)
            c = float(line)
        except (TypeError, ValueError):
            return None
        over = outcome == "OVER"
        if _quarter(c):
            return (_over_hit(value, c - 0.25, over) + _over_hit(value, c + 0.25, over)) / 2.0
        return _over_hit(value, c, over)
    return None  # marche inconnu ou non reglable


# Compteurs secondaires (corners, cartons jaunes, tirs, tirs cadres) que
# certaines sources (football-data) fournissent avec le resultat : ils
# permettent de regler CORNERS / CARDS_Y / SHOTS / SHOTS_OT.
_SECONDARY_STATS = {
    "CORNERS": ("corners_home", "corners_away"),
    "CARDS_Y": ("yellows_home", "yellows_away"),
    "SHOTS": ("shots_home", "shots_away"),
    "SHOTS_OT": ("sot_home", "sot_away"),
}
_STAT_KEYS = ("corners_home", "corners_away", "yellows_home", "yellows_away",
              "shots_home", "shots_away", "sot_home", "sot_away")


def _result_stats(res) -> Optional[dict]:
    """Extrait les compteurs secondaires d'un dict resultat de source.
    Ne recopie que les cles presentes et numeriques ; None si rien d'exploitable."""
    if not isinstance(res, dict):
        return None
    out = {}
    for k in _STAT_KEYS:
        v = res.get(k)
        if v is None:
            continue
        try:
            out[k] = float(v)
        except (TypeError, ValueError):
            continue
    return out or None


class Pipeline:
    def __init__(self, cfg, db, log, router, dry_run: bool = False):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.router = router
        self.dry_run = dry_run
        self.ev_store = EvidenceStore(db)
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
        self._last_discover_date: Optional[date] = None
        self._budget_left = 0
        self._hist_budget = 0
        self._elos: Dict[str, tuple] = {}   # norm -> (elo, n_matchs)
        # --- equipe multi-agents + conscience (import differe : evite cycle) ---
        self.team = None
        self.valuehunt = None
        if bool(cfg.get("agents.enabled", True)):
            try:
                from .agents import build_team
                from .agents.valuehunt import ValueHunt
                self.team = build_team(cfg, db, log, router)
                self.valuehunt = ValueHunt(cfg, db, log)
            except Exception as e:
                log.warning("Agents IA indisponibles : %r", e)

    # ================= decouverte =================
    def discover(self, d: date) -> Dict[str, int]:
        """Matchs du jour : fixtures.csv (fdata) + scoreboards ESPN, fusionnes."""
        matches: List[Match] = []
        n_fdata = n_espn = n_merged = 0

        fdata_ad = next((a for a in self.router.adapters if a.name == "fdata"), None)
        if fdata_ad is not None:
            got = fdata_ad._guard(fdata_ad.fetch_day_matches, d) or []
            n_fdata = len(got)
            matches.extend(got)

        espn_ad = next((a for a in self.router.adapters if a.name == "espn"), None)
        if espn_ad is not None:
            got = espn_ad._guard(espn_ad.fetch_day_matches, d) or []
            n_espn = len(got)
            matches, merged = self._merge(matches, got)
            n_merged = merged

        # --- sources complementaires multi-plateformes (croisement massif) ---
        extra_summary: Dict[str, int] = {}
        for name in ("openligadb", "thesportsdb", "understat"):
            ad = next((a for a in self.router.adapters if a.name == name), None)
            if ad is None:
                continue
            got = ad._guard(ad.fetch_day_matches, d) or []
            matches, merged = self._merge(matches, got)
            n_merged += merged
            extra_summary[name] = len(got)

        seen = set()
        for m in matches:
            if m.match_id in seen:
                continue
            seen.add(m.match_id)
            if not m.league_label:
                m.league_label = league_label(m.league)
            m.status = m.status or "scheduled"
            self.db.upsert_match(m)
        self._last_discover_date = d
        summary = {"fdata": n_fdata, "espn": n_espn, **extra_summary,
                   "merged": n_merged, "total": len(seen)}
        self.log.info("Decouverte %s : %s", d.isoformat(), summary)
        return summary

    def _merge(self, primary: List[Match], extra: List[Match]) -> Tuple[List[Match], int]:
        """Fusionne `extra` dans `primary` sur (date locale, normes) ou similarite."""
        out = list(primary)
        merged = 0
        for m2 in extra:
            d2 = local_date(m2.kickoff_utc, self.tz)
            hit: Optional[Match] = None
            if d2 is not None:
                for m1 in out:
                    d1 = local_date(m1.kickoff_utc, self.tz)
                    if d1 != d2:
                        continue
                    if m1.home_norm == m2.home_norm and m1.away_norm == m2.away_norm:
                        hit = m1
                        break
                    if similar(m1.home_norm, m2.home_norm) >= 0.72 and \
                       similar(m1.away_norm, m2.away_norm) >= 0.72:
                        hit = m1
                        break
            if hit is None:
                out.append(m2)
                continue
            merged += 1
            hit.alt_ids.update(m2.alt_ids)
            if m2.match_id not in hit.merged_from:
                hit.merged_from.append(m2.match_id)
            # horaire exact (espn/openligadb/understat) prioritaire sur le defaut
            # eventuel de fdata (20:00 UK) et sur l'horaire annuaire TheSportsDB
            if m2.source in ("espn", "openligadb", "understat") and m2.kickoff_utc:
                hit.kickoff_utc = m2.kickoff_utc
            if m2.status in ("live", "finished"):
                hit.status = m2.status
            if m2.league_label and not hit.league_label:
                hit.league_label = m2.league_label
        return out, merged

    # ================= collecte =================
    def _window_matches(self, now: datetime, hours: float) -> List[Match]:
        start = (now - timedelta(minutes=15)).isoformat()
        end = (now + timedelta(hours=hours)).isoformat()
        return [match_from_row(r) for r in
                self.db.matches_in_window(start, end)]

    def collect(self, now: datetime) -> Dict[str, int]:
        """Cotes + micro-donnees (absences/compos) pour la fenetre d'analyse."""
        hours = float(self.cfg.get("schedule.analyze_window_hours", 30))
        budget = int(self.cfg.get("analysis.max_collect_requests_per_cycle", 400))
        self._budget_left = budget
        matches = self._window_matches(now, hours)
        matches = matches[:int(self.cfg.get("analysis.max_matches_analyzed_per_cycle", 80))]
        # --- chasse aux values : les matchs porteurs de values confirmees par la
        # conscience sont collectes en PRIORITE (cotes fraiches indispensables) ---
        if self.valuehunt is not None:
            try:
                matches = self.valuehunt.focus_order(matches, now)
            except Exception as e:
                self.log.debug("focus_order : %r", e)
        stats = {"odds_matches": 0, "quotes": 0, "micro": 0, "history_rows": 0,
                 "skipped_budget": 0}
        self._hist_budget = int(self.cfg.get("analysis.max_history_requests_per_cycle", 30))
        espn_ad = next((a for a in self.router.adapters if a.name == "espn"), None)

        # --- ClubElo : mise a jour quotidienne des ratings externes (budget 1) ---
        clubelo_ad = next((a for a in self.router.adapters if a.name == "clubelo"), None)
        if clubelo_ad is not None and self._budget_left > 0:
            marker = f"clubelo:{now.astimezone(self.tz).date().isoformat()}"
            if not self.db.kv_get(marker):
                self._budget_left -= 1
                try:
                    n = clubelo_ad.refresh_ratings() or 0
                except Exception as e:
                    self.log.debug("clubelo refresh : %r", e)
                    n = 0
                self.db.kv_set(marker, now_utc().isoformat())
                if n:
                    stats["clubelo_clubs"] = n

        # --- backfill xG (Understat + FBref) : fusion NON destructive 1 fois/jour ---
        xg_budget = int(self.cfg.get("analysis.max_xg_requests_per_cycle", 12))
        for name in ("understat", "fbref"):
            ad = next((a for a in self.router.adapters if a.name == name), None)
            if ad is None or xg_budget <= 0:
                continue
            marker = f"xgback:{name}:{now.astimezone(self.tz).date().isoformat()}"
            if self.db.kv_get(marker):
                continue
            xg_budget -= 1
            self.db.kv_set(marker, now_utc().isoformat())
            try:
                hist = ad.collect_history(now.astimezone(self.tz).date()) or {}
            except Exception as e:
                self.log.debug("backfill xG %s : %r", name, e)
                hist = {}
            n = 0
            for tnorm, rows in hist.items():
                if rows:
                    n += self.db.merge_team_stats(tnorm, rows)
            if n:
                stats[f"xg_rows_{name}"] = n

        lineups_hours = float(self.cfg.get("schedule.lineups_window_hours", 6))
        news_hours = float(self.cfg.get("schedule.news_window_hours", 48))
        for m in matches:
            if self._budget_left <= 0:
                stats["skipped_budget"] += 1
                continue
            quotes = self.router.odds_all(m)
            if quotes:
                self._budget_left -= 1
                n = self.db.save_quotes(quotes)
                stats["quotes"] += n
                stats["odds_matches"] += 1
                # historique append-only -> mesure du drift du marche
                nh = self.db.append_odds_history(quotes)
                if nh:
                    stats["odds_history"] = stats.get("odds_history", 0) + nh

            ko = m.kickoff_utc
            if ko is None:
                continue
            until_ko = (ko - now).total_seconds() / 3600.0
            if until_ko <= lineups_hours:
                if self._micro_injuries(m):
                    stats["micro"] += 1
                if self._micro(m, "lineups", self.router.lineups):
                    stats["micro"] += 1
            if until_ko <= news_hours and self._micro_news(m):
                stats["micro"] += 1

            # historique ESPN par equipe (buts) -> Elo interne + profils ;
            # 1 seule fois par match (marqueur kv), budget dedie par cycle
            if self._hist_budget > 0 and espn_ad is not None and \
                    (m.alt_ids or {}).get("espn_home_id"):
                self._collect_history(m, espn_ad, stats)
        self.log.info("Collecte : %s", stats)
        return stats

    def _collect_history(self, m: Match, espn_ad, stats: Dict[str, int]) -> None:
        marker = f"hist:{m.match_id}"
        if self.db.kv_get(marker):
            return
        self._hist_budget -= 1
        try:
            got = espn_ad.fetch_team_history(m) or {}
        except Exception as e:  # une source ne casse jamais le pipeline
            self.log.debug("history %s : %r", m.match_id, e)
            got = {}
        # marqueur pose meme si vide : evite de re-consommer le budget en boucle
        self.db.kv_set(marker, now_utc().isoformat())
        n = 0
        for tnorm, rows in got.items():
            if rows:
                self.db.save_team_stats(tnorm, rows)
                n += len(rows)
        if n:
            stats["history_rows"] = stats.get("history_rows", 0) + n
            self.log.info("Historique ESPN %s : %d lignes", m.label(), n)

    def _micro(self, m: Match, kind: str, fn) -> bool:
        """Fetch (avec budget + anti-spam 6h) puis stocke une micro-donnee en preuves."""
        marker = f"micro:{m.match_id}:{kind}"
        last = self.db.kv_get(marker)
        if last:
            try:
                if (now_utc() - datetime.fromisoformat(last)).total_seconds() < 6 * 3600:
                    return False
            except Exception:
                pass
        if self._budget_left <= 0:
            return False
        self._budget_left -= 1
        try:
            out = fn(m)
        except Exception as e:  # une source ne casse jamais le pipeline
            self.log.debug("micro %s %s : %r", kind, m.match_id, e)
            out = None
        # le routeur renvoie (data, source) : on degrade proprement si tuple
        src = "router"
        if isinstance(out, tuple) and len(out) == 2 and not hasattr(out, "get"):
            data, src = out
            data = data if hasattr(data, "get") or isinstance(data, dict) else None
        else:
            data = out if isinstance(out, dict) else None
        self.db.kv_set(marker, now_utc().isoformat())
        if not data:
            return False
        if kind == "injuries":
            total = sum(len(v) for v in data.values())
            label = f"Absences reperees ({total})"
            value = {k: v[:8] for k, v in list(data.items())[:2]}
        else:
            label = "Compositions" + (" (confirmees)" if data.get("confirmed") else " (probables)")
            value = {k: (v[:11] if isinstance(v, list) else v)
                     for k, v in data.items() if k != "confirmed"}
        self.ev_store.add(m.match_id, kind, label, value, src or "router")
        return True

    def _micro_injuries(self, m: Match) -> bool:
        """Absences fusionnees en UNION multi-sources : chaque joueur repere par
        N'IMPORTE QUELLE source saine est retenu ; doublons dedupliques. Le
        nombre de sources concurantes alimente la corroboration (confiance)."""
        marker = f"micro:{m.match_id}:injuries"
        last = self.db.kv_get(marker)
        if last:
            try:
                if (now_utc() - datetime.fromisoformat(last)).total_seconds() < 6 * 3600:
                    return False
            except Exception:
                pass
        if self._budget_left <= 0:
            return False
        self._budget_left -= 1
        data, sources = None, []
        try:
            data, sources = self.router.injuries_all(m)
        except Exception as e:
            self.log.debug("injuries %s : %r", m.match_id, e)
            data, sources = None, []
        self.db.kv_set(marker, now_utc().isoformat())
        if not data:
            return False
        total = sum(len(v) for v in data.values())
        label = f"Absences reperees ({total}) [union de {len(sources)} source(s)]"
        # valeur COMPLETE : sert ensuite au modele d'absences (count_absences)
        value = {k: v[:20] for k, v in data.items()}
        self.ev_store.add(m.match_id, "injuries", label, value,
                          "+".join(sources) or "router")
        return True

    def _micro_news(self, m: Match) -> bool:
        """Revue de presse (flux RSS deja en cache TTL -> pas de budget reseau
        par match) stockee en preuve 'news' pour l'agent Contexte."""
        marker = f"micro:{m.match_id}:news"
        last = self.db.kv_get(marker)
        if last:
            try:
                if (now_utc() - datetime.fromisoformat(last)).total_seconds() < 3 * 3600:
                    return False
            except Exception:
                pass
        data, src = None, None
        try:
            data, src = self.router.news(m)
        except Exception as e:  # une source ne casse jamais le pipeline
            self.log.debug("news %s : %r", m.match_id, e)
            data, src = None, None
        # marqueur pose meme si vide : evite de re-parser les flux en boucle
        self.db.kv_set(marker, now_utc().isoformat())
        if not data:
            return False
        total = sum(len(v) for v in data.values() if isinstance(v, list))
        label = f"Revue de presse ({total} titre(s))"
        self.ev_store.add(m.match_id, "news", label, data, src or "router")
        return True

    # ================= analyse =================
    def analyze(self, now: datetime) -> Dict[str, int]:
        hours = float(self.cfg.get("schedule.analyze_window_hours", 30))
        cap = int(self.cfg.get("analysis.max_matches_analyzed_per_cycle", 80))
        matches = self._window_matches(now, hours)[:cap]
        min_hist = int(self.cfg.get("analysis.min_history_matches", 6))
        xg_weight = float(self.cfg.get("analysis.xg_weight", 0.65))
        half_life = float(self.cfg.get("analysis.form_half_life_days", 0.0))
        hf = float(self.cfg.get("analysis.home_adv_factor", 1.15))
        rho = float(self.cfg.get("analysis.rho_dixon_coles", -0.05))
        ref_weight = float(self.cfg.get("analysis.referee_weight", 0.55))
        ext_elos: Dict[str, Dict] = {}
        try:
            ext_elos = self.db.external_elos("clubelo") or {}
        except Exception:
            ext_elos = {}
        ext_weight = float(self.cfg.get("analysis.external_elo_weight", 0.35))
        calib = Calibrator(self.db,
                           alpha=float(self.cfg.get("calibration.alpha", 12.0)),
                           min_n=int(self.cfg.get("calibration.min_n", 4)))
        # --- meteo : budget de requetes par cycle (1 geocode + 1 prevision) ---
        wx_budget = int(self.cfg.get("analysis.max_weather_requests_per_cycle", 40))
        # la meteo est toujours recuperee/affichee comme information ; le facteur
        # n'est applique aux lambdas que si analysis.weather_adjust (off par defaut,
        # backtest historique non concluant : tools/weather_backtest.py).
        wx_adjust = bool(self.cfg.get("analysis.weather_adjust", False))

        # --- historiques des equipes concernees ---
        team_norms = set()
        for m in matches:
            team_norms.add(m.home_norm)
            team_norms.add(m.away_norm)
        histories: Dict[str, List[MatchStats]] = {}
        for t in team_norms:
            if t:
                histories[t] = self.db.team_history(t, 25)
        league_of = _league_of(histories)
        means = league_means(histories, league_of, xg_weight)
        profiles = build_profiles(histories, league_of, xg_weight=xg_weight,
                                  half_life_days=half_life)

        # --- Elo interne : entraine sur TOUTE la base (toutes ligues + resultats
        # UEFA ESPN qui les relient), stocke en kv, blendé dans les lambdas ---
        elo_weight = float(self.cfg.get("analysis.elo_weight", 0.40))
        elo_hfa = float(self.cfg.get("analysis.elo_hfa", 65.0))
        elo_min_games = int(self.cfg.get("analysis.elo_min_games", 3))
        try:
            raw = compute_elos(self.db, k=float(self.cfg.get("analysis.elo_k", 24.0)))
            store_elos(self.db, raw)
            self._elos = {t: (v, n) for t, (v, n) in raw.items()}
        except Exception as e:
            self.log.warning("Elo interne : %r", e)
            self._elos = {t: (v, 0) for t, v in (load_elos(self.db) or {}).items()}

        stats = {"analyzed": 0, "recs": 0, "no_bet": 0, "skipped_no_model": 0}
        for m in matches:
            hp, ap = histories.get(m.home_norm), histories.get(m.away_norm)
            hp = hp or []
            ap = ap or []
            if not hp and not ap:
                stats["skipped_no_model"] += 1
                continue
            home_p = profiles.get(m.home_norm) or TeamProfile(name=m.home_norm)
            away_p = profiles.get(m.away_norm) or TeamProfile(name=m.away_norm)
            lg = league_of.get(m.home_norm, m.league)
            lh, la = _lambdas(home_p, away_p, lg, means, hf)
            eh, ea = self._elos.get(m.home_norm), self._elos.get(m.away_norm)
            sup = None
            if eh and ea and eh[1] >= elo_min_games and ea[1] >= elo_min_games:
                sup = supremacy(eh[0], ea[0], hfa=elo_hfa)
                # croisement avec l'Elo EXTERNE : deux lectures independantes de
                # la force des equipes -> suprematie blendee, jamais aveugle
                sup_ext = _external_sup(ext_elos, m.home_norm, m.away_norm, elo_hfa)
                if sup_ext is not None and ext_weight > 0:
                    sup = (1.0 - ext_weight) * sup + ext_weight * sup_ext
                elif sup_ext is not None:
                    sup = sup_ext
            lh, la = _blend_elo(lh, la, sup, elo_weight)
            # --- absences multi-sources : ajustement borne des attentes de buts ---
            injuries = self._latest_injuries(m.match_id)
            if injuries:
                mh = count_absences(injuries, m.home_norm)
                ma = count_absences(injuries, m.away_norm)
                if mh or ma:
                    fh, fa = absence_factors(
                        mh, ma,
                        w_missing=float(self.cfg.get("absences.w_missing", 0.030)),
                        w_relief=float(self.cfg.get("absences.w_relief", 0.015)))
                    if fh != 1.0:
                        lh = max(0.05, lh * fh)
                    if fa != 1.0:
                        la = max(0.05, la * fa)
            # --- meteo au stade (Open-Meteo) : facteur BORNE (<= 1.0), applique aux
            # DEUX lambdas seulement si wx_adjust ; sinon simple info (preuve/risque).
            # Sans ville du stade (ESPN), sans prevision a l'heure exacte du KO ou
            # budget epuise -> facteur neutre 1.0.
            wx = None
            if wx_budget > 0 and (m.alt_ids or {}).get("espn_venue_city"):
                wx_budget -= 1
                fn_wx = getattr(self.router, "weather", None)
                raw_wx = None
                if callable(fn_wx):
                    try:
                        raw_wx, _wsrc = fn_wx(m)
                    except Exception as e:
                        self.log.debug("meteo %s : %r", m.match_id, e)
                        raw_wx = None
                if raw_wx:
                    wx = assess_weather(raw_wx, self.cfg)
                    if wx.get("available"):
                        stats["weather_ok"] = stats.get("weather_ok", 0) + 1
                        f_wx = float(wx.get("factor") or 1.0)
                        if wx_adjust and f_wx < 1.0:
                            lh = max(0.05, lh * f_wx)
                            la = max(0.05, la * f_wx)
                            stats["weather_adj"] = stats.get("weather_adj", 0) + 1
            try:
                matrix = build_score_matrix(lh, la, rho=rho)
            except Exception as e:
                self.log.warning("Matrice impossible %s : %r", m.match_id, e)
                continue
            best_quotes = self.db.best_quotes(m.match_id)
            quoted_totals = sorted({round(l, 2) for (k, l, o) in best_quotes if k == "TOTAL" and l is not None})
            quoted_ah = sorted({round(l, 2) for (k, l, o) in best_quotes if k == "AH" and l is not None})
            total_lines = sorted(set(quoted_totals) | {1.5, 2.5, 3.5})
            # miroir des lignes AH : les cotes sont stockees par equipe (AWAY = -home)
            # et la matrice est indexee par le handicap DOMICILE.
            ah_lines = sorted(set(quoted_ah) | {-l for l in quoted_ah}
                              | {-1.0, -0.5, -0.25, 0.0, 0.25, 0.5, 1.0})
            # --- ancrage du modele : prix "sharp" Pinnacle no-vig en priorite
            # (poids 0.35), repli consensus multi-books (0.25) sans Pinnacle.
            # Le modele ne peut plus s'ecarter du prix sharp que d'une fraction
            # bornee -> moins d'EV fantomes.
            all_q = self.db.all_quotes(m.match_id)
            try:
                anch = select_anchor(all_q, self.cfg)
            except Exception as e:
                self.log.debug("select_anchor %s : %r", m.match_id, e)
                anch = {"anchor": None, "weight": 0.0, "source": None,
                        "sharp_book": None}
            market_anchor = anch.get("anchor")
            anchor_weight = float(anch.get("weight") or 0.0)
            probs = market_probs_from_matrix(matrix, total_lines=total_lines, ah_lines=ah_lines)
            props = PropsModel(home_p, away_p,
                               referee=self.db.referee("fdata", m.referee or ""),
                               referee_weight=ref_weight)

            n_h, n_a = home_p.n, away_p.n
            kinds, missing, risks = self._completeness_inputs(
                m, best_quotes, home_p, away_p, hp, ap)
            # Elo externe present des deux cotes -> composante de completude en plus
            if ext_elos.get(m.home_norm) and ext_elos.get(m.away_norm):
                kinds.append("external_elo")
            completeness = completeness_score(kinds)
            evidence = self._evidence_bundle(m, home_p, away_p, best_quotes, now)
            if wx and wx.get("available"):
                if float(wx.get("factor") or 1.0) < 1.0:
                    risks = list(risks) + ["Meteo : " + weather_summary(wx)]
                evidence = list(evidence) + [Evidence(
                    kind="weather", label="Meteo au stade (KO)",
                    value=weather_payload(wx), source="open-meteo",
                    match_id=m.match_id)]
            ea1, ea2 = ext_elos.get(m.home_norm), ext_elos.get(m.away_norm)
            if ea1 and ea2:
                evidence.append(Evidence(
                    kind="external_elo", label="Elo externe (ClubElo)",
                    value={"home": {"club": ea1.get("club"), "elo": ea1.get("elo")},
                           "away": {"club": ea2.get("club"), "elo": ea2.get("elo")}},
                    source="clubelo", match_id=m.match_id))

            odds_hist = self.db.odds_history_for(m.match_id)
            # --- integrite : lecture "entre les cotes" (score 0..100).
            # >= block_score : match ecarte (aucune reco, aucun combine).
            # >= warn_score  : signalement dans les risques de la reco.
            try:
                integ = assess_integrity(all_q, odds_hist, league=m.league,
                                         league_label=m.league_label,
                                         cfg=self.cfg)
            except Exception as e:
                self.log.debug("integrite %s : %r", m.match_id, e)
                integ = {"score": 0.0, "level": "faible", "blocked": False,
                        "warn": False, "signals": []}
            if integ.get("blocked"):
                stats["blocked_integrity"] = stats.get("blocked_integrity", 0) + 1
                self.log.warning("INTEGRITE %s bloque (score %.0f) : %s",
                                 m.match_id, integ.get("score") or 0.0,
                                 integrity_summary(integ))
                risks = list(risks) + [
                    "INTEGRITE %.0f/100 : %s" % (integ.get("score") or 0.0,
                                                  integrity_summary(integ))]
            elif integ.get("warn"):
                risks = list(risks) + [
                    "Integrite a verifier (%.0f/100) : %s"
                    % (integ.get("score") or 0.0, integrity_summary(integ))]
            if integ.get("signals"):
                evidence = list(evidence) + [Evidence(
                    kind="integrity",
                    label="Integrite des cotes (score %.0f/100)"
                          % (integ.get("score") or 0.0),
                    value=integrity_payload(integ), source="sharp",
                    match_id=m.match_id)]
            extra_conf = corroboration_bonus(self._injuries_source_count(m.match_id))
            analysis, rec = select_best(
                m, matrix, probs, props, best_quotes, self.cfg, completeness,
                risks=risks, missing=missing, evidence=evidence,
                n_history_home=n_h, n_history_away=n_a,
                calibrator=calib, odds_hist=odds_hist, extra_conf=extra_conf,
                market_anchor=market_anchor, anchor_weight=anchor_weight)
            stats["analyzed"] += 1
            if rec is not None and integ.get("blocked"):
                analysis.no_bet_reason = "integrite: " + integrity_summary(integ)
                rec = None
            consc_info = None
            if rec is not None and self.team is not None:
                # --- conscience : examen multi-agents AVANT toute publication ---
                ctx = {"match": m, "rec": rec, "best_quotes": best_quotes,
                       "odds_hist": odds_hist, "completeness": completeness,
                       "risks": risks, "missing": missing,
                       "n_hist_home": n_h, "n_hist_away": n_a,
                       "injuries": injuries, "news": self._latest_news(m.match_id),
                       "now": now,
                       "quotes_fetched_at": self.db.quotes_fetched_at(m.match_id)}
                try:
                    rec, consc_info = self.team.review(m, rec, ctx)
                except Exception as e:
                    self.log.warning("Conscience %s : %r", m.match_id, e)
                    consc_info = None
                if consc_info:
                    if consc_info.get("strong"):
                        stats["value_forte"] = stats.get("value_forte", 0) + 1
                    if consc_info.get("verdict") == "REJECT":
                        stats["rejected_conscience"] = \
                            stats.get("rejected_conscience", 0) + 1
            if rec is not None:
                # --- audit anti-hallucination : recalcul independant avant
                # enregistrement/envoi ; toute incoherence bloque la reco ---
                issues = audit_recommendation(rec, self.cfg)
                if issues:
                    stats["rejected_audit"] = stats.get("rejected_audit", 0) + 1
                    self.log.warning(
                        "AUDIT rejette %s [%s] : %s", m.match_id,
                        rec.market_key, "; ".join(issues[:3]))
                    analysis.no_bet_reason = ("audit: " + "; ".join(issues[:2]))
                    rec = None
            if rec is not None:
                self.db.save_recommendation(rec)
                stats["recs"] += 1
            else:
                stats["no_bet"] += 1
            self.db.kv_set(f"analysis:{m.match_id}", {
                "lambda_home": round(lh, 3), "lambda_away": round(la, 3),
                "elo_sup": (round(sup, 3) if sup is not None else None),
                "external_elo": bool(ext_elos.get(m.home_norm) and ext_elos.get(m.away_norm)),
                "corners_mean": round(props.corners_mean(), 2),
                "cards_mean": round(props.cards_mean(), 2),
                "completeness": completeness, "missing": missing,
                "no_bet_reason": analysis.no_bet_reason,
                "conscience": consc_info,
                "integrity": integrity_payload(integ),
                "anchor": {"source": anch.get("source"),
                           "weight": anchor_weight},
                "weather": weather_payload(wx),
                "markets": [{"market": e.market_key, "line": e.line,
                             "selection": e.selection, "prob": round(e.model_prob, 4),
                             "ev": (round(e.ev, 4) if e.ev is not None else None),
                             "playable": e.playable}
                            for e in analysis.markets[:8]],
                "computed_at": now_utc().isoformat()})
        self.log.info("Analyse : %s", stats)
        return stats

    def _completeness_inputs(self, m: Match, best_quotes, home_p: TeamProfile,
                             away_p: TeamProfile,
                             hist_home: List[MatchStats],
                             hist_away: List[MatchStats]) -> Tuple[List[str], List[str], List[str]]:
        kinds: List[str] = []
        missing: List[str] = []
        risks: List[str] = []
        min_hist = int(self.cfg.get("analysis.min_history_matches", 6))

        if home_p.n >= min_hist and away_p.n >= min_hist:
            kinds.append("history")
        else:
            missing.append(f"historique ({home_p.n}/{away_p.n} matchs)")
        if best_quotes:
            kinds.append("odds")
        else:
            missing.append("cotes")
        eh, ea = self._elos.get(m.home_norm), self._elos.get(m.away_norm)
        min_elo_games = int(self.cfg.get("analysis.elo_min_games", 3))
        if eh and ea and eh[1] >= min_elo_games and ea[1] >= min_elo_games:
            kinds.append("elo")
        else:
            missing.append("elo")
        both_xg = all(any(s.xg_for is not None for s in h)
                      for h in (hist_home, hist_away)) if hist_home and hist_away else False
        if both_xg:
            kinds.append("xg")
        else:
            missing.append("xG")

        def stat_ok(getter):
            return all(any(getter(s) is not None for s in h)
                       for h in (hist_home, hist_away))

        for key, getter in (("corners", lambda s: s.corners_for),
                            ("cards", lambda s: s.yellows),
                            ("shots", lambda s: s.shots_for)):
            if stat_ok(getter):
                kinds.append(key)
            else:
                missing.append(key)
        if m.referee and self.db.referee("fdata", m.referee):
            kinds.append("referee")
        else:
            missing.append("arbitre")
            if m.referee:
                risks.append(f"Arbitre {m.referee} sans historique cartons disponible")
        ev_kinds = {e["kind"] for e in self.db.evidence_for(m.match_id)}
        if "injuries" in ev_kinds:
            kinds.append("injuries")
        else:
            missing.append("absences")
            risks.append("Absences non verifiables (endpoint injuries vide ou source inactive)")
        if "lineups" in ev_kinds:
            kinds.append("lineups")
        else:
            missing.append("compositions")

        ko = m.kickoff_utc
        rests = []
        for p in (home_p, away_p):
            if p.last_match_date and ko:
                rests.append((ko.date() - p.last_match_date).days)
        if rests and all(2 <= r <= 10 for r in rests):
            kinds.append("rest")
        elif rests:
            risks.append("Delai de recuperation atypique (< 3j) : rotation probable")
        if len({q.get("bookmaker") for q in best_quotes.values()}) < 2:
            risks.append("Cotes limitees a peu de bookmakers (risque de ligne deviee)")
        if hist_home and hist_away and hist_home[0].league != hist_away[0].league:
            risks.append(
                f"Historiques issus de championnats differents "
                f"({hist_home[0].league} vs {hist_away[0].league}) : "
                "calibration inter-ligues approximative, edge a prendre avec prudence")
        if not any(k == "BTTS" for (k, l, o) in best_quotes):
            risks.append("BTTS non cote par les sources gratuites (modele seul, sans EV verifiable)")
        return kinds, missing, risks

    def _evidence_bundle(self, m: Match, home_p: TeamProfile, away_p: TeamProfile,
                         best_quotes, now: datetime) -> List[Evidence]:
        out: List[Evidence] = []
        if home_p.recent_form or away_p.recent_form:
            out.append(Evidence(
                kind="form", label="Forme recente (6 derniers)",
                value={"home": {"name": m.home, "form": "".join(home_p.recent_form) or "n/d",
                                "n": home_p.n},
                       "away": {"name": m.away, "form": "".join(away_p.recent_form) or "n/d",
                                "n": away_p.n}},
                source="fdata", match_id=m.match_id))
        xg_h = [s.xg_for for s in self.db.team_history(m.home_norm, 25) if s.xg_for is not None]
        xg_a = [s.xg_for for s in self.db.team_history(m.away_norm, 25) if s.xg_for is not None]
        if xg_h and xg_a:
            out.append(Evidence(
                kind="xg", label="xG moyens (saison)",
                value={"home": round(sum(xg_h) / len(xg_h), 2),
                       "away": round(sum(xg_a) / len(xg_a), 2)},
                source="fdata", match_id=m.match_id))
        eh, ea = self._elos.get(m.home_norm), self._elos.get(m.away_norm)
        if eh and ea:
            sup = supremacy(eh[0], ea[0], hfa=float(self.cfg.get("analysis.elo_hfa", 65.0)))
            out.append(Evidence(
                kind="elo", label="Elo interne",
                value={"home": {"elo": eh[0], "n": eh[1]},
                       "away": {"elo": ea[0], "n": ea[1]},
                       "suprematie_attendue": round(sup, 2)},
                source="internal", match_id=m.match_id))
        ref = self.db.referee("fdata", m.referee or "")
        if ref:
            out.append(Evidence(
                kind="referee", label=f"Arbitre {m.referee}",
                value={"jaunes/match": round(ref["yellows_per_match"], 2),
                       "rouges/match": round(ref["reds_per_match"], 2),
                       "n_matchs": ref["n_matches"]},
                source="fdata", match_id=m.match_id))
        for e in self.db.evidence_for(m.match_id):
            if e["kind"] in ("injuries", "lineups"):
                out.append(Evidence(kind=e["kind"], label=e["label"], value=e["value"],
                                    source=e["source"], match_id=m.match_id))
        books = sorted({q.get("bookmaker") for q in best_quotes.values()})
        if books:
            out.append(Evidence(kind="odds", label="Marches cotes",
                                value={"bookmakers": books[:6],
                                       "n_lignes": len(best_quotes)},
                                source="quotes", match_id=m.match_id))
        return out

    def _latest_injuries(self, match_id: str) -> Optional[dict]:
        """Derniere preuve 'injuries' du match (evidence_for : plus recent d'abord)."""
        for e in self.db.evidence_for(match_id):
            if e.get("kind") == "injuries" and isinstance(e.get("value"), dict):
                return e["value"]
        return None

    def _latest_news(self, match_id: str) -> Optional[dict]:
        """Derniere preuve 'news' du match (titres + alertes presse)."""
        for e in self.db.evidence_for(match_id):
            if e.get("kind") == "news" and isinstance(e.get("value"), dict):
                return e["value"]
        return None

    def _injuries_source_count(self, match_id: str) -> int:
        """Nombre de sources distinctes ayant rapporte des absences (corroboration)."""
        names = set()
        for e in self.db.evidence_for(match_id):
            if e.get("kind") != "injuries":
                continue
            for part in str(e.get("source") or "").split("+"):
                if part:
                    names.add(part)
        return len(names)

    # ================= resultats =================
    def _settle_recos(self, match_id: str, hg: float, ag: float,
                      stats: Optional[Dict] = None) -> int:
        """Regle les recos du match : hit (1 gagne, 0.5 push, 0 perdu,
        quart = moyenne des sous-lignes) et profit en unites.
        Idempotent : recalcule a chaque passage (suit une correction de score).
        Retourne le nombre de recos reglees."""
        rows = self.db.query(
            "SELECT market_key, line, odds, payload FROM recommendations "
            "WHERE match_id=?", (match_id,))
        n = 0
        for r in rows:
            try:
                payload = json.loads(r["payload"] or "{}")
            except Exception:
                payload = {}
            outcome = payload.get("outcome")
            if not outcome:
                continue
            odds = float(r["odds"] or 0.0)
            if odds <= 1.0:
                continue
            hit = _hit_of(r["market_key"], r["line"], outcome, hg, ag, stats=stats)
            if hit is None:
                continue
            self.db.settle_recommendation(
                match_id, r["market_key"], float(hit),
                profit_units(float(hit), odds))
            n += 1
        return n

    def results_update(self, now: datetime) -> Dict[str, int]:
        """Resultats des matchs termines (fenetre 36h passes), CROISES entre
        sources (desaccord journalise, jamais invente) ; chaque recommandation
        resolue alimente la calibration Beta-Binomial."""
        before = (now - timedelta(hours=2)).isoformat()
        rows = self.db.pending_outcomes(before)[:80]
        stats = {"checked": 0, "recorded": 0, "conflicts": 0, "calibrated": 0,
                 "settled": 0}
        for row in rows:
            m = match_from_row(row)
            stats["checked"] += 1
            # --- correction manuelle (bouton Telegram / /corriger) : fait foi ---
            ov = None
            if hasattr(self.db, "get_result_override"):
                try:
                    ov = self.db.get_result_override(m.match_id)
                except Exception:
                    ov = None
            if ov:
                try:
                    hg, ag = float(ov["home_goals"]), float(ov["away_goals"])
                except Exception:
                    ov = None
                else:
                    # une correction manuelle fixe le score mais ne doit pas
                    # effacer des compteurs secondaires deja enregistres
                    st_ov = None
                    if hasattr(self.db, "outcome_stats"):
                        try:
                            st_ov = self.db.outcome_stats(m.match_id)
                        except Exception:
                            st_ov = None
                    self.db.save_outcome(m.match_id, hg, ag, stats=st_ov)
                    self.db.exec("UPDATE matches SET status='finished' WHERE match_id=?",
                                 (m.match_id,))
                    stats["recorded"] += 1
                    self.log.info("Resultat %s : %g-%g (corrigé manuellement)",
                                  m.label(), hg, ag)
                    try:
                        stats["calibrated"] += self._record_calibration(
                            m.match_id, hg, ag, stats=st_ov)
                    except Exception as e:
                        self.log.debug("calibration %s : %r", m.match_id, e)
                    try:
                        stats["clv"] = (stats.get("clv", 0) or 0) + self._record_clv(m.match_id)
                    except Exception as e:
                        self.log.debug("clv %s : %r", m.match_id, e)
                    try:
                        stats["settled"] += self._settle_recos(m.match_id, hg, ag, stats=st_ov)
                    except Exception as e:
                        self.log.debug("settle %s : %r", m.match_id, e)
                    if self.team is not None:
                        try:
                            stats["learned"] = (stats.get("learned", 0) or 0) + \
                                self.team.learn_from_result(m.match_id, hg, ag, stats=st_ov)
                        except Exception as e:
                            self.log.debug("learn %s : %r", m.match_id, e)
                    continue
            # --- avis multi-sources : le 1er fait foi, les suivants contre-verifient ---
            checks = []
            if hasattr(self.router, "result_all"):
                try:
                    checks = [c for c in self.router.result_all(m)
                              if c[1] and "home_goals" in c[1] and "away_goals" in c[1]]
                except Exception as e:
                    self.log.debug("result_all %s : %r", m.match_id, e)
            primary = None
            primary_stats = None
            for src, res in checks:
                try:
                    hg, ag = float(res["home_goals"]), float(res["away_goals"])
                except Exception:
                    continue
                if primary is None:
                    primary = (src, hg, ag)
                    primary_stats = _result_stats(res)
                    continue
                if primary[1] != hg or primary[2] != ag:
                    stats["conflicts"] += 1
                    self.ev_store.add(
                        m.match_id, "result_conflict",
                        f"Desaccord resultats ({src} vs {primary[0]})",
                        {"primary": {"src": primary[0], "hg": primary[1], "ag": primary[2]},
                         "check": {"src": src, "hg": hg, "ag": ag}}, src)
                    self.log.warning("Desaccord resultats %s : %s %g-%g vs %s %g-%g",
                                     m.label(), primary[0], primary[1], primary[2],
                                     src, hg, ag)
                    continue
                if primary_stats is None:
                    # 2e avis concordant : ses compteurs secondaires font foi
                    primary_stats = _result_stats(res)
            if primary is None:
                res, src = self.router.result(m)
                if res and "home_goals" in res and "away_goals" in res:
                    try:
                        primary = (src, float(res["home_goals"]), float(res["away_goals"]))
                        primary_stats = _result_stats(res)
                    except Exception:
                        primary = None
                        primary_stats = None
            if primary is None:
                continue
            src, hg, ag = primary
            self.db.save_outcome(m.match_id, hg, ag, stats=primary_stats)
            self.db.exec("UPDATE matches SET status='finished' WHERE match_id=?", (m.match_id,))
            stats["recorded"] += 1
            self.log.info("Resultat %s : %g-%g (%s)", m.label(), hg, ag, src)
            # --- calibration : chaque reco resolue rejoint son bucket ---
            try:
                stats["calibrated"] += self._record_calibration(
                    m.match_id, hg, ag, stats=primary_stats)
            except Exception as e:
                self.log.debug("calibration %s : %r", m.match_id, e)
            # --- CLV : cote prise vs cote de cloture (qualite de la prise) ---
            try:
                stats["clv"] = (stats.get("clv", 0) or 0) + self._record_clv(m.match_id)
            except Exception as e:
                self.log.debug("clv %s : %r", m.match_id, e)
            try:
                stats["settled"] += self._settle_recos(m.match_id, hg, ag, stats=primary_stats)
            except Exception as e:
                self.log.debug("settle %s : %r", m.match_id, e)
            if self.team is not None:
                try:
                    stats["learned"] = (stats.get("learned", 0) or 0) + \
                        self.team.learn_from_result(m.match_id, hg, ag, stats=primary_stats)
                except Exception as e:
                    self.log.debug("learn %s : %r", m.match_id, e)
        # --- maintenance quotidienne de la conscience (purge anti-crevasse) ---
        day_key = f"agents_maint:{now.astimezone(self.tz).date().isoformat()}"
        if self.team is not None and not self.db.kv_get(day_key):
            self.db.kv_set(day_key, now_utc().isoformat())
            try:
                n = self.team.maintenance()
                if n:
                    self.log.info("Maintenance agents : %d findings purges", n)
            except Exception as e:
                self.log.debug("maintenance agents : %r", e)
        if stats["checked"]:
            self.log.info("Resultats : %s", stats)
        return stats

    def _record_calibration(self, match_id: str, hg: float, ag: float,
                            stats: Optional[dict] = None) -> int:
        """Alimente les buckets de calibration avec chaque recommandation resolue."""
        rows = self.db.query(
            "SELECT market_key, line, model_prob, payload FROM recommendations "
            "WHERE match_id=?", (match_id,))
        calib = Calibrator(self.db,
                           alpha=float(self.cfg.get("calibration.alpha", 12.0)),
                           min_n=int(self.cfg.get("calibration.min_n", 4)))
        n = 0
        for r in rows:
            try:
                p = float(r["model_prob"])
                outcome = ""
                try:
                    outcome = str((json.loads(r["payload"] or "{}")).get("outcome") or "")
                except Exception:
                    outcome = ""
                if not p or not outcome:
                    continue
                hit = _hit_of(r["market_key"], r["line"], outcome, hg, ag, stats=stats)
                if hit is None:
                    continue
                calib.record(p, hit, r["market_key"])
                n += 1
            except Exception:
                continue
        return n

    def _record_clv(self, match_id: str) -> int:
        """CLV (Closing Line Value) : cote prise vs cote de cloture.

        Les cotes de cloture football-data sont stockees avec un bookmaker
        suffixe '(cloture)' / '(closing)'. On retient la meilleure cote de
        cloture disponible pour la meme selection (mesure conservatrice) ;
        CLV = cote_prise / cloture - 1 (> 0 : on a battu le marche final).
        """
        recs = self.db.query(
            "SELECT market_key, line, odds, payload FROM recommendations "
            "WHERE match_id=?", (match_id,))
        n = 0
        for r in recs:
            try:
                outcome = ""
                try:
                    outcome = str((json.loads(r["payload"] or "{}")).get("outcome") or "")
                except Exception:
                    outcome = ""
                if not outcome:
                    continue
                taken = float(r["odds"] or 0)
                if taken <= 1.001:
                    continue
                closing = self.db.query(
                    "SELECT line, decimal_odds FROM quotes WHERE match_id=? "
                    "AND market_key=? AND outcome=? "
                    "AND (lower(bookmaker) LIKE '%cloture%' "
                    "     OR lower(bookmaker) LIKE '%closing%')",
                    (match_id, r["market_key"], outcome))
                best_close = None
                for c in closing:
                    try:
                        if r["line"] is None:
                            if c["line"] is not None:
                                continue
                        else:
                            if c["line"] is None or \
                                    abs(float(c["line"]) - float(r["line"])) > 1e-6:
                                continue
                        o = float(c["decimal_odds"] or 0)
                    except Exception:
                        continue
                    if o > 1.001 and (best_close is None or o > best_close):
                        best_close = o
                if best_close is None:
                    continue
                self.db.set_clv(match_id, r["market_key"], best_close,
                                taken / best_close - 1.0)
                n += 1
            except Exception:
                continue
        return n

    # ================= orchestration =================
    def history_ready(self) -> bool:
        return bool(self.db.query("SELECT 1 FROM team_stats LIMIT 1"))

    def run_cycle(self, now: Optional[datetime] = None) -> Dict[str, object]:
        now = now or utcnow()
        today = now.astimezone(self.tz).date()
        summary: Dict[str, object] = {"cycle_at": now.isoformat(), "dry_run": self.dry_run}
        if self._last_discover_date != today or not self.history_ready():
            summary["discover"] = self.discover(today)
            fdata_ad = next((a for a in self.router.adapters if a.name == "fdata"), None)
            summary["history"] = bool(fdata_ad and fdata_ad.ensure_history())
        summary["collect"] = self.collect(now)
        summary["analyze"] = self.analyze(now)
        if self.valuehunt is not None:
            try:
                top = self.valuehunt.rank_now(3)
                summary["value_top"] = [
                    {"label": "%s - %s" % (r.get("home") or "?", r.get("away") or "?"),
                     "score": round(float(r.get("value_score") or 0), 1),
                     "verdict": r.get("verdict")}
                    for r in top]
            except Exception as e:
                self.log.debug("value_top : %r", e)
        return summary
