# -*- coding: utf-8 -*-
"""Commandes Telegram de controle. Le bot reste 100% autonome : Telegram sert
uniquement a RECLAMER vite l'information (etat, analyses, resultats) et a
forcer un cycle immediat. Aucune action ne requiert l'utilisateur.

Securite : seules les mises a jour provenant du chat_id configure sont traitees ;
toute autre origine est ignoree (journalisee).

Commandes : /start /help /menu /status /today /recs /match <texte|id> /stats /perf
            /health /config /once /corriger <texte|id> <hg>-<ag> /value /agents
Bouton inline « Corriger le résultat » sous chaque reco envoyée -> le score
répondu en chat devient la référence officielle du match (result_overrides).
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .evidence import WEIGHTS

HELP = """FootBot — commandes (bot 100% autonome, Telegram = telecommande)
/status — etat general : dernier cycle, sources, Elo, file d'envoi
/today — matchs du jour (locaux) avec cotes disponibles
/recs — dernieres recommandations (envoyees / en attente)
/match <equipe ou id> — analyse detaillee d'un match
/stats — volumetrie DB + top Elo interne
/perf — performance des recos reglees (ROI, reussite, CLV)
/value — radar des values du moment (conscience + agents)
/chasse — chasse MANUELLE : cycle complet forcé + top values envoyées ici
/agents — credibilite des agents + lecons de la conscience
/health — sante des sources (ok/erreurs)
/config — parametres actifs (token masque)
/once — force un cycle complet immediat
/corriger <equipe|id> <hg>-<ag> — impose le vrai score d'un match
      (ou bouton « Corriger le résultat » sous une reco, puis repondez 2-1)
