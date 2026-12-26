#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FootBot — point d'entree CLI.

Commandes :
  run                      boucle autonome 24/7 (decouverte -> collecte -> analyse -> push)
  once                     un cycle unique (decouverte si besoin + collecte + analyse + push)
  ci-once                  cycle unique pour GitHub Actions (envoi reel, config via env)
  discover                 force la decouverte des matchs du jour et affiche le recap
  setup-chat               resout le chat_id Telegram (apres un /start envoye au bot)
  telegram-test            envoie un message de test Telegram
  verify                   verifie la disponibilite des sources + Telegram
  backfill                 backfill profond : ratings ClubElo + xG Understat/FBref
                           (fusion NON destructive dans l'historique)

Options globales : --config <chemin>, --dry-run (aucun envoi reel, journalisation seule).
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from footbot.config import Config           # noqa: E402
from footbot.db import DB                   # noqa: E402
from footbot.http_client import Fetcher     # noqa: E402
from footbot.log import setup_logging       # noqa: E402
from footbot.pipeline import Pipeline       # noqa: E402
from footbot.sources import SourceRouter, build_sources  # noqa: E402
from footbot.telegram import TelegramBot    # noqa: E402


def build_app(cfg: Config, log, dry_run: bool = False):
    db = DB(cfg.get("database_path"))
    adapters = build_sources(cfg, lambda name: Fetcher(cfg, db, log, source_name=name), db, log)
    router = SourceRouter(adapters, log)
    pipeline = Pipeline(cfg, db, log, router, dry_run=dry_run)
    bot = TelegramBot(cfg, db, log, dry_run=dry_run)
    return db, router, pipeline, bot


def cmd_run(cfg, log, args):
    from footbot.scheduler import Scheduler
    _, _, pipeline, bot = build_app(cfg, log, dry_run=args.dry_run)
    sched = Scheduler(cfg, pipeline, bot, log)
    try:
        asyncio.run(sched.run())
    except KeyboardInterrupt:
        log.info("Arret demande (Ctrl+C).")


def cmd_once(cfg, log, args):
    _, _, pipeline, bot = build_app(cfg, log, dry_run=args.dry_run)
    summary = pipeline.run_cycle()
    pushed = bot.push_pending()
    summary["pushed"] = pushed
    summary["combo"] = bot.push_combo()
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))


def cmd_ci_once(cfg, log, args):
    """Cycle unique pour GitHub Actions : config via variables d'environnement
    (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, FOOTBOT_DB), envoi Telegram reel.
    Repond aussi aux commandes Telegram en attente : le bot reste joignable h24
    meme quand le PC local est eteint (reponse au prochain passage, <= 30 min)."""
    from footbot.commands import Commands
    from footbot.models import parse_iso_utc
    _, _, pipeline, bot = build_app(cfg, log, dry_run=False)
    # Mode simulation (tests) : FOOTBOT_SIMULATE_NOW=2026-12-26T09:00:00Z fait
    # tourner le cycle comme si l'on etait a cette date (decouverte du jour,
    # fenetre collecte/analyse, push des recommandations). Envoi Telegram reel.
    sim_now = parse_iso_utc(os.environ.get("FOOTBOT_SIMULATE_NOW"))
    if sim_now is not None:
        log.warning("SIMULATION date : cycle joue au %s (envoi Telegram reel)",
                    sim_now.isoformat())
    try:
        n_cmd = Commands(cfg, pipeline.db, bot, log).poll()
        if n_cmd:
            log.info("Commandes Telegram traitees (CI) : %d", n_cmd)
    except Exception:
        log.exception("Poll commandes Telegram echoue (le cycle continue)")
    summary = pipeline.run_cycle(now=sim_now)
    pipeline.db.kv_set("force_cycle", None)  # un cycle CI est deja complet
    # reponse a /chasse si demandee entre deux passages (PC eteint)
    req = pipeline.db.kv_get("value_hunt_request")
    if req:
        pipeline.db.kv_set("value_hunt_request", None)
        chat = (req or {}).get("chat_id")
        if chat:
            try:
                from footbot.agents.valuehunt import ValueHunt
                bot.send(ValueHunt(cfg, pipeline.db, log).digest_text(),
                         parse_mode=None, chat_id=chat)
                summary["chasse"] = "livree"
            except Exception:
                log.exception("Envoi de la chasse (CI) impossible")
    # digest quotidien des values : en CI le scheduler ne tourne pas.
    # Saute en mode simulation : il ne doit pas consommer le marqueur du jour.
    vh = getattr(pipeline, "valuehunt", None)
    if vh is not None and sim_now is None:
        try:
            vh.maybe_digest(bot)
        except Exception:
            log.exception("Digest value impossible (CI)")
    summary["pushed"] = bot.push_pending(now=sim_now)
    summary["combo"] = bot.push_combo(now=sim_now)
    if sim_now is not None:
        summary["simulate_now"] = sim_now.isoformat()
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))


