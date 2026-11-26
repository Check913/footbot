# FootBot — Guide complet

Bot autonome d'analyse et de recommandation football (Telegram), pensé **« pas de pari forcé »** :
si les données sont lacunaires ou que le modèle contredit le marché de façon suspecte, le bot
envoie **NO-BET** (analysé mais rien ne part sur Telegram).

---

## 1. Ce que fait le bot

Chaque jour (découverte à 08:05 heure FR, puis cycles toutes les 60 s) :

1. **Découverte** — matchs du jour via 2 sources fusionnées :
   - `football-data.co.uk` (11 divisions : ENG 1-2, GER, ITA, ESP, FRA, BEL, NED, POR, TUR, GRE)
   - `ESPN` (18 championnats/coupes dont LdC, Ligue Europa,Conference, Amérique du Sud…)
   - Sofascore : optionnel, auto-activé si l'API répond (sinon dégradation silencieuse)
2. **Historique** — saisons 2025-26 + 2026-27 ingérées (≈ 10 000 lignes) : buts, xG, tirs,
  corners, cartons, cotes de clôture, arbitres. **+ v2** : historique récent par équipe
  via les schedules ESPN (jusqu'à 15 derniers matchs terminés par équipe, collecté
  progressivement par cycles de 30 requêtes max) — y compris les matchs UEFA qui
  relient les championnats entre eux.
3. **Collecte** — cotes live (ESPN/bet365/DraftKings…), compos, absences, arbitre, stats.
4. **Modèle** — Poisson/Dixon-Coles (rho, avantage terrain, shrinkage vers la moyenne ligue,
  pondération xG 65 %), props corners/cartons/tirs (Poisson + blend arbitre 45/55).
  **+ v2** : un **Elo interne** est calculé depuis l'historique ingéré (K=24, avantage
  terrain 65 pts, min. 3 matchs/équipe) et mélangé aux attentes de buts (poids 0,40),
  avec rapport `elo_sup` (suprématie) dans l'analyse et dans les risques.
5. **Sélection** — tous les marchés cotés évalués (1X2, Over/Under, BTTS, AH, team totals,
  corners, cartons, tirs) → meilleure EV plafonnée par des garde-fous.
6. **Push Telegram** — uniquement les recommandations validées, max 2 messages/match,
  anti-doublon en base, dry-run possible.

### Garde-fous anti-biais (importants)
- **Complétude < 55 %** → NO-BET (sources manquantes listées).
- **Historique < 6 matchs** par équipe → NO-BET.
- **Edge > 20 % ou proba modèle > 90 %** → NO-BET « désaccord modèle/marché »
  (typiquement un modèle mal calibré entre deux championnats différents).
- Mise = Kelly 25 % plafonnée à 2 unités (1 unité = 1 % de bankroll).

---

## 2. Installation (déjà effectuée sur cette machine)

```bat
cd C:\Users\check\footbot
python -m venv venv            (optionnel)
venv\Scripts\pip install -r requirements.txt
python main.py verify          -- test des sources + Telegram
python main.py setup-chat      -- résout le chat_id (après un /start au bot)
python main.py telegram-test   -- message de test
python main.py once            -- un cycle réel immédiat
python main.py run             -- boucle 24/7
```

`config.json` est déjà opérationnel (token + chat_id `8745002877` renseignés).
Ne partagez jamais ce fichier (token Telegram dedans).

---

## 3. Démarrage 24/7

- **Manuel** : double-clic sur `start_bot.bat`.
- **Au démarrage de Windows (recommandé)**, dans un terminal admin :
  ```bat
  schtasks /Create /TN "FootBot" /TR "C:\Users\check\footbot\start_bot.bat" /SC ONLOGRUN
  ```
  ou Planificateur de tâches → Nouvelle tâche → « Démarrer un programme » →
  `C:\Users\check\footbot\start_bot.bat`, cocher « Démarrer à l'ouverture de session ».
- Arrêt : Ctrl+C dans la fenêtre du bot (arrêt propre), ou fermer la fenêtre.

---

## 4. Comprendre un message Telegram

