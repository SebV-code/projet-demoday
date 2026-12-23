# Dictionnaire des données Météorologiques — ERA5

## 1. Métadonnées générales

| Propriété | Description |
|---|---|
| Dataset | ERA5 – Données météorologiques |
| Source | Collection ECMWF/ERA5/HOURLY (réanalyse météo de l'ECMWF), via Google Earth Engine
| Format | CSV |
| Grain temporel | Journalier (UTC) |
| Grain géographique | Ville / coordonnées géographiques |
| Fréquence d'actualisation | ERA5 est publié avec un délai ; extraction hebdomadaire ou à la demande via `src/extract_meteo.py`, mois courant jusqu'au dernier jour complet pour les 66 villes françaises  |

## 2. Dictionnaire des variables

| Colonne | Type Pandas | Type PostgreSQL  | Unité | Description |
|---|---|---|---|---|
| `id` | int64 | BIGINT | — | Identifiant fixe de la ville |
| `countryCode` | object | VARCHAR(2) | — | Code pays |
| `cityName` | object | TEXT | — | Nom de la ville |
| `latitude` | float64 | DOUBLE PRECISION | ° | Latitude |
| `longitude` | float64 | DOUBLE PRECISION | ° | Longitude |
| `date_utc` | object | DATE | — | Date d'observation UTC |
| `temp_c` | float64 | REAL | °C | Température de l'air moyenne journalière (à 2m) |
| `temp_max_c` | float64 | REAL | °C | Température maximale journalière |
| `rh_pct` | float64 | REAL | % | Humidité relative, moyenne journalière |
| `wind_ms` | float64 | REAL | m/s | Vitesse du vent, moyenne journalière |
| `mslp_hpa` | float64 | REAL | hPa | Pression atmosphérique, moyenne journalière (ramenée au niveau de la mer) |
| `pblh_m` | float64 | REAL | m | Hauteur de la couche limite atmosphérique, moyenne journalière |
| `gust_ms` | float64 | REAL | m/s | Vitesse des rafales de vent, maximale journalière (à 10m) |
| `cloud_fraction` | float64 | REAL | 0–1 | Fraction de couverture nuageuse, moyenne journalière |
| `precip_mm` | float64 | REAL | mm | Précipitations, Somme journalière |
| `solar_mj_m2` | float64 | REAL | MJ/m² | Énergie du rayonnement solaire par unité de surface, Somme journalière |
| `hours_in_day` | int64 | SMALLINT | h | 	Nombre d'images horaires instantanées |
| `accum_hours` | int64 | SMALLINT | h | Nombre d'images horaires cumulatives |

## 3. Contrôle qualité du fichier

`id` n'est pas unique à l'échelle des enregistrements. La clé primaire composite proposée est :

```sql
PRIMARY KEY (id, date_utc)
```
Les identifiants historiques de [villes.csv](../data/reference/villes.csv) sont conservés. Les discontinuités de numérotation sont normales après le passage au périmètre France.