# Dictionnaire des données Qualité de l'air — EEA

## 1. Métadonnées générales

| Propriété | Description |
|---|---|
| Dataset | EEA – Mesures de qualité de l'air ; jeu vérifié E1a (dataset 2) et jeu récent E2a (dataset 1) |
| Source | Agence européenne pour l'environnement (EEA), via son service de téléchargement |
| Format | Parquet |
| Grain temporel | Horaire; timestamps sans fuseau enregistré |
| Grain géographique | Point de mesure |
| Fréquence d'actualisation | Hebdomadaire ou à la demande par `src/extract_eea.py` ; archives E1a déjà présentes conservées, E2a vérifiés avec ETag et SHA-256 |
| Emplacement S3 | `data/raw/FR/` (E1a) et `data/raw/eea_non_verifiees/FR/` (E2a) |

## 2. Dictionnaire des variables

| Colonne | Type Pandas | Type PostgreSQL | Unité | Description |
|---|---|---|---|---|
| `Samplingpoint` | str | TEXT | — | Identifiant du point de mesure EEA. Permet de relier les observations aux métadonnées. |
| `Pollutant` | int32 | INTEGER | — | Code du polluant EEA : `7` = O3  ; `8` = NO2 |
| `Start` | datetime64[ns] | TIMESTAMP WITHOUT TIME ZONE | — | Début de l'intervalle de mesure. (UTC+1 selon sa documentation) |
| `End` | datetime64[ns] | TIMESTAMP WITHOUT TIME ZONE | — | Fin de l'intervalle de mesure ; toujours une heure après `Start` dans ce fichier. |
| `Value` | object (decimal.Decimal) | NUMERIC(38,18) | µg/m³, selon `Unit` | Concentration du polluant. Exemple : `63.5`. Interpréter avec `Validity` ; `-999` signale ici une valeur invalide ou manquante. |
| `Unit` | str | TEXT | — | Unité de concentration ; `ug.m-3` dans ce fichier, soit µg/m³. |
| `AggType` | str | TEXT | — | Type d'intervalle d'observation ; `hour` (horaire) dans ce fichier. |
| `Validity` | int32 | INTEGER | — | Validité de la mesure : `1` = valide ; `-1` = invalide ou manquante. Les autres fichiers peuvent contenir `2` ou `3` : mesures valides sous limite de détection. |
| `Verification` | int32 | INTEGER | — | Statut de vérification : `1` = vérifié ; `2` = vérification préliminaire ; `3` = non vérifié. Seul `1` est présent ici. |
| `ResultTime` | datetime64[ns] | TIMESTAMP WITHOUT TIME ZONE | — | Date de génération de l'information du fichier ayant transmis les données, distincte de la date de mesure. |
| `DataCapture` | object (decimal.Decimal si renseigné) | NUMERIC(38,18) | % | Pourcentage du temps couvert par un échantillonnage ou une observation. Entièrement vide dans ce fichier. |
| `FkObservationLog` | str | TEXT | — | Référence technique interne EEA au journal d'observation. Deux UUID distincts dans ce fichier ; ce n'est pas un identifiant de station. |

Les types Pandas sont ceux observés lors de la lecture et peuvent varier selon la version. Les types PostgreSQL sont **proposés**, sans présumer qu'une table existe. `Value` et `DataCapture` sont stockés en `decimal128(38,18)` dans le Parquet ; les dates en `timestamp[ns]`. PostgreSQL conserve les timestamps à la microseconde, contre la nanoseconde pour ces types Parquet.

## 3. Contrôle qualité du fichier

`Samplingpoint` n'est pas unique à l'échelle des enregistrements. La clé primaire composite proposée est :

```sql
PRIMARY KEY ("Samplingpoint", "Pollutant", "Start", "End", "AggType")
```

Définitions métier : [guide de téléchargement EEA](https://eeadmz1-downloads-webapp.azurewebsites.net/content/documentation/How_To_Downloads.pdf), [guide de reporting EEA pour la validité et la vérification](https://www.eionet.europa.eu/aqportal/doc/IPR%20guidance_2.0.1_final.pdf) et [guide des vocabulaires EEA](https://www.eionet.europa.eu/aqportal/doc/UserGuide2_AQD_XML_v3.4.1.pdf). Les statistiques proviennent du fichier local.
