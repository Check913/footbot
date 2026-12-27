# -*- coding: utf-8 -*-
"""Configuration : fusion defaults + config.json + variables d'environnement."""
import copy
import json
import os

DEFAULTS = {
    "timezone": "Europe/Paris",
    "database_path": "data/footbot.sqlite3",
    "log_path": "logs/footbot.log",
    "log_level": "INFO",
    "telegram": {
        "bot_token": "",  # secret : uniquement via config.json (non versionne) ou env TELEGRAM_BOT_TOKEN
        "chat_id": None,          # None -> auto-decouverte via getUpdates (/start du user)
        "parse_mode": "HTML",
        "min_interval_s": 3.0,    # < 20 msgs/min (limite Telegram 30/min)
    },
    "http": {
        "timeout_s": 25,
        "retries": 4,
        "backoff_base_s": 1.8,
        "per_host_min_interval_s": 2.2,
        "respect_robots": True,
        "ttl": {                   # duree de cache par type de requete (secondes)
            "fdata_fixtures": 6 * 3600,
            "fdata_season": 24 * 3600,
            "espn_scoreboard": 20 * 60,
            "espn_sched": 12 * 3600,
            "espn_injuries": 6 * 3600,
            "espn_standings": 24 * 3600,
            "sofa_events": 20 * 60,
            "sofa_lineups": 15 * 60,
            "sofa_missing": 60 * 60,
            "sofa_stats": 30 * 24 * 3600,
            "sofa_event": 30 * 60,
            "tm_absences": 12 * 3600,
            "clubelo": 6 * 3600,
            "understat_league": 12 * 3600,
            "ol_events": 12 * 3600,
            "ol_event": 30 * 60,
            "tsdb_day": 30 * 60,
            "fbref_sched": 12 * 3600,
            "news_rss": 15 * 60,
            "pin_leagues": 6 * 3600,
            "pin_matchups": 10 * 60,
            "pin_markets": 5 * 60,
            "betclic_page": 10 * 60,
            "meteo_geo": 30 * 24 * 3600,   # geocodage ville du stade (quasi statique)
            "meteo_forecast": 3 * 3600,     # prevision horaire : re-lecture 3 h
            "generic": 30 * 60,
        },
    },
    "sources": {
        "fdata": {
            "enabled": True,
            "divisions": ["E0", "E1", "D1", "I1", "SP1", "F1", "B1", "N1", "P1", "T1", "G1"],
            "history_seasons": ["2627", "2526"],
        },
        "espn": {
            "enabled": True,
            "slugs": ["eng.1", "eng.2", "esp.1", "ita.1", "ger.1", "fra.1",
                      "ned.1", "por.1", "tur.1", "sco.1", "bel.1", "bra.1", "arg.1",
                      "usa.1", "mex.1", "uefa.champions", "uefa.europa", "uefa.europa.conf"],
        },
        "sofascore": {"enabled": True, "priority": 20},
        "transfermarkt": {"enabled": False},
        # --- nouvelles plateformes (croisement multi-sources) ---
        "clubelo": {
            "enabled": True,
            "timeout_s": 12,      # api.clubelo.com : lent mais petit CSV
            "retries": 2,
            "min_interval_s": 4.0,
        },
        "understat": {
            "enabled": True,
            # codes exacts attendus par understat.com/league/<code>/<saison>
            "leagues": ["EPL", "La_liga", "Bundesliga", "Serie_A", "Ligue_1"],
            "timeout_s": 25,
            "retries": 3,
        },
        "openligadb": {
            "enabled": True,
            "leagues": ["bl1", "bl2", "bl3"],
            "timeout_s": 15,
        },
        "thesportsdb": {
            "enabled": True,
            "timeout_s": 15,
            # whitelist des championnats : evite d'ingerer des centaines de
            # matchs hors-ligues inutilisables. "": toutes les ligues.
            "leagues": [
                "English Premier League", "Spanish La Liga", "Italian Serie A",
                "German Bundesliga", "French Ligue 1", "UEFA Champions League",
                "UEFA Europa League", "UEFA Europa Conference League",
                "Dutch Eredivisie", "Portuguese Primeira Liga",
                "Turkish Super Lig", "Scottish Premiership",
                "Belgian First Division A", "Brazilian Serie A",
                "Argentinian Primera Division", "American Major League Soccer",
                "Mexican Primera League",
            ],
        },
        "fbref": {
            "enabled": True,
            "comps": ["9", "12", "20", "11", "13"],   # EPL, LaLiga, BUN, SerieA, L1
            "timeout_s": 25,
            "retries": 3,
        },
        # --- veille presse (RSS/Atom syndiques, robots.txt respecte) ---
        "news": {
            "enabled": True,
            "feeds": [
                {"name": "bbc_sport", "url": "https://feeds.bbci.co.uk/sport/football/rss.xml"},
                {"name": "guardian", "url": "https://www.theguardian.com/football/rss"},
                {"name": "espn_soccer", "url": "https://www.espn.com/espn/rss/soccer/news"},
                {"name": "skysports", "url": "https://www.skysports.com/rss/12040"},
            ],
            "max_items": 6,        # titres retenus par equipe
            "max_age_days": 10,    # fraicheur maximale d'un titre
            "timeout_s": 15,
            "min_interval_s": 1.0,
        },
        # --- Pinnacle (API guest publique) : cotes reelles multi-marches ---
        # 1X2 + TOTAL (toutes lignes, quarts inclus) + AH (toutes lignes) +
        # totaux equipe 0.5-3.5 + CORNERS (total corners) + BTTS.
        "pinnacle": {
            "enabled": True,
            "api_key": "",            # vide -> cle publique "guest" du front Pinnacle
            "timeout_s": 20,
            "min_interval_s": 0.6,     # API JSON rapide (pas du scraping HTML)
        },
        # --- Betclic (page publique football, JSON SSR ng-state) : 1X2 ---
        # La page lissee n'expose que le 1X2 ; aucun autre marche n'est invente.
        "betclic": {
            "enabled": True,
            "timeout_s": 20,
            "min_interval_s": 3.0,     # page HTML (scraping) : cadence douce
        },
        # --- meteo Open-Meteo (API JSON publique, sans cle) ---
        # Pluie/vent/temperature au stade, a l'heure EXACTE du coup d'envoi.
        # API de donnees (appel respect_robots=False comme ESPN/Pinnacle).
        "weather": {
            "enabled": True,
            "timeout_s": 15,
            "min_interval_s": 1.0,
        },
    },
    "analysis": {
        "min_edge": 0.04,            # avantage min model_prob - implied
        "min_ev": 0.03,              # EV min (p*odds - 1)
        "min_completeness": 0.55,    # gate NO-BET si donnees trop lacunaires
        "min_history_matches": 6,    # par equipe
        "xg_weight": 0.65,           # blend xG / buts reels
        "rho_dixon_coles": -0.05,
        "home_adv_factor": 1.15,     # si pas de splits domicile/exterieur fiables
        "kelly_fraction": 0.25,
        "max_stake_units": 2.0,
        "max_matches_analyzed_per_cycle": 80,
        "max_collect_requests_per_cycle": 400,
        "max_history_requests_per_cycle": 30,   # schedules ESPN par equipe/cycle
        "referee_weight": 0.55,      # poids arbitre dans la moyenne cartons
        "elo_weight": 0.40,          # blend profils-ligue / Elo interne
        "elo_k": 24.0,
        "elo_hfa": 65.0,
        "elo_min_games": 3,          # nb de matchs mini pour utiliser l'Elo
        "external_elo_weight": 0.35, # poids de l'Elo ClubElo dans la suprematie
        "max_xg_requests_per_cycle": 12,  # backfill Understat/FBref par cycle
        "max_weather_requests_per_cycle": 40,  # meteo par match (1 geocode + 1 prevision)
        # meteo : info toujours recuperee/affichee (preuve "weather"), mais le facteur
        # pluie/vent/froid N'EST PLUS APPLIQUE aux lambdas par defaut.
        # Backtest tools/weather_backtest.py (2 saisons x 11 divisions, 6816 matchs) :
        # buts/match neutres 2.7375 vs ajustes 2.6972, diff -0.0402 IC95 [-0.1678, +0.0803]
        # (NS) ; Over 2.5 52.16 % vs 52.40 % (diff +0.0024, IC traverse 0) ; facteur < 1
        # sur 10.1 % des matchs, facteur moyen 0.9985 ; correlations precip/vent/temp ~ 0.
        "weather_adjust": False,         # appliquer le facteur meteo aux lambdas (off : non soutenu)
        "drift_bonus_max": 0.04,     # ajustement de confiance borne par le drift
        "drift_min_points": 6,       # nb de points de cote pour croire au drift
        "drift_suspect_change": 0.15,  # cotes s'allongeant de 15%+ -> marche suspect
        # ancrage marché : shrinkage de la proba modele vers le consensus fair (de-vig)
        "anchor_enabled": True,
        "sharp_books": ["pinnacle"],    # books de reference (no-vig), par priorite
        "sharp_anchor_weight": 0.35,    # poids de l'ancre Pinnacle no-vig (prioritaire)
        "market_anchor_weight": 0.25,   # repli : 0 = modele seul ; 1 = marche seul
        "market_anchor_min_books": 1,   # nb mini de books complets pour un consensus
        "devig_method": "power",        # proportional | power | shin
        # décroissance temporelle des profils d'equipe (0 = tous les matchs pesent pareil)
        "form_half_life_days": 0.0,    # 180-240 recommandé (la forme récente pèse plus)
        "max_edge_plausible": 0.20,
        "max_prob_plausible": 0.85,
    },
    "calibration": {
        "alpha": 12.0,               # a priori Beta (pseudo-observations)
        "min_n": 4,                  # nb d'observations min avant reajustement
    },
    "agents": {
        "enabled": True,             # equipe multi-agents + conscience
        "context_requests_per_cycle": 40,  # budget requetes scraping contexte/cycle
    },
    "value": {
        "vstrong_edge": 0.07,        # edge min pour badge VALUE FORTE
        "vstrong_score": 65,         # value_score min pour badge VALUE FORTE
        "digest_enabled": True,      # digest quotidien Telegram : envoie chaque jour le resultat des analyses (values, conscience, agents)
        "digest_cron": "11:30",      # heure locale d'envoi du digest
        "digest_top": 6,             # nb de values dans le digest
        "focus_top": 5,              # nb de matchs prioritaires dans la collecte
    },
    # --- combiné « sûr » cote cible >= 10 (gates stricts, refus si non conforme) ---
    "combo": {
        "enabled": True,
        "min_odds": 10.0,            # cote minimale du combiné
        "max_odds": 60.0,            # au-dela : tension excessive, on refuse
        "min_legs": 2,
        "max_legs": 4,
        "top_n_legs": 12,            # pool max de jambes examinées (recherche bornée)
        "require_strong": True,      # jambes = VALUE FORTE (conscience CONFIRM)
        "min_conscience_score": 60.0,
        "min_leg_ev": 0.06,
        "min_leg_edge": 0.05,
        "max_leg_edge": 0.20,
        "min_leg_prob": 0.30,
        "max_leg_prob": 0.85,
        "min_leg_odds": 1.30,
        "max_leg_odds": 3.50,
        "min_leg_confidence": 0.70,
        "min_ev": 0.05,              # EV conjointe minimale
        "max_ev": 0.80,              # EV conjointe > 80% = surconfiance, on refuse
        "min_prob": 0.08,            # proba conjointe minimale (≥ 8%)
        "min_kickoff_hours": 1.0,    # pas de jambe qui commence dans < 1h
        "window_hours": 36.0,        # jambes dans les 36h
        "kelly_fraction": 0.10,
        "max_stake_units": 0.5,
        "push_enabled": True,        # envoi Telegram du combiné du jour
    },
    # --- integrite : detection de matchs suspects (score 0..100, additif) ---
    # "lire entre les cotes" : signaux observables uniquement, jamais d'accusation.
    "integrity": {
        "enabled": True,
        "block_score": 60.0,         # >= : match ecarte (aucune reco, aucun combine)
        "warn_score": 35.0,          # >= : avertissement dans les risques de la reco
        "watch_leagues": [
            "u17", "u18", "u19", "u20", "u21", "u23", "youth", "juniors",
            "reserve", "reserves", "friendly", "friendlies", "amical", "amicaux",
            "women", "feminin", "féminin", "femenino", "femminile",
            "liga 3", "serie d", "regionalliga", "oberliga", "eccellenza",
            "tercera", "preferente", "primera rfef", "primera federacion",
            "national league", "ii liga", "iii liga", "vysshaya", "pershaya",
            "k league 2", "j3 league", "usl league", "nisa",
        ],
        "w_league": 25.0,           # championnat a risque (jeunes/reserves/obscur)
        "w_thin": 15.0,             # marche mince (pas de book sharp ou couverture < 3)
        "w_margin": 10.0,           # marge 1X2 du book sharp anormale
        "margin_max": 0.09,
        "w_divergence": 20.0,       # desaccord inter-books 1X2
        "divergence_pts": 0.04,
        "w_bad_odds": 20.0,         # cotes hors bornes (<=1.01, >=1000, NaN)
        "w_fav_drift": 30.0,        # cote du favori qui s'allonge (argent contre)
        "fav_drift_min": 0.08,
        "fav_min_points": 2,
        "w_steam": 20.0,            # proba fair consensus qui se retourne
        "steam_pts": 0.04,
    },
    "falsifier": {
        "max_quote_age_h": 48,       # cote plus vieille que X h -> non fiable
        "outlier_dev": 0.30,         # best-quote eloignee de la mediane de 30%+
        "thin_history": 8,           # moins de X matchs d'historique -> donnees fines
        "drift_against": 0.12,       # cote s'elonge de 12%+ contre notre pick
        "calib_min_n": 8,            # calibration : n observations mini
        "calib_bad_gap": 0.06,       # frequence reelle < p - 6 pts -> surconfiance
        "low_completeness": 0.65,    # donnees trop lacunaires
        "heavy_absences": 4,         # absences lourdes cote pick
        "stale_form_days": 21,       # forme plus ancienne que X jours
        "max_margin": 0.12,          # marge bookmaker anormalement large
    },
    # --- meteo : ajustement BORNE des attentes de buts (facteur <= 1.0) ---
    # Pluie/vent/temperatures extremes reduisent legerement le total de buts.
    # Heuristique backtestee (tools/weather_backtest.py, 6816 matchs) : aucun effet
    # detectable -> analysis.weather_adjust=False par defaut ; ces poids ne servent
    # qu'a titre informatif (facteur affiche) ou si on reactive l'ajustement.
    "weather": {
        "rain_soft_mm": 0.5,        # debut de l'effet pluie (mm/h)
        "rain_heavy_mm": 4.0,       # pluie forte -> poids max
        "w_rain_max": 0.06,         # -6 % sur les lambdas au plus fort de la pluie
        "wind_soft_kmh": 25.0,      # debut de l'effet vent (km/h)
        "wind_strong_kmh": 50.0,    # vent fort -> poids max
        "w_wind_max": 0.06,         # -6 % au plus fort du vent
        "cold_c": -3.0,             # debut de l'effet froid (C)
        "heat_c": 32.0,             # debut de l'effet chaleur (C)
        "w_temp_max": 0.03,         # -3 % aux temperatures extremes
        "max_total_drop": 0.15,     # plafond global du facteur (-15 %)
    },
    "absences": {
        "w_missing": 0.030,          # cout par indisponible serieux (-3% attaque)
        "w_relief": 0.015,           # soulagement pour l'adversaire (+1.5%)
    },
    "schedule": {
        "discover_cron": "08:05",    # heure locale : decouverte des matchs du jour
        "cycle_seconds": 60,
        "analyze_window_hours": 30,  # on analyse les matchs a < 30h
        "send_window_hours": 12,     # envoi si KO dans < 12h
        "lineups_window_hours": 6,   # rafraichissement compos/absences dans les 6h
        "news_window_hours": 48,     # revue de presse des matchs a < 48h
        "results_cron": "23:45",
        # MODE ACTIF (depuis le 24/12/2026) : les recommandations issues de
        # l'analyse sont poussees sur Telegram (et le digest quotidien envoie
        # le resultat des analyses). Rappel de transparence : la mesure
        # walk-forward (11 divisions, 4 054 paris) reste negative (ROI -9.2%,
        # CLV -1.8%, pas d'edge confirme) -> les mises restent indicatives.
        # Repasser a false pour revenir en mode veille (aucun envoi de pari).
        "push_recommendations": True,
    },
    "limits": {
        "respect_robots": True,
        "user_agent_contact": "",    # optionnel : "bot-contact@mondomaine.tld"
    },
}


