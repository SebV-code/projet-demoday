-- =============================================================================
-- schema.sql — Structure de la base PostgreSQL du projet (Neon)
--
-- Crée les 5 tables (4 tables métier et le suivi technique météo).
-- Utilisation : python src/init_db.py (depuis la racine du dépôt).
-- Peut aussi être exécuté dans l'éditeur SQL de Neon.
-- Idempotent : IF NOT EXISTS préserve les tables et les données existantes.
-- Source unique de la structure. Les scripts ETL ne créent plus de tables.
-- Ce script n'effectue ni migration destructive ni modification de données.
--
-- Ordre de création : villes d'abord, car stations et meteo_journaliere y font référence.
-- =============================================================================


-- Villes pour lesquelles la météo ERA5 est extraite (66 villes françaises actives, archives suisses admises)
-- Remplie par : src/load_meteo.py
CREATE TABLE IF NOT EXISTS villes (
    ville_id   SMALLINT PRIMARY KEY,
    nom_ville  TEXT NOT NULL,
    code_pays  CHAR(2) NOT NULL CHECK (code_pays IN ('FR', 'CH')),
    latitude   DOUBLE PRECISION NOT NULL,
    longitude  DOUBLE PRECISION NOT NULL
);


-- Météo journalière : une ligne par ville et par jour (UTC)
-- Remplie par : src/load_meteo.py
CREATE TABLE IF NOT EXISTS meteo_journaliere (
    ville_id        SMALLINT NOT NULL REFERENCES villes (ville_id),
    date_utc        DATE     NOT NULL,
    temp_c          REAL,
    temp_max_c      REAL,
    rh_pct          REAL CHECK (rh_pct BETWEEN 0 AND 100),
    wind_ms         REAL CHECK (wind_ms >= 0),
    gust_ms         REAL CHECK (gust_ms >= 0),
    mslp_hpa        REAL,
    pblh_m          REAL CHECK (pblh_m >= 0),
    cloud_fraction  REAL CHECK (cloud_fraction BETWEEN 0 AND 1),
    precip_mm       REAL CHECK (precip_mm >= 0),
    solar_mj_m2     REAL CHECK (solar_mj_m2 >= 0),
    PRIMARY KEY (ville_id, date_utc)
);


-- Derniers CSV validés par load_meteo.py
CREATE TABLE IF NOT EXISTS suivi_meteo_s3 (
    cle TEXT PRIMARY KEY,
    etag TEXT NOT NULL
);

-- Stations de mesure, rattachées à la ville météo la plus proche
-- Remplie par : src/maj_stations.py
CREATE TABLE IF NOT EXISTS stations (
    station_code       TEXT PRIMARY KEY,
    code_pays          CHAR(2) NOT NULL CHECK (code_pays IN ('FR', 'CH')),
    type_station       TEXT,
    zone               TEXT,
    latitude           DOUBLE PRECISION NOT NULL,
    longitude          DOUBLE PRECISION NOT NULL,
    ville_id           SMALLINT NOT NULL REFERENCES villes (ville_id),
    distance_ville_km  REAL NOT NULL CHECK (distance_ville_km >= 0)
);


-- Indicateurs journaliers de pollution : une ligne par station, polluant et jour (UTC)
-- Remplie par : src/filtre_pollution.py
-- Pas de clé étrangère vers stations, volontairement : 17 stations ont des mesures
-- mais pas de métadonnées, et leurs mesures sont conservées (voir docs/base_de_donnees.md).
CREATE TABLE IF NOT EXISTS mesures_journalieres (
    station_code              TEXT NOT NULL,
    code_pays                 TEXT NOT NULL,
    polluant                  TEXT NOT NULL,
    date                      DATE NOT NULL,
    moyenne                   DOUBLE PRECISION NOT NULL,
    max_moyenne_glissante_8h  DOUBLE PRECISION,   -- O3 seulement (vide pour le NO2)
    PRIMARY KEY (station_code, polluant, date)
);