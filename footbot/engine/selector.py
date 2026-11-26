# -*- coding: utf-8 -*-
"""Sélecteur multi-marchés : évalue chaque marché coté contre le modèle,
compare tous les scénarios, retient la MEILLEURE option (EV max) ou refuse
(NO-BET) si les preuves sont trop lacunaires. Aucun pari forcé."""
from typing import Dict, List, Optional, Tuple

from ..models import Analysis, MarketEval, Quote

OUTCOME_KEYS = {"1X2": ("HOME", "DRAW", "AWAY"),
                "TOTAL": ("OVER", "UNDER"),
                "BTTS": ("YES", "NO"),
                "AH": ("HOME", "AWAY"),
                "TEAM_TOTAL_HOME": ("OVER", "UNDER"),
                "TEAM_TOTAL_AWAY": ("OVER", "UNDER"),
                "CORNERS": ("OVER", "UNDER"),
                "CARDS_Y": ("OVER", "UNDER"),
                "SHOTS": ("OVER", "UNDER"),
                "SHOTS_OT": ("OVER", "UNDER")}


def _model_prob(probs: Dict, market_key: str, line: Optional[float],
                outcome: str) -> Optional[float]:
    try:
        if market_key == "1X2":
            return probs["1X2"][outcome]
        if market_key == "BTTS":
            return probs["BTTS"][outcome]
        if market_key == "TOTAL":
            return probs["TOTAL"][round(line, 2)][outcome]
        if market_key in ("TEAM_TOTAL_HOME", "TEAM_TOTAL_AWAY"):
            tab = probs[market_key][round(line, 2)]
            return tab[outcome]
        if market_key == "AH":
            node = probs["AH"].get(round(line, 2)) or probs["AH"].get(line)
            if not node:
                return None
            return node[outcome]["WIN"] + 0.5 * node[outcome]["PUSH"]
        if market_key in ("CORNERS", "CARDS_Y", "SHOTS", "SHOTS_OT"):
            return None  # rempli par PropsModel (hors matrice buts)
    except (KeyError, TypeError):
        return None
    return None


def _label(match, market_key: str, line: Optional[float], outcome: str) -> str:
    h, a = match.home, match.away
    if market_key == "1X2":
        return {"HOME": f"Victoire {h}", "DRAW": "Match nul", "AWAY": f"Victoire {a}"}[outcome]
    if market_key == "TOTAL":
        return (f"Plus de {line} buts" if outcome == "OVER" else f"Moins de {line} buts")
    if market_key == "BTTS":
        return "Les deux équipes marquent : Oui" if outcome == "YES" else "Les deux équipes marquent : Non"
    if market_key == "AH":
        side = h if outcome == "HOME" else a
        sgn = "+" if (line or 0) >= 0 else ""
        return f"{side} handicap asiatique {sgn}{line}"
    if market_key == "TEAM_TOTAL_HOME":
        return f"{h} marque plus de {line}" if outcome == "OVER" else f"{h} marque moins de {line}"
    if market_key == "TEAM_TOTAL_AWAY":
        return f"{a} marque plus de {line}" if outcome == "OVER" else f"{a} marque moins de {line}"
    if market_key == "CORNERS":
        return f"Plus de {line} corners" if outcome == "OVER" else f"Moins de {line} corners"
    if market_key == "CARDS_Y":
        return f"Plus de {line} cartons jaunes" if outcome == "OVER" else f"Moins de {line} cartons jaunes"
    if market_key in ("SHOTS", "SHOTS_OT"):
        name = "tirs" if market_key == "SHOTS" else "tirs cadrés"
        return f"Plus de {line} {name}" if outcome == "OVER" else f"Moins de {line} {name}"
    return f"{market_key}:{outcome}"


def _props_prob(props_model, market_key: str, line: Optional[float], outcome: str) -> Optional[float]:
    try:
        if market_key == "CORNERS":
            d = p_over_dist = props_model.corners_dist()
        elif market_key == "CARDS_Y":
            d = props_model.yellows_dist()
        elif market_key == "SHOTS":
            d = props_model.shots_dist()
        elif market_key == "SHOTS_OT":
            d = props_model.sot_dist()
        else:
            return None
        from .props import p_over
        return p_over(d, line)[outcome]
    except Exception:
        return None