def _deep_merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _get(d: dict, path: str, default=None):
    cur = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


class Config:
    """Acces type cfg.get("analysis.min_ev", 0.03) avec fusion defaults/fichier/env."""

    def __init__(self, path: str = None):
        data = {}
        path = path or os.environ.get("FOOTBOT_CONFIG")
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        elif os.path.exists("config.json"):
            with open("config.json", "r", encoding="utf-8") as f:
                data = json.load(f)
        self._d = _deep_merge(DEFAULTS, data)
        # Overrides environnement
        # precedence : env > config.json > DEFAULTS (utile en CI GitHub Actions)
        if os.environ.get("TELEGRAM_BOT_TOKEN"):
            self._d["telegram"]["bot_token"] = os.environ["TELEGRAM_BOT_TOKEN"]
        chat_env = os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("FOOTBOT_CHAT_ID")
        if chat_env:
            try:
                self._d["telegram"]["chat_id"] = int(chat_env)
            except ValueError:
                self._d["telegram"]["chat_id"] = chat_env
        if os.environ.get("FOOTBOT_DB"):
            self._d["database_path"] = os.environ["FOOTBOT_DB"]
        if os.environ.get("FOOTBOT_LOG"):
            self._d["log_path"] = os.environ["FOOTBOT_LOG"]

    def get(self, path: str, default=None):
        return _get(self._d, path, default)

    @property
    def raw(self) -> dict:
        return self._d