```
⚽ OFI Crete - Anderlecht
🏆 league-phase — 🕐 26/11 21:00 (heure FR)
🎯 Plus de 2.5 buts
   Cote 1.71 (DraftKings (espn))
   Modèle 68.8% | Edge +10.4% | EV +17.9%
💰 Mise conseillée : 0.06 unité(s) (Kelly 25% plafonné)
🔎 Confiance : 66%
Preuves : forme, xG, arbitre, bookmakers…
Risques / invalidation : absences non vérifiables, cotes limitées…
Jeu responsable : mise unité = 1% de bankroll…
```

- **Edge** = écart proba modèle vs proba implicite de la cote ; **EV** = espérance de gain.
- **Mise** en unités : multipliez par votre unité (ex. 0.06 × 10 € = 0,60 €).
- Un message **MISE A JOUR** n'arrive que si le pick change ET que l'EV progresse de ≥ +2 pts.

---

## 5. Commandes Telegram (v2)

Le bot répond aux commandes de son chat autorisé (whitelist sur le chat_id configuré) :

| Commande | Effet |
|---|---|
| `/start` `/help` | liste des commandes |
| `/status` | état : cycles, dernières découvertes/analyses, santé des sources |
| `/today` | matchs du jour analysés (top quelques-uns) |
| `/next` | prochains matchs avec cotes |
| `/match <mot>` | détail d'un match (ex. `/match crete`) |
| `/once` | force un cycle complet immédiat (découverte + collecte + analyse + push) |

Sécurité : seules les commandes du chat autorisé sont traitées ; les autres sont
ignorées silencieusement (l'offset Telegram avance quand même). Le bot reste
autonome : les commandes servent seulement à consulter/déclencher, jamais à configurer.

---

## 6. Fichiers et maintenance

| Fichier | Rôle |
|---|---|
| `data/footbot.sqlite3` | base (matchs, historique, cotes, envois, résultats) |
| `logs/footbot.log` | journal (niveau INFO, modifiable via `log_level`) |
| `config.json` | configuration live |
| `tools/db_report.py` | `python tools/db_report.py` → état de la base |
| `tools/reset_sends.py` | force le renvoi des recos en attente (après dry-run) |
| `tests/` | `python -m pytest tests/ -q` → 24 tests unitaires (v1 + v2) |

- **Changer les seuils** : `analysis.min_edge`, `min_ev`, `max_edge_plausible`…
- **Ajouter/retirer des championnats** : `sources.fdata.divisions` et `sources.espn.slugs`.
- **Problème Telegram** : `python main.py setup-chat` après un nouveau /start.

---

## 7. GitHub Actions (24/7 sans votre PC)

`.github/workflows/footbot.yml` lance `python main.py ci-once` toutes les 30 min sur
GitHub (ubuntu-latest, Python 3.12). La base SQLite est mise en cache entre les runs
(`actions/cache` sur `data/`), donc l'Elo et l'anti-doublon persistent.

Après le push sur GitHub :
1. **Settings → Secrets and variables → Actions** : ajoutez `TELEGRAM_BOT_TOKEN`
   (le token de `config.json`) et `TELEGRAM_CHAT_ID` (`8745002877`).
2. **Actions** → activez le workflow (les cron s'exécutent seulement si le dépôt
   est actif ; GitHub désactive les crons après 60 jours d'inactivité du dépôt).
3. Sur votre PC vous pouvez alors arrêter la boucle locale (Ctrl+C) — le bot
   continue sur GitHub. Vous pouvez aussi garder les deux (l'anti-doublon évite
   les doublons dans chaque base, mais deux bases = deux historiques d'envoi :
   préférez un seul lieu d'exécution).

---

## 8. Limites connues (transparence)

- Les **absences/compositions** dépendent de Sofascore, souvent bloqué (403) hors datacenter :
  tant que cette source est inactive, les matchs portent un risque « absences non vérifiables »
  et la complétude plafonne — beaucoup de matchs finiront NO-BET. C'est voulu.
- Le modèle reste **statistique et non calibré par ligue** : les garde-fous réduisent le risque
  de faux positifs mais aucune garantie de rentabilité n'est fournie.
- Les cotes gratuites (ESPN/DraftKings, football-data closing) couvrent surtout 1X2 + totals ;
  props (corners/cartons) ne sont souvent pas cotés → évalués mais non jouables.
- `sofascore` et `transfermarkt` peuvent être désactivés proprement via `sources.*.enabled`.

Jeu responsable : 18+, pariez uniquement ce que vous pouvez vous permettre de perdre.
