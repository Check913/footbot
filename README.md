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
| `/help` | aide |

## Démarrage local

```bash
pip install -r requirements.txt
python main.py setup-chat     # après un /start au bot
python main.py once           # un cycle réel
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

## Tests

```bash
python -m pytest tests/ -q
```

## Limites (transparence)

- Les absences/compositions dépendent de Sofascore, souvent bloqué (403) hors datacenter :
  les matchs concernés portent un risque explicite et plafonnent en complétude (voulu).
- Cotes gratuites (ESPN, football-data closing) : couverture surtout 1X2 + totals.
- Modèle statistique non calibré par ligue ; les garde-fous réduisent les faux positifs,
  aucune garantie de rentabilité n'est fournie.

Jeu responsable : 18+, pariez uniquement ce que vous pouvez vous permettre de perdre.
Ceci est un outil d'analyse, pas un conseil financier.
