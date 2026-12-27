# -*- coding: utf-8 -*-
"""Source ESPN (site.api.espn.com, API publique sans cle).

- Scoreboard par ligue et par date -> decouverte large (coupes, ligues hors football-data).
- Cotes (DraftKings) : 1X2 + Over/Under (ligne libre) + pointSpread (= handicap buts)
  en cotes americaines converties en decimales. Structures verifiees live le 2026-11-26.
- Injuries par ligue (endpoint existant, donnees parfois vides -> degradation gracieuse).
- Schedules par equipe : historique recent (buts uniquement) alimentant team_stats
  -> Elo interne + profils de buts. Ids equipes + slug persistes dans alt_ids a la
  decouverte pour rester utilisables apres fusion avec un match fdata.
"""
import json
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from ..models import Match, MatchStats, Quote, utcnow
from ..normalize import league_label, norm_team
from .base import SourceAdapter

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"


def american_to_decimal(v) -> Optional[float]:
    """'+150'/'-400'/235 -> cote decimale."""
    try:
        n = int(str(v).replace("+", "").strip())
    except Exception:
        return None
    if n == 0:
        return None
    return (1 + n / 100.0) if n > 0 else (1 + 100.0 / abs(n))


def _line_of(s: str) -> Optional[float]:
    s = (s or "").strip().lstrip("ou").replace("+", "")
    try:
        return float(s)
    except Exception:
        return None


def _pick(node, prefer_close: bool = True):
    """Extrait ('line', 'odds') de {open:{line,odds}, close:{line,odds}} ou {moneyLine:int}."""
    if not isinstance(node, dict):
        return None, None
    if "moneyLine" in node:
        return None, american_to_decimal(node["moneyLine"])
    src = node.get("close") if prefer_close else node.get("open")
    src = src or node.get("open") or node.get("close")
    if not isinstance(src, dict):
        return None, None
    line = _line_of(src.get("line") or "")
    odds = american_to_decimal(src.get("odds"))
    return line, odds