def cmd_discover(cfg, log, args):
    _, _, pipeline, _ = build_app(cfg, log, dry_run=args.dry_run)
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
    today = datetime.now(tz).date()
    summary = pipeline.discover(today)
    rows = pipeline.db.matches_in_window(
        "2000-01-01T00:00:00+00:00", f"{today.isoformat()}T23:59:59+23:59")
    print(json.dumps({"resume": summary,
                      "matchs": [f"{r['kickoff_utc']} | {r['home']} - {r['away']} "
                                 f"[{r['league']}] arbitre={r['referee']}" for r in rows[:120]]},
                     ensure_ascii=False, indent=1))


def cmd_setup_chat(cfg, log, args):
    _, _, _, bot = build_app(cfg, log, dry_run=False)
    me = bot.get_me()
    if not me:
        print("ERREUR : token Telegram invalide ou reseau bloque.")
        sys.exit(2)
    print(f"Bot OK : @{(me.get('result') or {}).get('username')}")
    print("Envoyez /start au bot dans Telegram (ou ajoutez-le a un groupe), "
          "puis relancez cette commande.")
    cid = bot.chat_id()
    if cid:
        print(f"chat_id resolu et persiste : {cid}")
    else:
        print("Aucun chat_id trouve : envoyez /start au bot puis relancez.")
        sys.exit(3)


def cmd_telegram_test(cfg, log, args):
    _, _, _, bot = build_app(cfg, log, dry_run=args.dry_run)
    mid = bot.send("✅ FootBot en ligne — test de connexion reussi.")
    print("Envoye (message_id=%s)" % mid if mid else "Echec d'envoi (voir logs).")


def cmd_verify(cfg, log, args):
    db, router, _, bot = build_app(cfg, log, dry_run=True)
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(cfg.get("timezone", "Europe/Paris"))
    today = datetime.now(tz).date()
    report = {"sources": {}, "telegram": {}}
    for ad in router.adapters:
        try:
            out = ad.fetch_day_matches(today)
            report["sources"][ad.name] = {"matchs_du_jour": len(out), "actif": ad.healthy()}
        except Exception as e:
            report["sources"][ad.name] = {"erreur": repr(e)[:200]}
    me = bot.get_me()
    report["telegram"] = {"ok": bool(me), "bot": (me or {}).get("result", {}).get("username")}
    print(json.dumps(report, ensure_ascii=False, indent=1))


def cmd_backfill(cfg, log, args):
    """Backfill des donnees profondes sans attendre le cycle quotidien :
    ratings ClubElo (base Elo externe) + historiques xG Understat/FBref,
    fusionnes NON destructivement dans team_stats (les corners/tirs ESPN
    restent, le xG s'ajoute)."""
    _, router, pipeline, _ = build_app(cfg, log, dry_run=args.dry_run)
    from datetime import datetime, timezone
    summary = {}

    def by_name(n):
        return next((a for a in router.adapters if a.name == n), None)

    ce = by_name("clubelo")
    if ce is not None:
        try:
            summary["clubelo_clubs"] = ce.refresh_ratings() or 0
        except Exception as e:
            summary["clubelo_clubs"] = f"erreur {e!r}"[:150]
    for name in ("understat", "fbref"):
        ad = by_name(name)
        if ad is None:
            continue
        try:
            hist = ad.collect_history(datetime.now(timezone.utc).date()) or {}
            n = 0
            for tnorm, rows in hist.items():
                if rows:
                    n += pipeline.db.merge_team_stats(tnorm, rows)
            summary[f"xg_rows_{name}"] = n
        except Exception as e:
            summary[f"xg_rows_{name}"] = f"erreur {e!r}"[:150]
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="FootBot — analyse & recommandation football")
    ap.add_argument("--config", default=None, help="chemin config.json")
    ap.add_argument("--dry-run", action="store_true",
                    help="aucun envoi Telegram reel (journalisation seule)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="boucle 24/7")
    sub.add_parser("once", help="cycle unique")
    sub.add_parser("ci-once", help="cycle unique pour GitHub Actions")
    sub.add_parser("discover", help="decouverte du jour")
    sub.add_parser("setup-chat", help="resolution chat_id Telegram")
    sub.add_parser("telegram-test", help="message de test")
    sub.add_parser("verify", help="verif sources + telegram")
    sub.add_parser("backfill", help="backfill ClubElo + xG (Understat/FBref)")
    args = ap.parse_args()

    cfg = Config(args.config)
    log = setup_logging(cfg.get("log_path"), cfg.get("log_level", "INFO"))
    table = {"run": cmd_run, "once": cmd_once, "ci-once": cmd_ci_once,
             "discover": cmd_discover,
             "setup-chat": cmd_setup_chat, "telegram-test": cmd_telegram_test,
             "verify": cmd_verify, "backfill": cmd_backfill}
    table[args.cmd](cfg, log, args)


if __name__ == "__main__":
    main()
