# -*- coding: utf-8 -*-
"""Connecteur Telegram : envoi throttle, anti-doublon en DB, resolution auto du
chat_id via getUpdates, messages FR en HTML echappe.

Regles d'envoi :
- Seules les RECOMMANDATIONS VALIDEES sont poussees (jamais de NO-BET par defaut :
  pas de spam, la directive impose un pari non force).
- Max 2 messages par match : alerte initiale + 1 mise a jour si le pick change
  ET que l'EV progresse d'au moins +0.02.
- Dry-run : les messages sont journalises, jamais envoyes ni marques comme sent.
"""
import html
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Union
from zoneinfo import ZoneInfo

import requests

API = "https://api.telegram.org"


class TelegramBot:
    def __init__(self, cfg, db, log, dry_run: bool = False):
        self.cfg = cfg
        self.db = db
        self.log = log
        self.dry_run = dry_run
        self.token = cfg.get("telegram.bot_token", "")
        self.parse_mode = cfg.get("telegram.parse_mode", "HTML")
        self.min_interval = float(cfg.get("telegram.min_interval_s", 3.0))
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
        self._last_send = 0.0
        self.session = requests.Session()

    # ---------------- API brute ----------------
    def api(self, method: str, **params) -> Optional[dict]:
        if not self.token:
            self.log.error("Telegram : token absent")
            return None
        url = f"{API}/bot{self.token}/{method}"
        for attempt in range(4):
            try:
                r = self.session.post(url, json=params, timeout=20)
                if r.status_code == 429:
                    ra = r.headers.get("Retry-After")
                    delay = float(ra) if (ra or "").isdigit() else 5.0 * (attempt + 1)
                    self.log.warning("Telegram 429 : pause %.0fs", delay)
                    time.sleep(min(delay, 60))
                    continue
                data = r.json()
                if data.get("ok"):
                    return data
                self.log.warning("Telegram %s -> %s", method, data.get("description"))
                return None
            except requests.RequestException as e:
                self.log.warning("Telegram %s erreur reseau (%r) -> retry", method, e)
                time.sleep(2.0 * (attempt + 1))
            except ValueError:
                return None
        return None

    def get_me(self) -> Optional[dict]:
        return self.api("getMe")

    def get_updates(self, offset: int = 0, timeout: int = 0, limit: int = 20) -> Optional[dict]:
        """Polling des commandes utilisateur + clics de boutons (footbot.commands)."""
        return self.api("getUpdates", offset=offset, timeout=timeout, limit=limit,
                        allowed_updates=["message", "callback_query"])

    # ---------------- chat_id ----------------
    def chat_id(self) -> Optional[Union[int, str]]:
        cid = self.cfg.get("telegram.chat_id")
        if cid:
            return cid
        cid = self.db.kv_get("telegram_chat_id")
        if cid:
            return cid
        data = self.api("getUpdates", offset=0, timeout=0, limit=20,
                        allowed_updates=["message", "channel_post", "my_chat_member"])
        if not data:
            return None
        ids = []
        for upd in reversed(data.get("result", [])):  # plus recent d'abord
            msg = upd.get("message") or upd.get("channel_post") or \
                  (upd.get("my_chat_member") or {}).get("chat") or {}
            chat = msg.get("chat") or msg
            if chat.get("id"):
                ids.append(chat["id"])
        if not ids:
            return None
        cid = ids[0]
        self.db.kv_set("telegram_chat_id", cid)
        self._persist_chat_id(cid)
        self.log.info("chat_id resolu : %s", cid)
        return cid

    def _persist_chat_id(self, cid) -> None:
        """Ecrit le chat_id dans config.json pour persister sans re-resolution."""
        for path in ("config.json", os.environ.get("FOOTBOT_CONFIG", "") or None):
            if not path or not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                data.setdefault("telegram", {})["chat_id"] = cid
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
            except Exception as e:
                self.log.warning("Impossible de persister chat_id dans %s : %r", path, e)

    # ---------------- envoi ----------------
    def answer_callback(self, callback_id: str, text: Optional[str] = None,
                        show_alert: bool = False) -> Optional[dict]:
        """Acquitte un clic sur un bouton inline (toast Telegram)."""
        params: dict = {"callback_query_id": callback_id}
        if text:
            params["text"] = text[:200]
        if show_alert:
            params["show_alert"] = True
        return self.api("answerCallbackQuery", **params)

    def send(self, text: str, parse_mode="default",
             buttons: Optional[List[List[tuple]]] = None,
             chat_id: Optional[Union[int, str]] = None) -> Optional[int]:
        """Envoi d'un message. parse_mode="default" -> config ; None -> texte brut
        (commandes : evite les erreurs d'echappement HTML sur les noms d'equipes).
        buttons : rangees de couples (label, callback_data) -> clavier inline.
        chat_id : destinataire explicite (reponses differees type /chasse)."""
        if len(text) > 4096:
            text = text[:4090] + "\n…"
        if self.dry_run:
            self.log.info("[DRY-RUN] Telegram :\n%s\n%s", text, "-" * 60)
            return -1
        cid = chat_id if chat_id is not None else self.chat_id()
        if cid is None:
            self.log.warning("Telegram : aucun chat_id connu. Envoyez /start au bot "
                             "puis relancez (ou commande: python main.py setup-chat).")
            return None
        wait = self.min_interval - (time.time() - self._last_send)
        if wait > 0:
            time.sleep(wait)
        params = {"chat_id": cid, "text": text, "disable_web_page_preview": True}
        pm = self.parse_mode if parse_mode == "default" else parse_mode
        if pm:
            params["parse_mode"] = pm
        if buttons:
            params["reply_markup"] = {
                "inline_keyboard": [[{"text": lbl, "callback_data": data}
                                     for lbl, data in row] for row in buttons]}
        data = self.api("sendMessage", **params)
        self._last_send = time.time()
        if not data:
            return None
        return (data.get("result") or {}).get("message_id")

    # ---------------- construction des messages ----------------
    def _fmt_ko(self, ko: Optional[datetime]) -> str:
        if not ko:
            return "horaire inconnu"
        loc = ko.astimezone(self.tz)
        return loc.strftime("%d/%m %H:%M") + " (heure FR)"

    @staticmethod
    def _pct(x: Optional[float]) -> str:
        return f"{x * 100:+.1f}%" if x is not None else "n/d"

    def build_message(self, rec, is_update: bool = False) -> str:
        e = html.escape
        head = "🔁 <b>MISE A JOUR</b>\n" if is_update else ""
        consc = getattr(rec, "conscience", None) or {}
        badge = ""
        if consc.get("strong"):
            badge = ("\n💎 <b>VALUE FORTE</b> — conscience "
                     f"{float(consc.get('value_score') or 0):.0f}/100")
        lines = [
            head + f"⚽ <b>{e(rec.match_label)}</b>" + badge,
            f"🏆 {e(rec.league_label or 'Ligue inconnue')} — 🕐 {self._fmt_ko(rec.kickoff_utc)}",
            "",
            f"🎯 <b>{e(rec.selection)}</b>",
            f"   Cote <b>{rec.odds:.2f}</b>" + (f" ({e(rec.bookmaker)})" if rec.bookmaker else ""),
            f"   Modele <b>{rec.model_prob:.1%}</b> | Edge <b>{self._pct(rec.edge)}</b> | "
            f"EV <b>{self._pct(rec.ev)}</b>",
            f"💰 Mise conseillee : <b>{rec.stake_units:.2f}</b> unite(s) (Kelly 25% plafonne)",
            f"🔎 Confiance : <b>{rec.confidence:.0%}</b>",
        ]
        ev_lines = self._evidence_lines(rec.evidence)
        if ev_lines:
            lines += ["", "<b>Preuves :</b>"] + [f"• {l}" for l in ev_lines]
        if rec.alternates:
            alts = " | ".join(
                f"{e(a['selection'])} @{a['odds']:.2f} (EV {self._pct(a.get('ev'))})"
                for a in rec.alternates[:3])
            lines += ["", f"<b>Alternatives :</b> {alts}"]
        if rec.risks:
            lines += ["", "<b>Risques / invalidation :</b>"] + \
                     [f"⚠️ {e(r)}" for r in rec.risks[:4]]
        if consc:
            lines += ["", f"<b>Conscience :</b> {e(str(consc.get('verdict') or ''))} "
                      f"(score {float(consc.get('value_score') or 0):.0f}/100)"]
            for r in (consc.get("reasons") or [])[:3]:
                lines.append(f"• {e(str(r))}")
        ags = getattr(rec, "agents", None) or []
        if ags:
            try:
                ag_txt = " | ".join(
                    f"{e(str(a.get('agent', '?')))} {e(str(a.get('stance', '')))} "
                    f"({float(a.get('weight') or 0):.2f})" for a in ags[:4])
                lines.append(f"<b>Agents :</b> {ag_txt}")
            except Exception:
                pass
        lines += ["", "<i>Jeu responsable : mise unité = 1% de bankroll. "
                      "Aucun pari forcé — ceci est une analyse, pas un conseil financier.</i>"]
        return "\n".join(lines)

    def _evidence_lines(self, evidence: List) -> List[str]:
        out: List[str] = []
        e = html.escape
        for ev in evidence or []:
            try:
                if ev.kind == "form":
                    v = ev.value
                    out.append(f"Forme — {e(v['home']['name'])} : {e(v['home']['form'])} "
                               f"({v['home']['n']} matchs) ; {e(v['away']['name'])} : "
                               f"{e(v['away']['form'])} ({v['away']['n']} matchs)")
                elif ev.kind == "xg":
                    v = ev.value
                    out.append(f"xG moyens — {v['home']} (dom) / {v['away']} (ext)")
                elif ev.kind == "referee":
                    v = ev.value
                    out.append(f"{e(ev.label)} : {v['jaunes/match']} jaunes/match, "
                               f"{v['rouges/match']} rouges/match (n={v['n_matchs']})")
                elif ev.kind == "injuries":
                    bits = []
                    for team, players in (ev.value or {}).items():
                        names = ", ".join(p.get("player", "?") for p in players[:4])
                        bits.append(f"{e(team)} : {e(names)}")
                    if bits:
                        out.append("Absents — " + " ; ".join(bits))
                elif ev.kind == "lineups":
                    out.append(e(ev.label) + " disponibles")
                elif ev.kind == "odds":
                    v = ev.value
                    out.append("Bookmakers repérés : " + e(", ".join(v.get("bookmakers", []))))
                elif ev.kind == "integrity":
                    v = ev.value or {}
                    sig = "; ".join(str(s.get("detail") or "")
                                    for s in (v.get("signals") or [])[:3])
                    out.append(
                        f"Intégrité cotes : score {v.get('score')}/100 "
                        f"({e(str(v.get('level') or ''))})"
                        + (f" — {e(sig)}" if sig else " — aucun signal"))
                elif ev.kind == "weather":
                    v = ev.value or {}
                    sig = "; ".join(str(s.get("detail") or "")
                                    for s in (v.get("signals") or [])[:3])
                    fac = float(v.get("factor") or 1.0)
                    out.append(
                        f"Météo {e(str(v.get('city') or '?'))} : "
                        + (e(sig) if sig else "conditions normales")
                        + (f" — buts x{fac:.2f}" if fac < 1.0 else ""))
            except Exception:
                continue
        return out[:8]

    # ---------------- push ----------------
    def push_pending(self, now: Optional[datetime] = None) -> int:
        if not bool(self.cfg.get("schedule.push_recommendations", False)):
            # mode veille : le pipeline analyse/stocke/classe/calibre toujours,
            # mais aucun pari n'est pousse sur Telegram (pas d'edge mesure).
            return 0
        now = now or datetime.now(timezone.utc)
        hours = float(self.cfg.get("schedule.send_window_hours", 12))
        rows = self.db.query(
            """SELECT r.*, m.kickoff_utc AS ko FROM recommendations r
               JOIN matches m ON m.match_id = r.match_id""")
        sent = 0
        for r in rows:
            try:
                ko = datetime.fromisoformat(r["ko"]) if r["ko"] else None
            except Exception:
                ko = None
            if ko is None or ko.tzinfo is None:
                continue
            if not (now <= ko <= now + timedelta(hours=hours)):
                continue
            from .models import Recommendation
            payload = json.loads(r["payload"] or "{}")
            rec = Recommendation(
                match_id=r["match_id"],
                match_label="", kickoff_utc=ko, league_label="",
                market_key=r["market_key"], selection=r["selection"], line=r["line"],
                odds=r["odds"], model_prob=r["model_prob"], edge=r["edge"], ev=r["ev"],
                confidence=r["confidence"], stake_units=r["stake_units"],
                bookmaker=payload.get("bookmaker", ""),
                alternates=payload.get("alternates", []),
                risks=payload.get("risks", []),
                conscience=payload.get("conscience") or {},
                agents=payload.get("agents") or [])
            rec.match_label, rec.league_label = self._labels_from_db(r)
            is_update, upd_key = self._update_state(r)
            if is_update is None:
                continue  # plafond de 2 messages atteint
            if self.db.sent(r["match_id"], upd_key):
                continue  # deja envoye (alerte ou mise a jour)
            if is_update and not self._update_justified(r):
                continue
            text = self.build_message(rec, is_update=is_update)
            # bouton de correction : permet d'imposer le vrai score si les
            # sources se trompent (resultat manuel > resultats automatiques).
            buttons = [[("✏️ Corriger le résultat", f"corr:{r['match_id']}")]]
            mid = self.send(text, buttons=buttons)
            if mid is None:
                continue  # echec d'envoi : on reessaiera au prochain cycle
            self.db.mark_sent(r["match_id"], upd_key, mid)
            sent += 1
        return sent

    # ---------------- combiné du jour (cote >= 10, gates stricts) ----------------
    def build_combo_message(self, combo) -> str:
        e = html.escape
        lines = [
            f"🎟️ <b>COMBINÉ DU JOUR</b> — cote <b>{combo.odds:.2f}</b>",
            f"🎯 Probabilité modèle <b>{combo.model_prob:.1%}</b> | "
            f"EV <b>{self._pct(combo.ev)}</b> | Edge <b>{self._pct(combo.edge)}</b>",
            f"💰 Mise conseillée : <b>{combo.stake_units:.2f}</b> unité(s) "
            f"(Kelly 10% plafonné, max 0.5 u)",
            "",
            f"<b>{len(combo.legs)} jambes :</b>",
        ]
        for i, leg in enumerate(combo.legs, 1):
            lines.append(
                f"{i}. ⚽ <b>{e(leg.match_label)}</b> — {e(leg.league or 'Ligue inconnue')} "
                f"— 🕐 {self._fmt_ko(leg.kickoff_utc)}")
            lines.append(
                f"   🎯 {e(leg.selection)} @ <b>{leg.odds:.2f}</b>"
                + (f" ({e(leg.bookmaker)})" if leg.bookmaker else ""))
            consc = (f" | Conscience {leg.value_score:.0f}/100"
                     if leg.value_score else "")
            lines.append(
                f"   Modèle {leg.model_prob:.1%} | EV {self._pct(leg.ev)} | "
                f"Confiance {leg.confidence:.0%}{consc}")
        lines += ["",
                  "<i>Combiné à forte variance (cote ≥ 10) : uniquement des analyses "
                  "confirmées par la conscience et passées à l'audit. Mise plafonnée. "
                  "Jeu responsable — ceci est une analyse, pas un conseil financier.</i>"]
        return "\n".join(lines)

    def push_combo(self, now: Optional[datetime] = None) -> int:
        """Envoie le combiné du jour (1 seul par date locale, jamais forcé).
        Retourne 1 si un message a été envoyé, 0 sinon."""
        if not bool(self.cfg.get("schedule.push_recommendations", False)):
            return 0
        if not bool(self.cfg.get("combo.enabled", True)):
            return 0
        if not bool(self.cfg.get("combo.push_enabled", True)):
            return 0
        now = now or datetime.now(timezone.utc)
        day_key = f"combo:{now.astimezone(self.tz).date().isoformat()}"
        if self.db.sent(day_key, "COMBO"):
            return 0
        from .engine.combo import build_combo
        try:
            combo = build_combo(self.db, self.cfg, self.log, now=now)
        except Exception:
            self.log.exception("Combo : construction impossible")
            return 0
        if combo is None:
            return 0
        text = self.build_combo_message(combo)
        mid = self.send(text)
        if mid is None:
            return 0
        self.db.mark_sent(day_key, "COMBO", mid)
        self.log.info("Combo envoye : %d jambes, cote %.2f, proba %.1f%%, EV %+.1f%% (msg=%s)",
                      len(combo.legs), combo.odds, combo.model_prob * 100,
                      combo.ev * 100, mid)
        return 1

    def _labels_from_db(self, r) -> "tuple[str, str]":
        row = self.db.query("SELECT home, away, league_label FROM matches WHERE match_id=?",
                            (r["match_id"],))
        if not row:
            return "? - ?", ""
        d = dict(row[0])
        return f"{d['home']} - {d['away']}", d.get("league_label") or ""

    def _update_state(self, r) -> "tuple[Optional[bool], str]":
        """None -> ne pas envoyer ; (False, mk) -> alerte initiale ; (True, mk|UPD) -> maj."""
        mk = r["market_key"]
        sent_rows = self.db.query("SELECT market_key FROM sent_messages WHERE match_id=?",
                                  (r["match_id"],))
        keys = {x["market_key"] for x in sent_rows}
        if not keys:
            return False, mk
        if len(keys) >= 2 or f"{mk}|UPD" in keys:
            return None, mk
        return True, f"{mk}|UPD"

    def _update_justified(self, r) -> bool:
        """Mise a jour seulement si le pick a change ET EV >= ancienne EV + 0.02."""
        sent_keys = [x["market_key"] for x in
                     self.db.query("SELECT market_key FROM sent_messages WHERE match_id=?",
                                   (r["match_id"],))]
        sent_keys = [k.split("|")[0] for k in sent_keys]
        old_evs = [row["ev"] for row in self.db.query(
            "SELECT market_key, ev FROM recommendations WHERE match_id=?",
            (r["match_id"],)) if row["market_key"] in sent_keys and row["ev"] is not None]
        if not old_evs:
            return True
        return (r["ev"] or 0) >= max(old_evs) + 0.02