class EspnSource(SourceAdapter):
    name = "espn"
    priority = 15

    def scoreboard(self, slug: str, d: date):
        url = f"{BASE}/{slug}/scoreboard?dates={d.strftime('%Y%m%d')}"
        res = self.fetch.get(url, kind="espn_scoreboard", respect_robots=False)
        if res is None:
            self._fail(f"scoreboard {slug}")
            return None
        self._ok()
        try:
            return res.json()
        except Exception as e:
            self._fail(repr(e))
            return None

    def fetch_day_matches(self, d: date) -> List[Match]:
        slugs = self.cfg.get("sources.espn.slugs", ["eng.1"])
        out = []
        for slug in slugs:
            data = self.scoreboard(slug, d)
            if not data:
                continue
            for ev in data.get("events", []):
                try:
                    comp = (ev.get("competitions") or [{}])[0]
                    comps = comp.get("competitors") or []
                    home = next((c for c in comps if c.get("homeAway") == "home"), None)
                    away = next((c for c in comps if c.get("homeAway") == "away"), None)
                    if not home or not away:
                        continue
                    hname = ((home.get("team") or {}).get("displayName") or "").strip()
                    aname = ((away.get("team") or {}).get("displayName") or "").strip()
                    if not hname or not aname:
                        continue
                    ko = None
                    raw_date = ev.get("date")
                    if raw_date:
                        try:
                            ko = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                        except Exception:
                            ko = None
                    status = ((ev.get("status") or {}).get("type") or {}).get("state") or "pre"
                    st = {"pre": "scheduled", "in": "live", "post": "finished"}.get(status, "scheduled")
                    hn, an = norm_team(hname), norm_team(aname)
                    m = Match(match_id=f"espn:{ev.get('id')}", source=self.name,
                              kickoff_utc=ko, home=hname, away=aname,
                              home_norm=hn, away_norm=an, league=slug,
                              league_label=(league_label(slug)
                                            or ((ev.get("season") or {}).get("slug") or "")),
                              status=st,
                              alt_ids={self.name: str(ev.get("id"))})
                    htid = str(((home.get("team") or {}).get("id")) or "")
                    atid = str(((away.get("team") or {}).get("id")) or "")
                    venue = comp.get("venue") or {}
                    vaddr = venue.get("address") or {}
                    m.raw = {"venue": venue.get("fullName"),
                             "home_form": home.get("form"), "away_form": away.get("form"),
                             "home_id": htid, "away_id": atid}
                    # ville/pays du stade persistes dans alt_ids (m.raw n'est pas
                    # stocke en DB) -> servent au geocodage meteo du match,
                    # y compris apres fusion avec un match fdata.
                    if vaddr.get("city"):
                        m.alt_ids["espn_venue_city"] = str(vaddr["city"]).strip()
                    if vaddr.get("country"):
                        m.alt_ids["espn_venue_country"] = str(vaddr["country"]).strip()
                    # ids persistes : indispensables pour schedules/resultats ESPN meme
                    # apres fusion avec un match fdata (m.raw n'est pas persiste en DB)
                    if htid:
                        m.alt_ids["espn_home_id"] = htid
                    if atid:
                        m.alt_ids["espn_away_id"] = atid
                    m.alt_ids["espn_slug"] = slug
                    out.append(m)
                except Exception:
                    continue
        return out

    def fetch_odds(self, match) -> List[Quote]:
        espn_id = (match.alt_ids or {}).get(self.name) or \
                  (match.match_id[5:] if match.match_id.startswith("espn:") else None)
        if not espn_id or not match.kickoff_utc:
            return []
        data = self.scoreboard(self._slug_for(match), match.kickoff_utc.date())
        if not data:
            return []
        quotes = []
        now = utcnow()
        for ev in data.get("events", []):
            if str(ev.get("id")) != str(espn_id):
                continue
            comp = (ev.get("competitions") or [{}])[0]
            if not isinstance(comp, dict):
                continue
            seen_providers = set()
            for o in (comp.get("odds") or []):
                if not isinstance(o, dict):
                    continue
                prov_obj = o.get("provider") or {}
                if not isinstance(prov_obj, dict):
                    prov_obj = {}
                prov = (prov_obj.get("name") or "ESPN").strip()
                if prov.lower() in seen_providers:
                    # ESPN répète parfois le même fournisseur (un bloc par ligne) :
                    # on garde le premier bloc complet, sans plafonner à 2 fournisseurs
                    continue
                seen_providers.add(prov.lower())
                ml = o.get("moneyline") or {}
                side = {"HOME": "home", "DRAW": "draw", "AWAY": "away"}
                have_draw = False
                for out_key, sub in side.items():
                    node = ml.get(sub)
                    odds = None
                    if isinstance(node, dict):
                        if "moneyLine" in node:
                            odds = american_to_decimal(node["moneyLine"])
                        else:
                            _, odds = _pick(node)
                    if odds and odds > 1.0:
                        quotes.append(Quote(match.match_id, "1X2", None, out_key, odds,
                                            prov, self.name, fetched_at=now))
                        if out_key == "DRAW":
                            have_draw = True
                do = o.get("drawOdds") or {}
                d_odds = american_to_decimal(do.get("moneyLine"))
                if d_odds and d_odds > 1.0 and not have_draw:
                    quotes.append(Quote(match.match_id, "1X2", None, "DRAW", d_odds,
                                        prov, self.name, fetched_at=now))
                # Over / Under
                line = o.get("overUnder")
                try:
                    line = float(line) if line is not None else None
                except Exception:
                    line = None
                tot = o.get("total") or {}
                for out_key, sub in (("OVER", "over"), ("UNDER", "under")):
                    _, odds = _pick(tot.get(sub) or {})
                    if line is None:
                        line = _line_of(((tot.get(sub) or {}).get("close") or {}).get("line") or "")
                    if odds and odds > 1.0 and line is not None:
                        quotes.append(Quote(match.match_id, "TOTAL", line, out_key, odds,
                                            prov, self.name, fetched_at=now))
                # Handicap (pointSpread soccer = AH buts). ESPN expose DEJA le
                # handicap de CHAQUE equipe (verifie live le 26/12/2026 sur
                # eng.2 : Stoke a Bristol City -> home line=+0.5, away line=-0.5).
                # Convention footbot : la ligne portee par la cote = handicap de
                # l'equipe pariee -> on stocke la ligne TELLE QUELLE pour HOME
                # et AWAY. Ne JAMAIS appliquer de sign=-1 ici : l'ancien code
                # inversait les handicaps AWAY (away -0.5 stocke +0.5), ce qui
                # rattachait les cotes a la mauvaise ligne et fabriquait des
                # valeurs fantomes (ex. Middlesbrough +0.5 @2.10 pour une cote
                # DraftKings qui portait en fait sur away -0.5).
                ps = o.get("pointSpread") or {}
                for out_key, sub in (("HOME", "home"), ("AWAY", "away")):
                    pline, odds = _pick(ps.get(sub) or {})
                    if odds and odds > 1.0 and pline is not None:
                        quotes.append(Quote(match.match_id, "AH", pline, out_key, odds,
                                            prov, self.name, fetched_at=now))
        return quotes

    def fetch_injuries(self, match) -> Optional[dict]:
        slug = self._slug_for(match)
        res = self.fetch.get(f"{BASE}/{slug}/injuries", kind="espn_injuries", respect_robots=False)
        if res is None:
            self._fail("injuries")
            return None
        try:
            data = res.json()
        except Exception:
            return None
        out: Dict[str, List[dict]] = {}
        for item in data.get("injuries", []) or []:
            team = ((item.get("team") or {}).get("displayName") or "")
            ath = item.get("athlete") or {}
            status = (item.get("status") or item.get("type") or {})
            label = status.get("description") or status.get("detail") or \
                    (status if isinstance(status, str) else "")
            if team and ath.get("displayName"):
                out.setdefault(norm_team(team), []).append(
                    {"player": ath.get("displayName"), "status": str(label)})
        return out

    def fetch_result(self, match) -> Optional[dict]:
        espn_id = (match.alt_ids or {}).get(self.name)
        if not espn_id or not match.kickoff_utc:
            return None
        for dd in (match.kickoff_utc.date(), match.kickoff_utc.date() + timedelta(days=1)):
            data = self.scoreboard(self._slug_for(match), dd)
            if not data:
                continue
            for ev in data.get("events", []):
                if str(ev.get("id")) != str(espn_id):
                    continue
                if not ((ev.get("status") or {}).get("type") or {}).get("completed"):
                    continue
                comp = (ev.get("competitions") or [{}])[0]
                scores = {}
                for c in comp.get("competitors", []):
                    side = "home_goals" if c.get("homeAway") == "home" else "away_goals"
                    v = ((c.get("score") or {}).get("displayValue")
                         if isinstance(c.get("score"), dict) else c.get("score"))
                    try:
                        scores[side] = float(v)
                    except Exception:
                        pass
                if "home_goals" in scores and "away_goals" in scores:
                    return scores
        return None

    # ---------- historique par equipe (Elo interne + profils) ----------
    def _slug_for(self, match) -> str:
        """Slug ESPN du match (persiste a la decouverte), sinon league du match."""
        return (match.alt_ids or {}).get("espn_slug") or match.league

    def fetch_team_history(self, match) -> Dict[str, List[MatchStats]]:
        """Historique recent (buts seuls) des deux equipes via leurs schedules ESPN.

        Retourne {team_norm: [MatchStats, ...]} (15 derniers matchs termines).
        Un evenement sans score termine est ignore : aucune donnee inventee.
        Ces lignes alimentent team_stats (dedup via PRIMARY KEY) donc l'Elo
        interne et les profils de buts, y compris les matchs UEFA qui relient
        les championnats entre eux.
        """
        slug = self._slug_for(match)
        if not slug:
            return {}
        out: Dict[str, List[MatchStats]] = {}
        for side, tnorm in (("home", match.home_norm), ("away", match.away_norm)):
            tid = (match.alt_ids or {}).get(f"espn_{side}_id")
            if not tid or not tnorm:
                continue
            res = self.fetch.get(f"{BASE}/{slug}/teams/{tid}/schedule",
                                 kind="espn_sched", respect_robots=False)
            if res is None:
                self._fail(f"sched {tid}")
                continue
            try:
                data = res.json()
            except Exception as e:
                self._fail(repr(e))
                continue
            self._ok()
            rows: List[MatchStats] = []
            for ev in (data.get("events") or []):
                try:
                    # shape "schedule" : status dans competitions[0] (pas au
                    # niveau de l'event comme sur /scoreboard)
                    comp = (ev.get("competitions") or [{}])[0]
                    if not isinstance(comp, dict):
                        continue
                    st = ((comp.get("status") or {}).get("type")
                          or (ev.get("status") or {}).get("type") or {})
                    if not st.get("completed"):
                        continue
                    me = opp = None
                    for c in comp.get("competitors") or []:
                        if str(((c.get("team") or {}).get("id")) or "") == str(tid):
                            me = c
                        else:
                            opp = c
                    if me is None or opp is None:
                        continue

                    def _goals(c):
                        v = c.get("score")
                        if isinstance(v, dict):
                            v = v["value"] if v.get("value") is not None \
                                else v.get("displayValue")
                        try:
                            return float(v)
                        except Exception:
                            return None

                    gf, ga = _goals(me), _goals(opp)
                    if gf is None or ga is None:
                        continue
                    d = (ev.get("date") or "")[:10]
                    if not d:
                        continue
                    oname = ((opp.get("team") or {}).get("displayName") or "").strip()
                    rows.append(MatchStats(
                        date=d, league=slug, opponent_norm=norm_team(oname),
                        is_home=(me.get("homeAway") == "home"),
                        goals_for=gf, goals_against=ga))
                except Exception:
                    continue
            if rows:
                rows.sort(key=lambda s: s.date, reverse=True)
                out[tnorm] = rows[:15]
        return out

    def fetch_standings(self, slug: str) -> Optional[Dict[str, Dict]]:
        """Classement officiel de la ligue (API publique ESPN, cache 24 h).
        Retourne {team_norm: {"rank": int|None, "points": float|None}}.
        Utilise par l'agent Contexte ; degradation gracieuse si l'endpoint
        n'existe pas pour cette ligue (aucune donnee inventee)."""
        res = self.fetch.get(f"{BASE}/{slug}/standings",
                             kind="espn_standings", respect_robots=False)
        if res is None:
            self._fail("standings")
            return None
        self._ok()
        try:
            data = res.json()
        except Exception as e:
            self._fail(repr(e))
            return None
        out: Dict[str, Dict] = {}
        for child in data.get("children") or []:
            entries = ((child.get("standings") or {}).get("entries")) or []
            for entry in entries:
                team = entry.get("team") or {}
                nm = (team.get("displayName") or "").strip()
                if not nm:
                    continue
                rank = pts = None
                for s in entry.get("stats") or []:
                    nm_s = str(s.get("name") or "")
                    if nm_s == "rank" and rank is None:
                        try:
                            rank = int(s.get("value"))
                        except Exception:
                            rank = None
                    elif nm_s == "points" and pts is None:
                        try:
                            pts = float(s.get("value"))
                        except Exception:
                            pts = None
                out[norm_team(nm)] = {"rank": rank, "points": pts}
        return out or None
