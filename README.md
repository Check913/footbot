# FootBot ⚽🤖

Bot autonome d'analyse et de recommandation football (Telegram). **« Pas de pari forcé »** :
si les données sont lacunaires ou que le modèle contredit le marché, il envoie **NO-BET** —
seules les recommandations validées sont poussées.

## Fonctionnalités

- **Découverte** : football-data.co.uk (11 divisions) + ESPN (18 compétitions, dont LdC,
  Europa League, Conference, Amériques), fusion anti-doublon.
- **Historique** : saisons 25/26 + 26/27 (buts, xG, tirs, corners, cartons, cotes de clôture,
  arbitres) + **historique ESPN par équipe** (coupes/UEFA) qui relie les championnats.
- **Elo interne** : calculé sur toute la base (aucune dépendance externe), blend dans les
  lambdas Poisson/Dixon-Coles pour la **comparabilité inter-ligues**.
- **Collecte** : cotes live multi-bookmakers, compos/absences (Sofascore si accessible),
  arbitres, stats.
- **Enrichissement multi-plateformes** : ClubElo (Elo inter-championnats, poids dédié
  dans les preuves), backfill xG **Understat + FBref**, **OpenLigaDB**, **TheSportsDB**
  (contre-vérification des résultats) ; cotes et absences sont **fusionnées entre
  sources** (anti-doublon), les désaccords sont journalisés (jamais inventés) et la
  **corroboration multi-sources** renforce la confiance.
- **Calibration** : Beta-Binomial par bucket de probabilité — le modèle apprend de ses
  propres résultats et ajuste ses probabilités (`python main.py backfill` pré-remplit
  Elo ClubElo + xG historiques).
- **Absences & drift** : poids absents/retours paramétrables dans le modèle de buts ;
  détection de dérive des cotes (historique borné, snapshot 24 h) → bonus de confiance
  ou risque majoré.
- **Correction** : bouton **« ✏️ Corriger le résultat »** sous chaque reco envoyée —
  répondez `2-1` en chat (ou `/corriger <équipe/id> 2-1`) : le score devient la
  **référence officielle** du match, prioritaire sur les sources automatiques, et
  alimente la calibration.
- **Sélection** : tous les marchés cotés évalués (1X2, O/U, BTTS, AH, team totals, corners,
  cartons, tirs) → meilleure EV plafonnée par des garde-fous (edge absurde → NO-BET,
  complétude < 55 % → NO-BET, historique < 6 matchs → NO-BET).
- **Telegram** : pousses throttled, anti-doublon, max 2 messages/match, **commandes de
  contrôle** (le bot reste 100 % autonome, Telegram = télécommande) : 

| Commande | Effet |
|---|---|
| `/status` | état général : dernier cycle, sources, Elo, file d'envoi |
| `/today` | matchs du jour + cotes disponibles |
| `/recs` | dernières recommandations (envoyées / en attente) |
| `/match <équipe>` | analyse détaillée d'un match |
| `/stats` | volumétrie DB + top Elo interne |
| `/health` | santé des sources (ok/erreurs) |
| `/config` | paramètres actifs (token masqué) |
| `/once` | force un cycle complet immédiat |
| `/corriger <équipe/id> <hg>-<ag>` | impose le score d'un match (référence manuelle) |
| `/menu`, `/aide`, `/start` | aide (menu des commandes) |
| `/help` | aide |

## Démarrage local

```bash
pip install -r requirements.txt
python main.py setup-chat     # après un /start au bot
python main.py once           # un cycle réel
python main.py backfill       # (optionnel) pré-remplit Elo ClubElo + xG Understat/FBref
python main.py run            # boucle 24/7
```

