# Machine learning — Estimation journalière NO₂ et O₃

## Périmètre et objectif

Estimer, pour une station, la concentration journalière de NO₂ ou le maximum journalier des moyennes glissantes sur 8 h pour O₃, à partir de la météo, du calendrier, des caractéristiques de la station et de la pollution de la veille.

Les deux modèles actuellement distribués ont été entraînés sur les données vérifiées EEA historiques **France et Suisse**. Le pipeline et l'API sont devenus France seule en décembre 2026 ; les modèles n'ont pas été réentraînés. L'API conserve la colonne CH à zéro pour les anciens modèles.

Ce sont des modèles d'estimation conditionnelle, pas une prévision autonome : ils nécessitent la météo du jour et la pollution de la veille. L'API par ville utilise des dates historiques disponibles dans Neon. Évaluer une vraie prévision future nécessiterait notamment des données météo prévisionnelles et une nouvelle validation.

## Données et préparation

- Sources : mesures E1a, métadonnées des stations, météo ERA5.
- Cibles : `moyenne` pour NO₂, `max_moyenne_glissante_8h` pour O₃.
- Stations retenues dans l'entraînement : rattachement météo à moins de 20 km et au moins un an de mesures pour le polluant.
- Jointures par station, ville et date UTC. Les lignes sans cible ou avec des variables nécessaires manquantes sont écartées.
- Dates arrêtées avant 2026 pour utiliser les mesures vérifiées de la période d'étude.
- Encodage one-hot du type de station, de la zone et du pays ; variables de calendrier (mois, jour de semaine, week-end).
- Pollution de la veille et cinq variables météo de la veille, jointes par décalage exact de date.

## Expérimentation

| Version | Variables ajoutées |
|---|---|
| v1 | 10 variables météo du jour |
| v2 | Calendrier et caractéristiques de station/pays |
| v3 | Pollution de la veille |
| v4 | 5 variables météo de la veille |

Comparaison de trois approches : moyenne historique (référence naïve), régression linéaire et XGBoost. L'entraînement utilise 2013–2024 et le test 2025. Le notebook de réglage XGBoost utilise une validation interne en 2024, avec apprentissage 2013–2023. Pas de mélange aléatoire du test temporel.

## Résultats historiques (test 2025)

Source : [resultats.csv](../models/resultats.csv). MAE en µg/m³ ; R² peut être négatif lorsque le modèle est moins performant que la référence basée sur la moyenne du jeu de test.

| Modèle | O₃ MAE (R²) | NO₂ MAE (R²) |
|---|---:|---:|
| Référence naïve | 21,056 (-0,002) | 10,747 (-0,298) |
| XGBoost v1 | 10,675 (0,737) | 9,380 (-0,051) |
| XGBoost v2 | 9,970 (0,771) | 8,223 (0,110) |
| XGBoost v3 | 7,968 (0,853) | 4,190 (0,730) |
| Régression linéaire v4 | 8,835 (0,820) | 4,177 (0,753) |
| **XGBoost v4** | **7,694 (0,863)** | **3,474 (0,807)** |

Taille du test : 56 624 lignes O₃ et 80 880 lignes NO₂. Toutes les valeurs ci-dessus proviennent de l'entraînement historique, sur le périmètre initial et non d'une réévaluation France seule.

L'amélioration est particulièrement forte quand la pollution de la veille est ajoutée pour NO₂. L'importance des variables décrit des associations prédictives, pas une démonstration de causalité.

![Évolution des scores](../models/evolution_precision.png)

![Valeurs réelles et estimées](../models/reel_vs_predit.png)

[Importance des variables](../models/importance.png) · [Corrélations](../models/correlation_avec_pollution.png) · [Comparaison entraînement/test](../models/surapprentissage.png).

## Reproduire et servir les modèles

- [Train.ipynb](../models/Train.ipynb) : préparation, corrélations, entraînement, métriques et export.
- [reglage_xgboost.ipynb](../models/reglage_xgboost.ipynb) : réglages XGBoost sur validation temporelle.
- `modele_NO2.joblib` et `modele_O3.joblib` : modèle et ordre exact des variables d'entrée.
- Installer `requirements.txt` en Python 3.14, fournir un accès Neon et ouvrir le notebook. Relancer l'entraînement peut consommer beaucoup de transferts Neon et remplacer les fichiers : ne pas le faire pendant une actualisation de démonstration sans le prévoir.

Les versions Joblib, scikit-learn et XGBoost de l'environnement actuel ont été validées par un test de prédiction sur les fichiers existants. L'environnement exact d'entraînement initial n'a pas été enregistré. La prochaine amélioration ML éventuelle sera un réentraînement et une évaluation France seule, sans comparer abusivement les nouveaux scores aux anciens.

[API](api.md) · [Données et contrôle qualité](pipeline.md).
