# -*- coding: utf-8 -*-
"""Orchestrateur 24/7 : boucle asyncio + ThreadPoolExecutor pour les taches
bloquantes (reseau/DB). Points fixes (heure locale) :
- decouverte quotidienne a discover_cron (08:05) + historique fdata ;
- cycle d'analyse toutes les cycle_seconds (60 s) ;
- enregistrement des resultats a results_cron (23:45) ;
- push Telegram apres chaque cycle (anti-doublon en DB) ;
- poll des commandes Telegram + cycle force /once (le bot reste autonome).
Arret propre sur Ctrl+C / SIGTERM.
"""
import asyncio
import signal
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from zoneinfo import ZoneInfo

from .commands import Commands


class Scheduler:
    def __init__(self, cfg, pipeline, bot, log):
        self.cfg = cfg
        self.pipeline = pipeline
        self.bot = bot
        self.log = log
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
        self.cycle_seconds = float(cfg.get("schedule.cycle_seconds", 60))
        self.discover_cron = str(cfg.get("schedule.discover_cron", "08:05"))
        self.results_cron = str(cfg.get("schedule.results_cron", "23:45"))
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="footbot")
        self.commands = Commands(cfg, pipeline.db, bot, log)
        self._last_discover_day = None
        self._last_results_day = None
        self._last_digest_day = None
        self._stop = asyncio.Event()

    # ---------------- points fixes ----------------
    @staticmethod
    def _cron_minutes(spec: str) -> int:
        try:
            h, m = spec.split(":")[:2]
            return int(h) * 60 + int(m)
        except Exception:
            return 8 * 60 + 5

    def _now_local(self) -> datetime:
        return datetime.now(self.tz)

    # ---------------- boucle ----------------
    async def run(self):
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop.set)
            except NotImplementedError:
                pass  # Windows : KeyboardInterrupt suffit
        self.log.info("Demarrage scheduler (cycle=%.0fs, decouverte=%s, resultats=%s)",
                      self.cycle_seconds, self.discover_cron, self.results_cron)
        try:
            while not self._stop.is_set():
                started = asyncio.get_running_loop().time()
                try:
                    await self._tick(loop)
                except Exception:
                    self.log.exception("Cycle en erreur (le scheduler continue)")
                elapsed = asyncio.get_running_loop().time() - started
                wait = max(1.0, self.cycle_seconds - elapsed)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self.log.info("Scheduler arrete proprement.")

    def _stop_requested(self):
        return self._stop.is_set()

    async def _tick(self, loop):
        now_local = self._now_local()
        day = now_local.date()

        # commandes Telegram (poll court, non bloquant) + cycle force /once
        await loop.run_in_executor(self._pool, self._safe, "commandes", self.commands.poll)
        if self.pipeline.db.kv_get("force_cycle"):
            self.pipeline.db.kv_set("force_cycle", None)
            await loop.run_in_executor(self._pool, self._safe, "cycle-force",
                                       self.pipeline.run_cycle)
            # reponse differee a /chasse : top values apres le cycle force
            await loop.run_in_executor(self._pool, self._safe, "chasse-reponse",
                                       self._deliver_value_hunt)

        # decouverte quotidienne (au premier cycle apres discover_cron)
        disc_min = self._cron_minutes(self.discover_cron)
        if (now_local.hour * 60 + now_local.minute) >= disc_min and self._last_discover_day != day:
            self._last_discover_day = day
            await loop.run_in_executor(self._pool, self._safe, "decouverte",
                                       self.pipeline.run_cycle)
        else:
            await loop.run_in_executor(self._pool, self._safe_cycle)

        # resultats quotidiens
        res_min = self._cron_minutes(self.results_cron)
        if (now_local.hour * 60 + now_local.minute) >= res_min and self._last_results_day != day:
            self._last_results_day = day
            await loop.run_in_executor(self._pool, self._safe, "resultats",
                                       self.pipeline.results_update)

        # digest quotidien des values fortes (chasse aux values, jamais de repos)
        vh = getattr(self.pipeline, "valuehunt", None)
        if vh is not None:
            dg_min = self._cron_minutes(str(self.cfg.get("value.digest_cron", "11:30")))
            if (now_local.hour * 60 + now_local.minute) >= dg_min and \
                    self._last_digest_day != day:
                self._last_digest_day = day
                await loop.run_in_executor(self._pool, self._safe, "digest-value",
                                           vh.maybe_digest, self.bot)

        # push (rapide, mais isole quand meme)
        await loop.run_in_executor(self._pool, self._safe, "push", self.bot.push_pending)
        # combiné du jour (cote >= 10, gates stricts, 1 seul par date locale)
        await loop.run_in_executor(self._pool, self._safe, "push-combo", self.bot.push_combo)

    def _safe(self, label, fn, *a, **kw):
        try:
            out = fn(*a, **kw)
            if isinstance(out, dict):
                self.log.info("[%s] %s", label, out)
                if "cycle_at" in out:
                    # dernier resume de cycle en kv : sert a /status Telegram
                    self.pipeline.db.kv_set("last_cycle_summary", out)
            return out
        except Exception:
            self.log.exception("[%s] echec", label)
            return None

    def _safe_cycle(self):
        return self._safe("cycle", self.pipeline.run_cycle)

    def _deliver_value_hunt(self):
        """Repond a /chasse : envoie le top values au chat demandeur puis purge."""
        req = self.pipeline.db.kv_get("value_hunt_request")
        if not req:
            return None
        self.pipeline.db.kv_set("value_hunt_request", None)
        chat = (req or {}).get("chat_id")
        vh = getattr(self.pipeline, "valuehunt", None)
        if not chat or vh is None:
            return None
        try:
            self.bot.send(vh.digest_text(), parse_mode=None, chat_id=chat)
        except Exception:
            self.log.exception("Envoi de la chasse impossible")
            return None
        return {"chasse": "livree", "chat_id": chat}