Configuration : `config.json` (ou variables d'environnement `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_CHAT_ID`, `FOOTBOT_DB`, `FOOTBOT_CONFIG`). **Ne committez jamais votre
config.json (token Telegram dedans)** — utilisez `config.example.json`.

## 24/7 via GitHub Actions (gratuit)

Le workflow `.github/workflows/footbot.yml` exécute un cycle complet toutes les 30 minutes
(`python main.py ci-once`) et envoie les recommandations dans la fenêtre de 12 h.

1. Créez un repo (privé recommandé).
2. **Secrets** (Settings → Secrets and variables → Actions) :
   - `TELEGRAM_BOT_TOKEN` : token du bot ;
   - `TELEGRAM_CHAT_ID` : votre chat_id numérique.
3. La base SQLite est mise en cache entre les exécutions (anti-doublon opérationnel).
4. Activez Actions dans l'onglet du repo. Le premier run peut être lancé manuellement
   (Workflow dispatch).

À chaque passage, le cycle `ci-once` **répond aussi aux commandes Telegram en attente** :
le bot reste joignable h24 même PC éteint (réponse en ≤ 30 min, latence du cron).

⚠️ Repo privé : les minutes Actions gratuites sont plafonnées (~2000 min/mois, soit
~9 jours de cycles 24/7 à ~4-5 min/run). Ensuite Actions se met en pause jusqu'au mois
suivant (ou un plan payant). Le watchdog local ci-dessous prend alors le relais.

## 24/7 sur ce PC (watchdog, réponse instantanée aux commandes)

- `run_h24.bat` : **watchdog** — relance le bot 30 s après un crash/arrêt ; tout est
  loggué dans `logs\bot_h24.log` et `logs\watchdog.log`.
- `start_h24.vbs` : lance le watchdog **sans fenêtre visible** ; une copie dans le
  dossier Démarrage de Windows → redémarrage automatique à l'ouverture de session.
- Répartition anti-doublon : les **recommandations sont poussées par GitHub Actions** ;
  la copie locale sert de télécommande instantanée. En local,
  `schedule.send_window_hours` est à 0 (les deux bases SQLite sont indépendantes, un
  envoi par les deux produirait des doublons). Pour repasser en envoi local, remettez
  une fenêtre > 0 dans `config.json`.

## Tests

```bash
python -m pytest tests/ -q
```

## Backtest walk-forward (calibration des seuils)

`tools/backtest.py` rejoue la chaîne d'analyse (profils de force → lambdas → matrice
Poisson/Dixon-Coles → probabilités de marché → `select_best` avec ancrage marché) sur
les CSV de saison football-data.co.uk, **sans fuite du futur** : les profils et l'Elo
interne d'une journée J ne voient que les matchs strictement antérieurs.

```bash
python tools/backtest.py --divisions E0 --seasons 2425,2526,2627 \
    --eval-seasons 2526,2627 --devig power --half-lives 0,240 \
    --elo-weights 0,0.4 --anchor-weights 0,0.15,0.25,0.4 \
    --out data/backtest_e0.json
```

Il mesure le log-loss/Brier 1X2 (modèle seul / ancré) contre le marché (ouverture,
clôture), la ROI à mise plate au seuil EV du sélecteur et le CLV (cote prise vs
meilleure cote de clôture, et vs probabilité fair de clôture). Les CSV sont mis en
cache dans `data/backtest_cache/` (ignoré par git).

Options utiles : `--calibrate` simule en walk-forward le Calibrator bayésien de la prod
(mêmes règles, alimenté par les seuls picks émis comme en production) ;
`--calibrate-all` l'alimente avec **toutes** les prédictions du modèle (fiabilité
intrinsèque) ; `--bets-out` écrit le détail des paris ; `--anchor-weights
0.25,0.4,0.6,0.8,1.0` balaie l'ancrage marché.

Limites : pas d'Elo externe, d'absences, d'arbitre, de drift de cotes ni d'agents ; la
calibration bayésienne n'est simulée qu'avec `--calibrate` / `--calibrate-all` ; les
CSV 2425/2526 n'ont pas de xG ; le prix jouable est la meilleure cote d'**ouverture**
réelle, pas la cote live de la prod.

## Mode veille par défaut (pas d'envoi de paris)

Depuis l'audit walk-forward (11 divisions, 4 054 paris : ROI −9.2 %, CLV −1.8 %,
surconfiance −10.7 pts, EV anti-prédictif — voir `AUDIT_footbot_perfection.md`), le bot
ne pousse **plus de recommandations de paris** sur Telegram par défaut :
`schedule.push_recommendations` = `false` et `value.digest_enabled` = `false`.
Le pipeline continue d'analyser, stocker, calibrer et calculer le CLV (données toujours
consultables via `/recs`, `/stats`, `/today`).
Pour réactiver les alertes : `{"schedule": {"push_recommendations": true}, "value":
{"digest_enabled": true}}` dans `config.json`.

## Limites (transparence)

- Les absences/compositions dépendent surtout de Sofascore, souvent bloqué (403) hors
  datacenter ; les autres sources (ESPN, TheSportsDB) complètent quand elles le peuvent :
  les matchs concernés portent un risque explicite et plafonnent en complétude (voulu).
- Cotes gratuites (ESPN, football-data closing) : couverture surtout 1X2 + totals.
- Modèle statistique non calibré par ligue ; les garde-fous réduisent les faux positifs,
  aucune garantie de rentabilité n'est fournie.

Jeu responsable : 18+, pariez uniquement ce que vous pouvez vous permettre de perdre.
Ceci est un outil d'analyse, pas un conseil financier.
