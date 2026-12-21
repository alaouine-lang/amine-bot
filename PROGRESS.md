# Suivi du projet : système de swing trading

Ce fichier permet de reprendre le travail à tout moment. Il est mis à jour à chaque étape.

## Critères de réussite (réponses du 27/11/2026)
- Objectif : **mieux que le S&P 500, moins risqué** (rendement ≥ SPY - 2 pts, Sharpe > SPY).
- Perte max acceptable : **-20 %**.
- Capital du système : **25 000 à 75 000 €** (tests à 50 000).
- Outils autorisés : vente à découvert, ETF inverses, levier.

## Cahier des charges
- **Marchés :** actions US, ETF sectoriels, matières premières (via ETF).
- **Horizon :** swing trading, positions de quelques jours à quelques semaines.
- **Budget API Claude :** 150 $/mois au départ.
- **Rôle de l'utilisateur :** arbitrage final uniquement. Le système propose quoi acheter ou vendre, quand entrer et sortir, le stop et l'objectif.
- **Validation :** backtest des règles quantitatives, puis paper trading pour la partie IA (les jugements d'un modèle ne se backtestent pas de façon fiable).
- **Exécution :** sur le PC de l'utilisateur (Windows, Python 3.13).

## Architecture cible
1. **Contexte :** régime macro (FRED), calendrier économique, événements, thèmes émergents (signaux faibles).
2. **Sélection :** screener quantitatif → agents Actualités (Haiku), Technique (Sonnet), Macro (Sonnet) → Comité (Opus).
3. **Sorties :** propositions d'entrée et alertes de sortie → Telegram → décision de l'utilisateur.
4. **Mémoire :** journal des signaux et mesure mensuelle des performances.

## Avancement

### Phase 1 : socle quantitatif (EN COURS)
- [x] Module `swing/` séparé du bot Telegram (`main.py` reste inchangé, hors sécurité)
- [x] Univers : ~180 actions US, ETF sectoriels, matières premières, obligations (`swing/universe.py`)
- [x] Téléchargement des cours Yahoo Finance + cache CSV (`swing/data.py`)
- [x] Indicateurs : MM, RSI, ATR, ROC, volume relatif (`swing/indicators.py`)
- [x] 2 stratégies : `momentum` (cassure de plus haut) et `pullback` (repli en tendance) (`swing/strategies.py`)
- [x] Moteur de backtest de portefeuille : exécution à l'ouverture J+1, frais, slippage, stops avec gaps, taille par le risque (`swing/backtest.py`)
- [x] Séparation entraînement / test (`--split`)
- [x] Screener du soir + journal des signaux (`swing/screener.py`)
- [x] 14 tests automatiques (`tests/test_swing.py`)
- [x] Token Telegram retiré du code (`main.py`)
- [x] Exposition mesurée : momentum ~80 % investi, pullback ~59 % → l'argent qui dort n'est PAS la cause principale
- [x] Optimiseur sur la période d'entraînement uniquement : `python -m swing optimize --strategy momentum`
- [ ] Stratégies supplémentaires : force relative sectorielle, rotation, sortie sur objectif
- [ ] Module macro FRED (régime croissance/inflation) — nécessite une clé FRED gratuite

### Phase 2 : agents IA — construite le 27/11/2026, en MODE OBSERVATION
Les agents n'influencent PAS les ordres : leurs avis sont journalisés dans `data/ai/` et seront
évalués après le paper trading (les positions « vetoées » par le comité ont-elles moins bien fait ?).
- `swing/ai/llm.py` : appels Claude avec JSON imposé (output_config.format), effort réglé par agent,
  repli serveur automatique pour Opus/Sonnet (`fallbacks="default"`), suivi des coûts (`data/ai/usage.csv`),
  **plafond mensuel** `AI_MONTHLY_BUDGET` (défaut 150 $).
- `swing/ai/news.py` : agent Actualités (Haiku 5.5), titres Google News RSS, 1 appel par ticker
  (positions + cibles + 10 meilleurs candidats + SPY), vocabulaire fermé de 30 thèmes.
- `swing/ai/themes.py` : signaux faibles sans IA (score z ≥ 2 et ≥ 2× la moyenne, 10 jours d'historique minimum).
- `swing/ai/macro.py` : agent Macro (Sonnet 5.5), le vendredi, à partir de chiffres calculés + titres macro.
- `swing/ai/committee.py` : Comité (Opus 5.5) le soir du signal mensuel : confirmer / alerte / veto suggéré.
- `swing/ai/pipeline.py` : lancé automatiquement par `python -m swing live` si `AI_ENABLED=1`.
- `python -m swing ai-test` : vérification réelle de la clé et des modèles (coût < 0,01 $).
- Tests avec un faux client Claude (32 tests au total). **Aucun appel réel testé depuis la session cloud**
  (pas de clé API ici) → première vérification à faire sur le PC avec `ai-test`.
- Coût estimé : actualités ≈ 0,01 $/jour, macro ≈ 0,1-0,3 $/semaine, comité ≈ 0,3-1 $/mois → bien sous 150 $.
- [ ] Sur le PC : ANTHROPIC_API_KEY dans .env, `python -m swing ai-test`, puis AI_ENABLED=1

#### Compléments du 21/12/2026
- **Kalshi** (`swing/ai/kalshi.py`) : probabilités publiques (sans clé) — décision de la Fed, date de la
  prochaine baisse, nombre de baisses, inflation, emplois, chômage, récession. Instantané chaque soir
  (`data/ai/kalshi.csv`), changements ≥ 15 points signalés comme signal faible, transmis à l'agent Macro.
  Au 21/12 : hausse de 25 pb en janvier 2027 à 84 %, inflation de décembre attendue vers 3,2-3,3 %.
- **FRED** (`swing/ai/fred.py`) : taux Fed, 2 et 10 ans, courbe, chômage, inflation 12 mois, inscriptions
  au chômage, écart de crédit, règle de Sahm. Sans clé (CSV public) ou avec `FRED_API_KEY`.
  ⚠️ Le site FRED coupe la connexion depuis la session cloud : testé sur exemples, à vérifier depuis le PC.
- **Bilan des agents** (`swing/ai/evaluation.py`, `python -m swing ai-report`) : performance après chaque
  avis vs SPY, par décision du comité et par sentiment ; pas de conclusion sous 20 observations.

### Poche Peter Lynch (construite le 21/12/2026, backtest en attente)
- `swing/lynch.py` + `python -m swing lynch` : comptes officiels SEC (companyfacts), point-in-time
  (date de publication), croissance du BPA sur 2 ans dans un même 10-K, PEG < 1, dette/FP < 1,
  stocks vs ventes, 10 lignes (2 par secteur max), trimestriel ; PER corrigé des divisions d'actions.
- Décision : en **observation, portefeuille fictif séparé** (ne perturbe pas le test en cours).
- 8 tests sur comptes fictifs (révisions, divisions, dette, stocks, pertes).
- [x] Identité SEC dans le `.env` du PC ; backtest lancé le 21/12 → `research/2026-12-21_lynch.md`
      Lynch seule : test 6,3 %/an, Sharpe 0,54 (SPY 13,7 %, 0,84) → critères NON remplis.
      40/30/30 avec Lynch : test 11,4 %, Sharpe 0,96, perte max -18,9 % (actuelle : 13,6 %, 0,92, -19,4 %).
      → pas d'intégration ; observation seulement.
- [x] Portefeuille fictif Lynch (`swing/lynch_live.py`), suivi chaque soir par `python -m swing live`
      si `SEC_USER_AGENT` est dans `.env` : sélection initiale immédiate, puis trimestrielle ;
      dossier séparé `data/paper_lynch/` ; une erreur Lynch ne bloque jamais le rapport principal.
- [ ] Sur le PC : `git pull` → la poche démarre au prochain lancement du soir
### Phase 3 : paper trading + journal de performance — à faire
### Phase 4 : passage en réel (si les mesures sont bonnes) — à faire

## Résultats des premiers backtests (26/11/2026)
Univers actuel de 181 actifs, capital 100 000 $, risque 1 %/trade, max 8 positions.
Entraînement 2012-2020, test 2021-25/11/2026.

| | Momentum (test) | Pullback (test) | S&P 500 (test) |
|---|---|---|---|
| Rendement annuel | 4,2 % | 3,7 % | 13,4 % |
| Sharpe | 0,34 | 0,34 | 0,83 |
| Perte max | -24,9 % | -27,8 % | -24,5 % |

**Conclusion :** les deux stratégies de base ne battent pas le S&P 500 sur la période de test.
Elles ne doivent PAS être utilisées telles quelles. Pistes : capital trop peu investi
(à mesurer), stop suiveur trop serré, filtre de marché, combinaison des stratégies.
Rappel : l'univers actuel crée un biais du survivant qui rend ces chiffres optimistes.

Situation de marché au 25/11/2026 : SPY (716,7) sous sa MM200 (730,8) → filtre baissier actif, aucun signal.

## Diagnostic du 27/11/2026
**Optimisation momentum** (24 réglages, classés sur 2012-2020) : le meilleur en entraînement
(Sharpe 1,02) tombe à 0,24 en test → **surapprentissage**. Aucun réglage ne bat le SPY en test.
Seule tendance robuste : stops plus larges (5 ATR) → Sharpe test 0,51-0,55, perte max -15 à -19 %.

**Année par année** (momentum, stop 5 ATR, 12 positions, vs SPY) :
- Protège dans les baisses : 2022 -3,6 % (SPY -18,2 %), 2018 -0,5 % (SPY -4,6 %).
- Gros retard dans les hausses : 2019 +11,8 % (SPY +31,2 %), 2023 +4,8 % (+26,2 %), 2024 +2,9 % (+24,9 %).
- Hypothèse : beaucoup d'allers-retours coupés par les stops et retard sur les hausses
  très concentrées sur quelques géants (à vérifier).

**Prochaine étape proposée :**
1. Stratégie de **rotation** : chaque mois, détenir les N actifs les plus forts sur 6-12 mois,
   avec un repli vers obligations/or/cash si le marché est baissier (« dual momentum »).
2. Structure **cœur + satellites** : un cœur indiciel (SPY) quand le marché est haussier,
   et des positions swing en satellite. Objectif : suivre les hausses ET protéger dans les baisses.
3. Comparer tout cela au SPY en rendement ET en risque (perte max, Sharpe).

## Tests du 27/11/2026 (≈ 100 variantes) → voir `research/2026-11-27_synthese.md`
- Nouveau moteur de rotation de portefeuille (`swing/portfolio.py`) : levier, inverse, vente à découvert, ciblage de volatilité, limite par famille.
- Banc d'essai (`swing/research.py`) + scripts dans `research/scripts/`.
- Nettoyage des points aberrants Yahoo (ex. CPER 04/12/2014).
- **Meilleur candidat : 50 % cœur SPY avec filtre de tendance + 50 % rotation mensuelle de 5 actions
  (1 par secteur, volatilité ciblée 18 %).** Test 2021-2026 : 12,7 %/an, Sharpe 0,87, perte max -19,4 %
  (SPY : 13,4 %, 0,83, -24,5 %). 2008 : +10 % (SPY -36 %). Point faible : fin 2018 -24,5 %.
- Réserves : biais du survivant sur la poche actions (résultats surestimés), tests multiples.
- Écartés : swing à signaux seul, rotation ETF, vente à découvert, ETF inverse, levier.

## Contraintes pratiques (réponses du 27/11/2026)
- ETF américains (SPY, QQQ, GLD…) : **accessibles** sur son compte IBKR.
- Résidence fiscale : **hors de France** (fiscalité non modélisée dans les tests).
- Passage des ordres : **le système prépare les ordres dans IBKR, l'utilisateur valide**.
- Paper trading : **3 mois** avant l'argent réel (≈ 3 rééquilibrages mensuels ; c'est peu, à garder en tête).

## Paper trading (à partir du 30/11/2026)
- Module `swing/live.py` + commande `python -m swing live` (à lancer chaque soir après la clôture US).
- Utilise exactement le même calcul que le backtest (`target_weights`).
- Signal le dernier jour de bourse du mois, exécution simulée à l'ouverture suivante, actions entières, frais 6 pb.
- État dans `data/paper/` : `state.json`, `trades.csv`, `equity.csv`, `orders_AAAA-MM-JJ.json`, `log.txt`.
- Résumé Telegram si `TELEGRAM_TOKEN` et `CHAT_ID` sont définis sur le PC.
- `swing_live.bat` : script pour le Planificateur de tâches Windows.
- Essai du 27/11 sur données réelles (signal forcé au 25/11) : **100 % cash** — SPY, TLT, IEF et GLD
  sont tous sous leur MM200 ou en baisse (vérifié, conforme aux règles).
- Préparation des ordres dans IBKR : prévue APRÈS le paper trading (via le connecteur IBKR de Claude,
  ordres à valider par l'utilisateur).
- [x] Dépôt installé sur le PC, `python -m swing live` fonctionne (portefeuille fictif démarré, 50 000 $ cash)
- [x] Telegram depuis le PC : `python -m swing telegram-test` OK (token valide, message de test envoyé) — secrets dans `.env`
- [x] Tâche « Swing paper trading » planifiée (22h45 chaque soir), test réussi : résumé reçu sur Telegram (27/11)
- [ ] Premier signal réel : lundi 30/11/2026 au soir (PC allumé à 22h45)
- [x] Bot Railway (@Amineuserinfobot) réparé : yfinance 1.8.0 + ticker SHELL.AS, PR #1 fusionnée dans main le 27/11, /check et /help OK
- [x] Analyse IA du bot réparée (21/12) : Groq a retiré llama-3.3-70b-versatile → modèle `openai/gpt-oss-120b`
      (réglable via la variable Railway `GROQ_MODEL`), nouvelle clé Groq ; PR #2 fusionnée, /scan OK
- [ ] Fin du paper trading prévue 1er décembre 2026 + 3 mois → début mars 2027 : bilan avant argent réel

## Commandes (sur le PC, dans le dossier du dépôt)
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r swing\requirements.txt
python -m swing download
python -m swing backtest --strategy momentum --start 2012-01-01 --split 2021-01-01
python -m swing optimize --strategy momentum
python -m swing screen --strategy momentum --capital 130000
python -m swing live --capital 50000
python -m pytest -q tests
```

## Actions en attente côté utilisateur
- [x] Ancien token Telegram révoqué via @BotFather, nouveau token créé (27/11/2026).
- [x] `TELEGRAM_TOKEN` et `CHAT_ID` ajoutés dans les variables Railway (27/11/2026).
- [ ] Créer une clé FRED gratuite (pour le module macro).