def select_best(match, matrix, probs: Dict, props_model, best_quotes: Dict,
                cfg, completeness: float, risks: List[str],
                missing: List[str], evidence: List,
                n_history_home: int, n_history_away: int) -> Tuple[Analysis, Optional["Recommendation"]]:
    """Construit l'analyse complete puis la meilleure recommandation validee."""
    from ..models import Recommendation
    min_ev = float(cfg.get("analysis.min_ev", 0.03))
    min_edge = float(cfg.get("analysis.min_edge", 0.04))
    min_comp = float(cfg.get("analysis.min_completeness", 0.55))
    min_hist = int(cfg.get("analysis.min_history_matches", 6))
    kelly_fraction = float(cfg.get("analysis.kelly_fraction", 0.25))
    max_stake = float(cfg.get("analysis.max_stake_units", 2.0))
    # Garde-fous de plausibilite : sur les marches principaux du football, un edge
    # sustained > ~20% ou une proba modele > 90% contre un marche qui n'y croit pas
    # signifient presque toujours un biais du modele (calibration inter-ligues,
    # donnees lacunaires), pas de la valeur gratuite. On refuse ces paris.
    max_edge_plausible = float(cfg.get("analysis.max_edge_plausible", 0.20))
    max_prob_plausible = float(cfg.get("analysis.max_prob_plausible", 0.90))

    analysis = Analysis(match_id=match.match_id)
    analysis.completeness = completeness
    analysis.missing = list(missing)
    analysis.risks = list(risks)
    analysis.evidence = list(evidence)

    evaluations: List[MarketEval] = []
    for (mkey, line, outcome), row in sorted(best_quotes.items()):
        p = _model_prob(probs, mkey, line, outcome)
        if p is None:
            p = _props_prob(props_model, mkey, line, outcome)
        if p is None:
            continue
        odds = float(row["odds"])
        ev = p * odds - 1.0
        edge = p - 1.0 / odds
        evaluations.append(MarketEval(
            market_key=mkey, line=line, selection=_label(match, mkey, line, outcome),
            model_prob=p, fair_odds=(1.0 / p) if p > 0 else float("inf"),
            best_quote=Quote(match.match_id, mkey, line, outcome, odds,
                             row.get("bookmaker", "?"), row.get("source", "?")),
            ev=ev, edge=edge, playable=True))

    # Marchés modélisés sans cote repérée (info) : meilleurs candidats du modèle
    unquoted: List[MarketEval] = []
    DEFAULT_LINES = {"TOTAL": [2.5], "CORNERS": [8.5], "CARDS_Y": [3.5],
                     "SHOTS": [9.5], "SHOTS_OT": [4.5],
                     "TEAM_TOTAL_HOME": [0.5, 1.5], "TEAM_TOTAL_AWAY": [0.5, 1.5],
                     "AH": [-0.25, 0.0, 0.25, 0.5]}
    if completeness >= min_comp:
        for mkey, outcomes in OUTCOME_KEYS.items():
            if mkey in ("1X2", "BTTS"):
                lines = [None]
            else:
                quoted_lines = sorted({round(l, 2) for (k, l, o) in best_quotes if k == mkey})
                lines = quoted_lines or DEFAULT_LINES.get(mkey, [])
            for line in lines:
                for outcome in outcomes:
                    if any(e.market_key == mkey and e.line == line and
                           e.selection == _label(match, mkey, line, outcome)
                           for e in evaluations):
                        continue
                    p = _model_prob(probs, mkey, line, outcome) or \
                        _props_prob(props_model, mkey, line, outcome)
                    if p is None:
                        continue
                    unquoted.append(MarketEval(
                        market_key=mkey, line=line,
                        selection=_label(match, mkey, line, outcome),
                        model_prob=p, fair_odds=1.0 / p if p > 0 else float("inf"),
                        playable=False,
                        notes="pas de cote repérée parmi les sources actives"))
    unquoted.sort(key=lambda e: e.model_prob, reverse=True)
    analysis.markets = sorted(evaluations, key=lambda e: (e.ev or -9), reverse=True) + unquoted[:4]

    # ---- gates NO-BET ----
    if completeness < min_comp:
        analysis.no_bet_reason = (f"complétude des données {completeness:.0%} < seuil "
                                  f"{min_comp:.0%} ({', '.join(missing) or 'sources insuffisantes'})")
        return analysis, None
    if n_history_home < min_hist or n_history_away < min_hist:
        analysis.no_bet_reason = (f"historique insuffisant ({n_history_home}/{n_history_away} "
                                  f"matchs < {min_hist})")
        return analysis, None
    # Candidats hors bornes de plausibilite -> exclus et explicites
    suspect: List[MarketEval] = []
    for e in evaluations:
        if (e.edge or -1) > max_edge_plausible or e.model_prob > max_prob_plausible:
            e.playable = False
            e.notes = (f"edge {e.edge:+.0%} hors bornes (> {max_edge_plausible:.0%}) "
                       f"ou proba modele {e.model_prob:.0%} > {max_prob_plausible:.0%} : "
                       "desaccord modele/marche majeur, modele probablement biaise")
            suspect.append(e)
    qualified = [e for e in evaluations
                 if (e.ev or -1) >= min_ev and (e.edge or -1) >= min_edge
                 and 0.03 <= e.model_prob <= 0.97 and e.best_quote.decimal_odds >= 1.15
                 and e not in suspect]
    if not qualified:
        if suspect:
            worst = max(suspect, key=lambda e: (e.edge or -1))
            analysis.no_bet_reason = (
                f"desaccord modele/marche hors bornes : edge {worst.edge:+.0%} "
                f"> {max_edge_plausible:.0%} sur « {worst.selection} » @ "
                f"{worst.best_quote.decimal_odds:g} — modele probablement biaise "
                f"(calibration inter-ligues / donnees lacunaires), NO-BET")
        else:
            analysis.no_bet_reason = f"aucun marché avec EV≥{min_ev:.0%} et edge≥{min_edge:.0%}"
        return analysis, None
    best = max(qualified, key=lambda e: e.ev)
    runner = [e for e in qualified if e is not best]
    runner.sort(key=lambda e: e.ev, reverse=True)

    # ---- confiance ----
    nmin = min(n_history_home, n_history_away)
    conf = (0.30 * completeness
            + 0.25 * min(1.0, nmin / 12.0)
            + 0.15 * (0.4 if props_model.ref is None else 1.0)
            + 0.15 * (0.6 if any(e.market_key == "BTTS" and not e.playable for e in unquoted) else 1.0)
            + 0.15 * min(1.0, len({r.get('bookmaker') for r in best_quotes.values()}) / 4.0))
    conf = max(0.0, min(1.0, conf))
    if any("inter-ligues" in r for r in risks):
        conf *= 0.85  # calibration inter-championnats approximative

    # ---- mise Kelly plafonnee ----
    b = best.best_quote.decimal_odds - 1.0
    kelly = ((best.model_prob * (best.best_quote.decimal_odds) - 1.0) / b) if b > 0 else 0.0
    stake = max(0.0, min(kelly_fraction * max(0.0, kelly), max_stake))

    rec = Recommendation(
        match_id=match.match_id, match_label=match.label(),
        kickoff_utc=match.kickoff_utc, league_label=match.league_label or match.league,
        market_key=best.market_key, selection=best.selection, line=best.line,
        odds=best.best_quote.decimal_odds, model_prob=best.model_prob,
        edge=best.edge, ev=best.ev, confidence=conf, stake_units=stake,
        bookmaker=f"{best.best_quote.bookmaker} ({best.best_quote.source})",
        alternates=[{"selection": e.selection, "odds": e.best_quote.decimal_odds,
                     "ev": round(e.ev, 4), "prob": round(e.model_prob, 4)}
                    for e in runner[:3]],
        evidence=evidence, risks=risks)
    return analysis, rec