/aide, /menu identiques a /help"""

# Bouton de correction : etat de conversation minimal (un seul match a la fois).
CORR_KEY = "corr_pending"
CORR_TTL_H = 2
_CANCEL_WORDS = {"annuler", "cancel", "stop"}
_SCORE_RE = re.compile(r"^(\d{1,2})\s*[-:]\s*(\d{1,2})$")


def parse_score(text: str):
    """« 2-1 », « 2:1 », « 2 - 1 » -> (2.0, 1.0) ; sinon None."""
    m = _SCORE_RE.match((text or "").strip())
    if not m:
        return None
    return float(int(m.group(1))), float(int(m.group(2)))


class Commands:
    def __init__(self, cfg, db, bot, log):
        self.cfg = cfg
        self.db = db
        self.bot = bot
        self.log = log
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
        self._offset = int(db.kv_get("tg_offset") or 0)

    # ---------------- polling ----------------
    def poll(self) -> int:
        """Traite les mises a jour Telegram ; retourne le nb de commandes executees."""
        data = self.bot.get_updates(offset=self._offset, timeout=2, limit=10)
        if not data:
            return 0
        n = 0
        for upd in data.get("result", []):
            try:
                self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
            except (TypeError, ValueError):
                continue
            try:
                if self.handle(upd):
                    n += 1
            except Exception:
                self.log.exception("Commande en erreur")
        self.db.kv_set("tg_offset", self._offset)
        return n

    # ---------------- securite ----------------
    def _allowed(self, chat_id) -> bool:
        allowed = self.cfg.get("telegram.chat_id") or self.db.kv_get("telegram_chat_id")
        if allowed is None:
            return False
        return str(chat_id) == str(allowed)

    # ---------------- routage ----------------
    def handle(self, upd: dict) -> bool:
        cb = upd.get("callback_query")
        if cb:
            self._handle_callback(cb)
            return True
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat_id = (msg.get("chat") or {}).get("id")
        if not text or chat_id is None:
            return False
        if not text.startswith("/"):
            return self._pending_score(chat_id, text)
        if not self._allowed(chat_id):
            self.log.warning("Commande refusee : chat non autorise (%s)", chat_id)
            return False
        self._chat_id = chat_id   # pour les commandes qui repondent plus tard (/chasse)
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = (parts[1] if len(parts) > 1 else "").strip()
        handler = {
            "/start": self.cmd_help, "/help": self.cmd_help, "/aide": self.cmd_help,
            "/menu": self.cmd_help,
            "/status": self.cmd_status, "/today": self.cmd_today,
            "/recs": self.cmd_recs, "/match": self.cmd_match,
            "/stats": self.cmd_stats, "/perf": self.cmd_perf, "/health": self.cmd_health,
            "/config": self.cmd_config, "/once": self.cmd_once,
            "/corriger": self.cmd_corriger,
            "/value": self.cmd_value, "/agents": self.cmd_agents,
            "/chasse": self.cmd_chasse,
        }.get(cmd)
        if handler is None:
            reply = f"Commande inconnue : {cmd}\n\n{HELP}"
        else:
            try:
                reply = handler(arg)
            except Exception as e:
                self.log.exception("Handler %s", cmd)
                reply = f"Erreur interne sur {cmd} : {e!r}"
        self.bot.send(reply, parse_mode=None)
        return True

    # ---------------- bouton de correction ----------------
    def _handle_callback(self, cb: dict) -> None:
        """Clic sur « Corriger le résultat » : arme la saisie du score en chat."""
        data = cb.get("data") or ""
        cb_id = cb.get("id")
        chat_id = ((cb.get("message") or {}).get("chat") or {}).get("id")
        match_id = data[5:].strip() if data.startswith("corr:") else ""
        if not match_id or not self._allowed(chat_id):
            if cb_id:
                self.bot.answer_callback(cb_id, "Bouton indisponible.")
            return
        row = self.db.get_match(match_id) or {}
        label = f"{row.get('home')} - {row.get('away')}" if row else match_id
        self.db.kv_set(CORR_KEY, {"chat_id": chat_id, "match_id": match_id,
                                  "at": datetime.now(timezone.utc).isoformat()})
        self.bot.answer_callback(
            cb_id, f"Correction de « {label} » : envoyez le score final sous la "
                   "forme 2-1 (ou « annuler »).")

    def _pending_score(self, chat_id, text: str) -> bool:
        """Reponse en chat pendant une correction armee (score « 2-1 » / annuler)."""
        st = self.db.kv_get(CORR_KEY) or {}
        if not st or str(st.get("chat_id")) != str(chat_id):
            return False
        if not self._allowed(chat_id):
            return False
        try:
            at = datetime.fromisoformat(st.get("at") or "")
        except Exception:
            at = None
        if at is None or datetime.now(timezone.utc) - at > timedelta(hours=CORR_TTL_H):
            self.db.exec("DELETE FROM kv WHERE key=?", (CORR_KEY,))
            return False
        low = text.lower()
        if low in _CANCEL_WORDS:
            self.db.exec("DELETE FROM kv WHERE key=?", (CORR_KEY,))
            self.bot.send("Correction annulée.", parse_mode=None)
            return True
        parsed = parse_score(text)
        if parsed is None:
            self.bot.send("Score invalide. Format attendu : 2-1 (ou « annuler »).",
                          parse_mode=None)
            return True
        hg, ag = parsed
        reply = self._apply_correction(st.get("match_id"), hg, ag, note=f"tg:{chat_id}")
        self.db.exec("DELETE FROM kv WHERE key=?", (CORR_KEY,))
        self.bot.send(reply, parse_mode=None)
        return True

    def _apply_correction(self, match_id, hg: float, ag: float, note: str) -> str:
        """Enregistre le résultat manuel ; le pipeline le considera autoritaire."""
        self.db.set_result_override(match_id, hg, ag, note=note)
        row = self.db.get_match(match_id) or {}
        label = f"{row.get('home')} - {row.get('away')}" if row else str(match_id)
        self.log.info("Correction manuelle %s : %g-%g (%s)", match_id, hg, ag, note)
        return (f"✏️ Résultat corrigé : {label} {int(hg)}-{int(ag)}. "
                "Il fera foi au prochain réglage des résultats (calibration incluse).")

    def cmd_corriger(self, arg: str = "") -> str:
        """/corriger <equipe|id> <hg>-<ag> : corrige un résultat directement."""
        arg = (arg or "").strip()
        m = re.search(r"(\d{1,2})\s*[-:]\s*(\d{1,2})\s*$", arg)
        if not m:
            return ("Usage : /corriger <equipe ou id> <hg>-<ag> "
                    "(ex. /corriger Arsenal 2-1).")
        team = arg[:m.start()].strip()
        if not team:
            return ("Usage : /corriger <equipe ou id> <hg>-<ag> "
                    "(ex. /corriger Arsenal 2-1).")
        hg, ag = float(int(m.group(1))), float(int(m.group(2)))
        rows = []
        if "#" in team or ":" in team:
            r = self.db.get_match(team)
            if r:
                rows = [r]
        if not rows:
            like = f"%{team.lower()}%"
            rows = self.db.query(
                """SELECT * FROM matches
                   WHERE (LOWER(home) LIKE ? OR LOWER(away) LIKE ?
                          OR LOWER(home_norm) LIKE ? OR LOWER(away_norm) LIKE ?)
                   AND kickoff_utc >= datetime('now', '-6 hours')
                   ORDER BY kickoff_utc LIMIT 5""", (like, like, like, like))
        if not rows:
            return f"Aucun match trouvé pour « {team} »."
        if len(rows) > 1:
            lines = ["Plusieurs matchs — précisez l'identifiant :"]
            for r in rows:
                lines.append(f"{r['match_id']} | {self._fmt_ko(r['kickoff_utc'])} "
                             f"{r['home']} - {r['away']}")
            return "\n".join(lines)
        return self._apply_correction(rows[0]["match_id"], hg, ag, note="cmd")

    # ---------------- utilitaires ----------------
    @staticmethod
    def _cap(text: str, limit: int = 3800) -> str:
        if len(text) <= limit:
            return text
        return text[:limit] + "\n…(tronque)"

    def _now_local(self) -> datetime:
        return datetime.now(self.tz)

    def _fmt_ko(self, ko_iso: Optional[str]) -> str:
        try:
            ko = datetime.fromisoformat(ko_iso)
            return ko.astimezone(self.tz).strftime("%d/%m %H:%M")
        except Exception:
            return "horaire inconnu"

    # ---------------- commandes ----------------
    def cmd_help(self, arg: str = "") -> str:
        return HELP

    def cmd_status(self, arg: str = "") -> str:
        now = datetime.now(timezone.utc)
        lines = [f"🤖 FootBot — {self._now_local().strftime('%d/%m %H:%M')} (heure FR)"]

        last = self.db.kv_get("last_cycle_summary")
        if last:
            lines.append(f"\nDernier cycle : {last.get('cycle_at', '?')}")
            for k in ("discover", "collect", "analyze"):
                if last.get(k):
                    lines.append(f"  {k}: {json.dumps(last[k], ensure_ascii=False)}")
        else:
            lines.append("\nDernier cycle : inconnu (redemarrage recent ?)")

        elos = self.db.kv_get("internal_elos") or {}
        if elos:
            lines.append(f"Elo interne : {elos.get('n_teams', '?')} equipes "
                         f"(calcule {str(elos.get('computed_at', '?'))[:19]})")

        pending = self.db.query(
            """SELECT COUNT(*) AS n FROM recommendations r JOIN matches m
               ON m.match_id = r.match_id WHERE m.kickoff_utc >= ?""",
            (now.isoformat(),))[0]["n"]
        unsent = self.db.query(
            """SELECT COUNT(*) AS n FROM recommendations r
               WHERE r.match_id NOT IN (SELECT match_id FROM sent_messages)""")[0]["n"]
        lines.append(f"Recos : {pending} a venir, {unsent} jamais envoyees")

        h = self.db.health()
        if h:
            bits = [f"{k}:{'OK' if v.get('last_ok') and not v.get('err') else v.get('err', 0)}"
                    for k, v in h.items()]
            lines.append("Sources : " + ", ".join(bits))
        return self._cap("\n".join(lines))

    def cmd_today(self, arg: str = "") -> str:
        d = self._now_local().date()
        start = datetime(d.year, d.month, d.day, tzinfo=self.tz).astimezone(timezone.utc)
        end = start + timedelta(days=1)
        rows = self.db.matches_in_window(start.isoformat(), end.isoformat())
        if not rows:
            return "Aucun match trouve pour aujourd'hui."
        lines = [f"📅 Matchs du jour ({d.isoformat()}) — {len(rows)} trouves"]
        for r in rows[:40]:
            nq = self.db.query("SELECT COUNT(*) AS n FROM quotes WHERE match_id=?",
                               (r["match_id"],))[0]["n"]
            lines.append(f"{self._fmt_ko(r['kickoff_utc'])} | {r['home']} - {r['away']} "
                         f"[{r.get('league_label') or r.get('league')}] "
                         f"{'cotes ' + str(nq) if nq else 'sans cotes'}")
        if len(rows) > 40:
            lines.append(f"… +{len(rows) - 40} autres")
        return self._cap("\n".join(lines))

    def cmd_recs(self, arg: str = "") -> str:
        rows = self.db.query(
            """SELECT r.*, m.home, m.away, m.kickoff_utc AS ko FROM recommendations r
               JOIN matches m ON m.match_id = r.match_id
               ORDER BY r.created_at DESC LIMIT 15""")
        if not rows:
            return "Aucune recommandation enregistree pour l'instant."
        lines = ["🎯 Dernieres recommandations"]
        for r in rows:
            sent_rows = self.db.query(
                "SELECT market_key FROM sent_messages WHERE match_id=? AND "
                "(market_key=? OR market_key=?)",
                (r["match_id"], r["market_key"], f"{r['market_key']}|UPD"))
            etat = "envoyee" if sent_rows else "EN ATTENTE"
            ko = self._fmt_ko(r["ko"])
            lines.append(
                f"{ko} | {r['home']} - {r['away']}\n"
                f"   {r['selection']}" + (f" (ligne {r['line']})" if r["line"] is not None else "") +
                f" @ {r['odds']:.2f} | EV {self._pct(r['ev'])} | {etat}")
        return self._cap("\n".join(lines))

    @staticmethod
    def _pct(x) -> str:
        return f"{x * 100:+.1f}%" if x is not None else "n/d"

    def cmd_match(self, arg: str = "") -> str:
        if not arg:
            return "Usage : /match <equipe ou id> (ex. /match Anderlecht, /match espn:703845)"
        rows = []
        if "#" in arg or ":" in arg:
            r = self.db.get_match(arg)
            if r:
                rows = [r]
        if not rows:
            like = f"%{arg.lower()}%"
            rows = self.db.query(
                """SELECT * FROM matches
                   WHERE (LOWER(home) LIKE ? OR LOWER(away) LIKE ?
                          OR LOWER(home_norm) LIKE ? OR LOWER(away_norm) LIKE ?)
                   AND kickoff_utc >= datetime('now', '-6 hours')
                   ORDER BY kickoff_utc LIMIT 5""", (like, like, like, like))
        if not rows:
            return f"Aucun match trouve pour « {arg} »."
        if len(rows) > 1:
            lines = ["Plusieurs matchs — precisez l'identifiant :"]
            for r in rows:
                lines.append(f"{r['match_id']} | {self._fmt_ko(r['kickoff_utc'])} "
                             f"{r['home']} - {r['away']}")
            return "\n".join(lines)
        m = dict(rows[0])
        mid = m["match_id"]
        lines = [f"⚽ {m['home']} - {m['away']}",
                 f"🏆 {m.get('league_label') or m.get('league')} — 🕐 "
                 f"{self._fmt_ko(m['kickoff_utc'])} — statut {m.get('status')}"]
        a = self.db.kv_get(f"analysis:{mid}") or {}
        if a:
            lines += ["", f"Lambdas : {a.get('lambda_home')} / {a.get('lambda_away')} "
                          f"(sup Elo : {a.get('elo_sup')})",
                      f"Completude : {a.get('completeness')} | manquant : "
                      f"{', '.join(a.get('missing') or []) or 'aucun'}"]
            if a.get("no_bet_reason"):
                lines.append(f"NO-BET : {a['no_bet_reason']}")
            for e in (a.get("markets") or [])[:6]:
                lines.append(f"  {e['selection']}: p={e['prob']:.3f} "
                             f"EV={self._pct(e['ev'])} {'jouable' if e['playable'] else 'non cote'}")
        else:
            lines.append("(pas encore analyse)")
        bq = self.db.best_quotes(mid)
        if bq:
            lines += ["", "Cotes (meilleures) :"]
            for (mk, ln, out), q in sorted(bq.items())[:10]:
                lines.append(f"  {mk}{' ' + str(ln) if ln is not None else ''} {out} "
                             f"@ {q['odds']:.2f} ({q.get('bookmaker') or '?'})")
        rec = self.db.query("SELECT * FROM recommendations WHERE match_id=?", (mid,))
        if rec:
            r = dict(rec[0])
            payload = json.loads(r.get("payload") or "{}")
            lines += ["", f"Reco : {r['selection']} @ {r['odds']:.2f} | "
                          f"EV {self._pct(r['ev'])} | mise {r['stake_units']:.2f}u"]
            for rk in (payload.get("risks") or [])[:4]:
                lines.append(f"  ⚠️ {rk}")
        return self._cap("\n".join(lines))

    def cmd_stats(self, arg: str = "") -> str:
        def count(table):
            try:
                return self.db.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
            except Exception:
                return "?"
        lines = ["📊 Volumetrie :",
                 f"matches {count('matches')} | team_stats {count('team_stats')} | "
                 f"quotes {count('quotes')} | referee_stats {count('referee_stats')}",
                 f"outcomes {count('outcomes')} | recommendations {count('recommendations')} | "
                 f"sent {count('sent_messages')} | evidence {count('evidence')}"]
        elos = self.db.kv_get("internal_elos") or {}
        pairs = sorted((elos.get("elos") or {}).items(), key=lambda kv: kv[1], reverse=True)[:8]
        if pairs:
            lines += ["", "Top Elo interne :",
                      ", ".join(f"{t} {v:.0f}" for t, v in pairs)]
        try:
            clv = self.db.clv_stats()
        except Exception:
            clv = None
        if clv and clv.get("n"):
            lines += ["", f"CLV moyen : {clv['avg']:+.1%} sur {clv['n']} paris "
                          f"(cloture battue {clv['beat']}/{clv['n']})"]
        return self._cap("\n".join(lines))

    def cmd_perf(self, arg: str = "") -> str:
        """Performance des recos reglees (ROI, reussite, CLV) — pas un edge."""
        from .engine.perf import summarize
        try:
            rows = self.db.perf_rows()
        except Exception:
            rows = []
        s = summarize(rows)
        if not s["all"]["n"]:
            return ("📊 Performance : aucune reco reglee pour l'instant "
                    "(les recos sont reglees a la reception du resultat).")

        def fmt(a):
            if not a["n"]:
                return "n=0"
            out = (f"n={a['n']} | ROI {a['roi']:+.1%} ({a['profit']:+.2f}u) | "
                   f"reussite {a['hit']:.1%}")
            if a.get("pred") is not None:
                out += f" | proba moy {a['pred']:.1%}"
            if a.get("brier") is not None:
                out += f" | Brier {a['brier']:.3f}"
            if a.get("clv") is not None:
                out += f" | CLV {a['clv']:+.1%} (n={a['clv_n']})"
            return out

        lines = ["📊 Performance des recos reglees :",
                 "  Poussees Telegram : " + fmt(s["sent"]),
                 "  Toutes recos : " + fmt(s["all"]), "", "Par marche :"]
        for mk, a in s["by_market"].items():
            lines.append(f"  {mk} n={a['n']} ROI {a['roi']:+.1%} | "
                         f"reussite {a['hit']:.1%}")
        lines += ["", "Echantillon court : ceci mesure les recos emises, pas un "
                      "edge (walk-forward historique negatif)."]
        return self._cap("\n".join(lines))

    def cmd_value(self, arg: str = "") -> str:
        """Radar des values du moment (classement de la conscience + digest)."""
        try:
            from .agents.valuehunt import ValueHunt
            vh = ValueHunt(self.cfg, self.db, self.log)
            txt = vh.digest_text()
        except Exception as e:
            return f"Value hunt indisponible : {e!r}"
        return self._cap(txt or "Value hunt vide.")

    def cmd_agents(self, arg: str = "") -> str:
        """Credibilite des agents + lecons apprises par la conscience."""
        lines = ["🤖 Credibilite des agents (precision ponderee) :"]
        rows = self.db.query("SELECT * FROM agent_scores ORDER BY acc DESC")
        if rows:
            for r in rows:
                lines.append(f"• {r['agent']} : {float(r['acc']) * 100:.0f}% "
                             f"(n={int(r['n_claims'] or 0)})")
        else:
            lines.append("Aucune affirmation evaluee pour l'instant.")
        try:
            lessons = self.db.lessons() or {}
        except Exception:
            lessons = {}
        if lessons:
            lines += ["", "Lecons de la conscience (regles du verificateur) :"]
            for rule, v in sorted(lessons.items()):
                rej = int(v.get("n_reject") or 0)
                rejw = int(v.get("n_reject_wrong") or 0)
                sup = int(v.get("n_support") or 0)
                supw = int(v.get("n_support_wrong") or 0)
                lines.append(f"• {rule} : rejets {rej - rejw}/{rej} justifies, "
                             f"soutiens {sup - supw}/{sup}")
        return self._cap("\n".join(lines))

    def cmd_chasse(self, arg: str = "") -> str:
        """Chasse MANUELLE aux values fortes : force un cycle complet (decouverte,
        collecte, analyse, examen par les agents + conscience) puis envoie le
        top des values du moment dans CE chat. Fonctionne aussi quand le PC est
        eteint : le prochain passage GitHub Actions executera la demande."""
        chat = getattr(self, "_chat_id", None) or self.cfg.get("telegram.chat_id")
        self.db.kv_set("force_cycle", datetime.now(timezone.utc).isoformat())
        self.db.kv_set("value_hunt_request", {"chat_id": chat})
        return ("🏹 Chasse aux values lancée !\n\n"
                "• Cycle complet forcé : découverte + cotes fraîches + analyse + "
                "vérification par les agents et la conscience\n"
                "• Le top des values du moment arrive ICI juste après\n"
                "• Si le PC est éteint, ce sera le prochain passage GitHub "
                "Actions (≤ 2 h) qui exécutera la chasse")

    def cmd_health(self, arg: str = "") -> str:
        h = self.db.health()
        if not h:
            return "Aucune source enregistree (premier cycle pas encore passe ?)."
        lines = ["🩺 Sante des sources :"]
        for src, v in sorted(h.items()):
            err = (v.get("last_error") or "")[:80]
            lines.append(f"{src}: ok={v.get('ok', 0)} err={v.get('err', 0)}"
                         + (f" — dernier: {err}" if err else ""))
        return self._cap("\n".join(lines))

    def cmd_config(self, arg: str = "") -> str:
        c = self.cfg
        lines = ["⚙️ Configuration active :",
                 f"tz {c.get('timezone')} | db {c.get('database_path')}",
                 f"telegram: chat_id {c.get('telegram.chat_id')} | "
                 f"token {'present (masque)' if c.get('telegram.bot_token') else 'ABSENT'}",
                 f"seuils: edge>={c.get('analysis.min_edge')} ev>={c.get('analysis.min_ev')} "
                 f"completude>={c.get('analysis.min_completeness')} "
                 f"max_edge {c.get('analysis.max_edge_plausible', 0.2)}",
                 f"kelly {c.get('analysis.kelly_fraction')} | xg_weight "
                 f"{c.get('analysis.xg_weight')} | elo_weight {c.get('analysis.elo_weight')}",
                 f"fenetres: analyse {c.get('schedule.analyze_window_hours')}h "
                 f"envoi {c.get('schedule.send_window_hours')}h "
                 f"cycle {c.get('schedule.cycle_seconds')}s",
                 f"poids preuves: " + ", ".join(f"{k} {w}" for k, w in WEIGHTS.items())]
        return self._cap("\n".join(lines))

    def cmd_once(self, arg: str = "") -> str:
        self.db.kv_set("force_cycle", datetime.now(timezone.utc).isoformat())
        return ("♻️ Cycle complet force : decouverte + collecte + analyse + push "
                "immediats au prochain tick (<= 1 min). /status pour suivre.")
