# -*- coding: utf-8 -*-
"""Value Hunt : le radar quotidien des value fortes.

Roles :
- rank_now : classe en continu les values confirmees par la conscience
  (score de valeur), fenetre 48 h autour du coup d'envoi ;
- focus_order : REORDONNE la collecte pour que les matchs porteurs des
  plus fortes values soient traites en premier (le budget va la ou ca compte) ;
- build_digest : le rapport quotidien Telegram (values du jour, etat de la
  conscience, scores des agents, performance 7 jours) ;
- maybe_digest : gate quotidien (une seule fois par jour, heure configurable).
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from ..models import utcnow

_TAG = re.compile(r"<[^>]+>")


class ValueHunt:
    def __init__(self, cfg, db, log):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))

    # ---------- classement continu ----------
    def rank_now(self, limit: int = 20) -> List[Dict]:
        """Values confirmees/demotees a venir, triees par score de valeur."""
        now = utcnow()
        out = []
        for r in self.db.verdicts_recent(150):
            if r.get("verdict") == "REJECT":
                continue
            ko = r.get("ko")
            try:
                ko_dt = datetime.fromisoformat(ko) if ko else None
            except Exception:
                ko_dt = None
            if not ko_dt:
                continue
            if ko_dt < now - timedelta(hours=2) or ko_dt > now + timedelta(hours=48):
                continue
            r = dict(r)
            r["_ko_dt"] = ko_dt
            out.append(r)
        out.sort(key=lambda r: (-float(r.get("value_score") or 0), r["_ko_dt"]))
        return out[:limit]

    # ---------- focus de la collecte ----------
    def focus_order(self, matches, now: Optional[datetime] = None):
        """Remet les matchs porteurs de grosses values en tete de file.
        Tri stable : a score egal, l'ordre initial est conserve ; un match
        sans verdict garde sa place (jamais egare)."""
        scores: Dict[str, float] = {}
        try:
            for r in self.db.verdicts_recent(200):
                if r.get("verdict") == "REJECT":
                    continue
                mid = r.get("match_id")
                s = float(r.get("value_score") or 0)
                if mid and s > scores.get(mid, -1.0):
                    scores[mid] = s
        except Exception:
            return matches
        return sorted(matches, key=lambda m: -scores.get(m.match_id, 0.0))

    # ---------- digest quotidien ----------
    def build_digest(self) -> str:
        import html
        e = html.escape
        vstrong_score = float(self.cfg.get("value.vstrong_score", 65) or 65)
        now = utcnow()
        lines = ["💎 <b>FootBot — Value Hunt du jour</b>", ""]
        top = self.rank_now(int(self.cfg.get("value.digest_top", 6) or 6))
        if not top:
            lines.append("Aucune value confirmee dans la fenetre 48 h. "
                         "La veille continue.")
        else:
            lines.append("<b>Values du moment (conscience + agents) :</b>")
            for r in top:
                ko = r.get("_ko_dt") or r.get("ko")
                try:
                    k = ko.astimezone(self.tz).strftime("%d/%m %H:%M")
                except Exception:
                    k = "?"
                score = float(r.get("value_score") or 0)
                emoji = "💎" if (r.get("verdict") == "CONFIRM"
                                 and score >= vstrong_score) else "✅"
                lbl = "%s - %s" % (r.get("home") or "?", r.get("away") or "?")
                lines.append("%s <b>%.0f/100</b> — %s (%s) [%s]"
                             % (emoji, score, e(lbl), k, e(str(r.get("verdict") or ""))))
        # --- etat de la conscience sur 24 h ---
        try:
            recent = [r for r in self.db.verdicts_recent(200)
                      if (r.get("created_at") or "")[:10] == now.date().isoformat()]
            c = sum(1 for r in recent if r.get("verdict") == "CONFIRM")
            d = sum(1 for r in recent if r.get("verdict") == "DEMOTE")
            rj = sum(1 for r in recent if r.get("verdict") == "REJECT")
        except Exception:
            c = d = rj = 0
        lines += ["", "🧠 <b>Conscience 24 h</b> : %d confirmee(s), %d demotee(s), "
                  "%d rejetee(s)" % (c, d, rj)]
        # --- scores des agents (auto-amelioration) ---
        try:
            rows = self.db.query("SELECT * FROM agent_scores ORDER BY acc DESC")
            if rows:
                bits = ["%s %.0f%% (n=%d)" % (r["agent"], float(r["acc"]) * 100,
                                              int(r["n_claims"] or 0)) for r in rows]
                lines += ["", "🤖 <b>Agents</b> : " + " | ".join(bits)]
        except Exception:
            pass
        # --- perf 7 jours des verdicts evalues ---
        try:
            from ..pipeline import _hit_of
            cutoff = (now - timedelta(days=7)).date().isoformat()
            hits = total = 0
            rows2 = self.db.query(
                """SELECT v.payload, v.verdict, o.home_goals, o.away_goals, o.stats
                   FROM value_verdicts v JOIN outcomes o ON o.match_id=v.match_id
                   WHERE v.scored=1 AND substr(v.created_at,1,10) >= ?""", (cutoff,))
            for r in rows2:
                try:
                    pl = json_loads(r["payload"] or "{}")
                    st = None
                    try:
                        raw_st = r["stats"] if "stats" in r.keys() else None
                        st = json_loads(raw_st) if raw_st else None
                    except Exception:
                        st = None
                    hit = _hit_of(pl.get("market_key"), pl.get("line"),
                                  pl.get("outcome") or "",
                                  float(r["home_goals"]), float(r["away_goals"]),
                                  stats=st if isinstance(st, dict) else None)
                    if hit is None:
                        continue
                    total += 1
                    if r["verdict"] == "REJECT":
                        hits += 1 if hit == 0.0 else 0
                    else:
                        hits += 1 if hit == 1.0 else 0
                except Exception:
                    continue
            if total:
                lines += ["", "🎯 <b>Perf 7 j</b> : %d/%d bons verdicts (%.0f%%)"
                          % (hits, total, hits * 100.0 / total)]
        except Exception:
            pass
        lines += ["", "<i>La veille ne s'arrete jamais : chaque resultat "
                      "realimente les agents et la conscience.</i>"]
        return "\n".join(lines)

    def digest_text(self) -> str:
        """Version sans HTML (CLI/logs)."""
        return _TAG.sub("", self.build_digest()).strip()

    # ---------- gate quotidien ----------
    def maybe_digest(self, bot, now: Optional[datetime] = None) -> bool:
        if not bool(self.cfg.get("value.digest_enabled", False)):
            return False
        now = now or utcnow()
        loc = now.astimezone(self.tz)
        spec = str(self.cfg.get("value.digest_cron", "11:30") or "11:30")
        try:
            hh, mm = spec.split(":")[:2]
            target = loc.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        except Exception:
            target = loc.replace(hour=11, minute=30, second=0, microsecond=0)
        if loc < target:
            return False
        marker = "digest:" + loc.date().isoformat()
        if self.db.kv_get(marker):
            return False
        text = self.build_digest()
        try:
            mid = bot.send(text)
        except Exception as e:
            self.log.warning("digest envoi impossible : %r", e)
            return False
        self.db.kv_set(marker, now.isoformat())
        self.log.info("Digest value hunt envoye (msg=%s)", mid)
        return bool(mid)


def json_loads(s: str) -> Dict:
    import json
    try:
        return json.loads(s)
    except Exception:
        return {}
