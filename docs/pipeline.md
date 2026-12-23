# Pipeline de données France

## 1. Sources, périmètre et stockage

Les traitements couvrent les stations françaises et les 66 villes de [villes.csv](../data/reference/villes.csv). Leurs identifiants historiques sont conservés. Les archives suisses restent accessibles mais ne sont pas mises à jour.

| Source | Format et granularité | Préfixe S3 |
|---|---|---|
| [EEA](https://eeadmz1-downloads-webapp.azurewebsites.net/) E1a (dataset 2, mesures vérifiées) | Parquet horaire par point de mesure NO₂ ou O₃ | `data/raw/FR/` |
| EEA E2a (dataset 1, mesures récentes non vérifiées) | Même format | `data/raw/eea_non_verifiees/FR/` |
| [ERA5](https://developers.google.com/earth-engine/datasets/catalog/ECMWF_ERA5_HOURLY) | CSV mensuels, 1 ligne par ville/jour UTC | `data/raw/era5_fr/` |
| [Zenodo 17085064](https://zenodo.org/records/17085064) | Parquet européen de métadonnées | `data/raw/metadata/` |

L'entraînement historique utilise E1a 2013–2025 ; les E2a plus récents servent à l'exploitation. Les sources vérifiées sont publiées avec un délai de validation. Les fichiers météo mixtes hérités sous `data/raw/era5/` sont une source de repli ; une version France du même mois est prioritaire.

Dictionnaires : [EEA](dictionnaire_donnees_eea.md) · [ERA5](dictionnaire_donnees_era5.md).

## 2. Installation initiale et commandes

Prérequis : Python 3.14, `python -m pip install -r requirements.txt`, fichier `.env` configuré, accès S3 et Neon, compte/projet Earth Engine. En local, authentifier Earth Engine si nécessaire :

```powershell
python -c "import ee; ee.Authenticate()"
python src/check_connexions.py
python src/init_db.py
```

`init_db.py` exécute [schema.sql](../sql/schema.sql) lors de l'installation initiale, sans supprimer ni modifier les tables existantes. Les traitements supposent le schéma présent.

Ordre conseillé pour reconstruire une base vide :

```powershell
python src/extract_eea.py
python src/extract_meteo.py
python src/load_meteo.py
python src/extract_metadata.py
python src/maj_stations.py
python src/filtre_pollution.py
```

Pour une reprise complète de la pollution, régler temporairement `MODE = "complet"` dans `filtre_pollution.py`, puis revenir à `"quotidien"` avant le déploiement. Le mode complet relit l'historique E1a + E2a et effectue des upserts, sans vider la table.

Pour une actualisation courante locale avec orchestration : `python src/pipeline.py`. En production : `python deploy/gcp.py lancer` (même job que le lundi à 6 h). Ne pas lancer deux actualisations en parallèle.

## 3. Extraction EEA vers S3

`extract_eea.py` demande les URL des fichiers à l'API EEA et sélectionne FR ainsi que les codes 7 (O₃) et 8 (NO₂). Les archives E1a déjà présentes sont conservées.

Pour E2a, `data/raw/eea_non_verifiees/FR/suivi_eea.json` associe l'ETag du fournisseur et de la copie S3 ainsi qu'une empreinte SHA-256. Une réponse HTTP 304 évite de télécharger un contenu inchangé. Si un contenu est reçu, son empreinte est comparée avant écriture. Si la copie S3 ou le suivi disparaît, le fichier est réinitialisé.

Le réglage `FORCER = True` force le téléchargement des fichiers, y compris les archives. À réserver aux corrections voulues. Le bilan compte les archives conservées, les HTTP 304, les fichiers reçus identiques, les publications et les erreurs.

## 4. Extraction de la météo ERA5

`extract_meteo.py` interroge la collection ERA5 horaire via Earth Engine, par tranches de sept jours, à l'échelle de résolution de la grille (~27,8 km). Il calcule dix indicateurs météo journaliers pour les villes référencées. Les jours sont en UTC.

- Les mois terminés doivent être complets (toutes les villes, tous les jours, 24 images instantanées et cumulatives pour chaque jour).
- Le cache `data/raw/era5_fr/mois_valides.json` associe les mois déjà validés à leur ETag S3.
- Le mois courant peut contenir seulement le début validé du mois. La publication s'arrête au dernier jour complet consécutif disponible pour les 66 villes ; les jours incomplets sont retentés au prochain passage. La disponibilité ERA5 a un décalage par rapport au calendrier.
- `python src/extract_meteo.py --rescan` revérifie les archives, et peut republier les fichiers incomplets.

## 5. Pollution : nettoyage et agrégation

`filtre_pollution.py` lit les Parquet en mémoire depuis S3. Contrôles de cohérence des colonnes, pays, polluant, unité, pas d'une heure et dates. Les règles suivantes sont celles du projet :

| Règle | Valeur |
|---|---|
| Fuseau EEA | UTC+1 fixe converti en UTC |
| Codes de validité conservés | 1, 2, 3, 4 |
| Bornes de plausibilité par heure (µg/m³) | NO₂ : -2 à 500 ; O₃ : -3 à 500 |
| Minimum d'heures valides par journée | 18 |
| O₃ : fenêtre glissante de 8 h | Au moins 6 heures valides par fenêtre, 18 fenêtres valides par jour pour le maximum |
| Capteurs signalés inactifs | Au-delà de 48 heures ; plus de 100 inactifs bloque le chargement |

Les petites valeurs négatives restant dans les bornes sont conservées : forcer toutes les valeurs négatives à zéro biaiserait les moyennes. Les heures futures et illisibles sont écartées. Les bornes sont des choix de nettoyage du projet, et non des seuils sanitaires.

Le NO₂ est utilisé sous forme de moyenne quotidienne. Pour O₃, le maximum journalier des moyennes glissantes sur 8 heures est calculé en plus de la moyenne quotidienne. Le contexte des sept heures précédentes peut être relu pour les jours ciblés, sans republier ces heures. Les clés des capteurs sont normalisées en codes de station.

### Chargement et rattrapage

En mode `quotidien`, le script compare les dates françaises présentes dans Neon au calendrier du 01/01/2013 jusqu'à hier UTC. Il traite les jours absents via E2a puis E1a pour les dates des années précédentes encore manquantes. Les journées déjà présentes ne sont pas relues systématiquement. Les écritures SQL utilisent des upserts sur les clés station/polluant/date ; aucune suppression de la table.

Limite : une journée contenant seulement des mesures de quelques stations ou d'un seul polluant n'est pas considérée comme absente. Une correction tardive d'une journée déjà chargée ne se propage pas systématiquement. Le mode complet peut être utilisé après analyse, mais implique davantage de transferts et de calcul.

## 6. Météo : chargement incrémental

`load_meteo.py` compare l'inventaire mensuel S3 à la table `suivi_meteo_s3`. Seuls les nouveaux CSV ou les ETag modifiés sont lus. Les jours incomplets, doublons et valeurs manquantes sont contrôlés, les petits débordements de calcul sont ramenés dans les bornes. La couverture des 66 villes et la continuité des dates sont vérifiées.

Le script compare les valeurs au format REAL de PostgreSQL, met à jour seulement les lignes différentes et enregistre les ETag dans la même transaction que les données. Un verrou sur le suivi et une nouvelle lecture des ETag évitent une mise à jour concurrente incohérente. Toute erreur annule la transaction.

```powershell
python src/load_meteo.py --dry-run   # Contrôle des CSV sans accès Neon
python src/load_meteo.py --rescan    # Revérifie tous les mois, sans suppression
```

## 7. Stations de mesure (maintenance manuelle)

`extract_metadata.py` récupère la version Zenodo de la table de référence. `maj_stations.py` sélectionne les stations françaises avec des coordonnées, les associe à la ville météo française la plus proche (distance géographique) et effectue des upserts dans `stations`.

Exécuter après le premier chargement météo ou après une nouvelle version des métadonnées. Contrôler d'abord avec `python src/maj_stations.py --dry-run`. Le seuil de 20 km est indicatif pour le rattachement : les notebooks et l'API l'utilisent pour retenir des stations assez proches de la ville.

Les stations sans métadonnées sont signalées ; leurs mesures sont conservées dans `mesures_journalieres` mais ne peuvent pas être rapprochées de la météo par ville. Pas de clé étrangère obligatoire pour cette relation logique.

## 8. Exploitation

[Cloud Run et Scheduler](cloud_run.md) lancent `pipeline.py`, qui appelle les scripts existants. Une extraction en échec ne bloque pas l'autre chaîne ; seul le chargement correspondant est ignoré. Les contrôles après chargement évaluent les trous de calendrier et les retards de publication ; Cloud Logging conserve l'historique (aucune table SQL d'audit supplémentaire). Les seuils de retard sont propres au projet : 2 jours pour EEA, 14 pour ERA5.

Les données S3 et Neon restent en place lors d'une erreur. Consulter séparément les bilans d'extraction et de chargement, corriger la cause et relancer.
