# Base de données PostgreSQL (Neon)

Le fichier [`sql/schema.sql`](../sql/schema.sql) est la **seule source de vérité** pour les définitions de tables, clés et contraintes. Il contient quatre tables métier et une table technique de suivi météo.

## Diagramme relationnel

```mermaid
erDiagram
    villes ||--o{ meteo_journaliere : "ville_id"
    villes ||--o{ stations : "ville_id"
    stations |o..o{ mesures_journalieres : "station_code (relation logique)"
    villes {
        smallint ville_id PK
        text nom_ville
        char code_pays
    }
    meteo_journaliere {
        smallint ville_id PK, FK
        date date_utc PK
    }
    stations {
        text station_code PK
        smallint ville_id FK
        real distance_ville_km
    }
    mesures_journalieres {
        text station_code PK
        text polluant PK
        date date PK
        double moyenne
        double max_moyenne_glissante_8h
    }
    suivi_meteo_s3 {
        text cle PK
        text etag
    }
```

[Diagramme DBML](schema_bdd.dbml) · [Schéma métier historique](images/schema_bdd.svg). La relation stations–mesures est volontairement logique, sans contrainte de clé étrangère, pour conserver des mesures de stations sans métadonnées.

| Table | Grain | Clé primaire | Alimentée par |
|---|---|---|---|
| `villes` | Ville météo | ville_id | load_meteo.py |
| `meteo_journaliere` | Ville × date UTC | ville_id, date_utc | load_meteo.py |
| `stations` | Station | station_code | maj_stations.py |
| `mesures_journalieres` | Station × polluant × date UTC | station_code, polluant, date | filtre_pollution.py |
| `suivi_meteo_s3` | Fichier mensuel S3 | cle | load_meteo.py |

Les dix variables météo, coordonnées, types, unités et bornes sont détaillés dans le [dictionnaire ERA5](dictionnaire_donnees_era5.md) et le SQL. Les anciennes lignes CH restent autorisées par les contraintes, tandis que tous les nouveaux traitements filtrent FR.

## Initialisation

Pour une nouvelle base, configurer `DATABASE_URL` vers la bonne base dans `.env` :

```powershell
python src/init_db.py
```

Le script exécute les instructions `CREATE TABLE IF NOT EXISTS` dans une transaction. Il peut être relancé sans effacer les données. Une table existante n'est pas modifiée par ce script : toute évolution de structure exige une migration explicite. Les scripts ETL ne créent plus de tables. L'initialisation n'est pas exécutée à chaque actualisation Cloud Run.

Voir le [pipeline](pipeline.md) pour la reconstruction des données à partir de S3 ou des sources.

## Contrôles en SQL (éditeur Neon)

```sql
SELECT code_pays, COUNT(*) AS nb_villes FROM villes GROUP BY code_pays;

SELECT MIN(date_utc), MAX(date_utc), COUNT(*)
FROM meteo_journaliere JOIN villes USING (ville_id)
WHERE code_pays = 'FR';

SELECT polluant, MIN(date), MAX(date), COUNT(*)
FROM mesures_journalieres
WHERE code_pays = 'FR'
GROUP BY polluant;

SELECT COUNT(*) AS fichiers_meteo_suivis FROM suivi_meteo_s3;

SELECT DISTINCT m.station_code
FROM mesures_journalieres m
LEFT JOIN stations s USING (station_code)
WHERE m.code_pays = 'FR' AND s.station_code IS NULL;
```

Les jointures utilisent `mesures_journalieres.station_code = stations.station_code`, puis `stations.ville_id = villes.ville_id`, et `meteo_journaliere` par ville et date. Les dates météo et pollution sont en UTC. Les stations sans métadonnées ne sont pas perdues ; elles ne peuvent simplement pas être reliées à une ville.

## Traçabilité

Les ETag météo sont un état technique nécessaire au chargement incrémental, pas un journal d'exécution. L'historique des actualisations est dans Cloud Logging. L'ancienne table `historique_actualisations`, si elle existe, reste intacte mais n'est plus utilisée.
