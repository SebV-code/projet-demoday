"""
maj_stations.py — Table des stations de mesure dans Neon, avec leur ville de rattachement.

Entrées :
  - S3 : data/raw/metadata/EEA_stations_meta_table.parquet (métadonnées Zenodo, déposées par extract_metadata.py)
  - Neon : la table villes (66 villes françaises de la météo, chargée par load_meteo.py)
  - S3 : les noms des fichiers de mesures EEA, uniquement pour le bilan (stations mesurées sans métadonnées)

Sortie : la table stations de Neon, une ligne par station :
  station_code (clé), code_pays, type_station, zone, latitude, longitude,
  ville_id (ville de la météo la plus proche) et distance_ville_km.

Chaque station est rattachée à la ville la plus proche, quelle que soit la distance.
La distance est enregistrée : la distance maximale acceptable (par exemple 20 km)
s'applique ensuite dans les requêtes ou la vue SQL, ce qui permet de la changer
sans relancer ce script.

Écriture par mise à jour par clé (INSERT ... ON CONFLICT DO UPDATE), dans une seule transaction :
  - une station nouvelle est ajoutée ;
  - une station déjà présente est mise à jour ;
  - aucune station n'est supprimée (son historique de mesures peut y faire référence).

À lancer une fois, puis à chaque nouvelle version du fichier des stations.
Prérequis : la table villes doit exister (lancer load_meteo.py avant).

Lancement, depuis la racine du repo :
    python src/maj_stations.py              # calcul + écriture dans Neon
    python src/maj_stations.py --dry-run    # calcul et contrôles seulement, sans toucher à la base
"""

import argparse

import numpy as np
import pandas as pd
from sqlalchemy import text

from db_utils import connecter_db
from s3_utils import connecter_s3, lister_cles, lire_parquet_s3
from config import CLE_METADONNEES, PAYS, PREFIXES_EEA

PREFIXES_MESURES = [prefixe + PAYS + "/" for prefixe in PREFIXES_EEA.values()]
RAYON_INDICATIF_KM = 20   # seulement pour le bilan : le filtrage se fait dans les requêtes

# Colonnes du fichier Zenodo → colonnes de la table stations
RENOMMAGE = {
    "Air.Quality.Station.EoI.Code": "station_code",
    "Countrycode": "code_pays",
    "Station.Type": "type_station",
    "Station.Area": "zone",
    "Latitude": "latitude",
    "Longitude": "longitude",
}

# Même définition que dans sql/schema.sql : toute modification doit être faite aux deux endroits
SQL_CREATION = """
CREATE TABLE IF NOT EXISTS stations (
    station_code       TEXT PRIMARY KEY,
    code_pays          CHAR(2) NOT NULL CHECK (code_pays IN ('FR', 'CH')),
    type_station       TEXT,
    zone               TEXT,
    latitude           DOUBLE PRECISION NOT NULL,
    longitude          DOUBLE PRECISION NOT NULL,
    ville_id           SMALLINT NOT NULL REFERENCES villes (ville_id),
    distance_ville_km  REAL NOT NULL CHECK (distance_ville_km >= 0)
)
"""

SQL_UPSERT = """
INSERT INTO stations (station_code, code_pays, type_station, zone,
                      latitude, longitude, ville_id, distance_ville_km)
VALUES (:station_code, :code_pays, :type_station, :zone,
        :latitude, :longitude, :ville_id, :distance_ville_km)
ON CONFLICT (station_code) DO UPDATE SET
    code_pays         = EXCLUDED.code_pays,
    type_station      = EXCLUDED.type_station,
    zone              = EXCLUDED.zone,
    latitude          = EXCLUDED.latitude,
    longitude         = EXCLUDED.longitude,
    ville_id          = EXCLUDED.ville_id,
    distance_ville_km = EXCLUDED.distance_ville_km
WHERE stations.code_pays = 'FR'
"""


# ---------------------------------------------------------------------------
# 1. Lecture des données
# ---------------------------------------------------------------------------

def lire_metadonnees(s3, bucket):
    """Lit le fichier Zenodo depuis S3 et garde les stations françaises."""
    meta = lire_parquet_s3(s3, bucket, CLE_METADONNEES)
    print(f"Métadonnées : {len(meta)} stations au total")

    manquantes = [c for c in RENOMMAGE if c not in meta.columns]
    if manquantes:
        raise ValueError("colonnes absentes du fichier Zenodo : " + ", ".join(manquantes))

    stations = meta[list(RENOMMAGE)].rename(columns=RENOMMAGE)
    stations = stations[stations["code_pays"].eq(PAYS)]

    sans_coordonnees = stations[["latitude", "longitude"]].isna().any(axis=1)
    print(f"Stations FR : {len(stations)}, dont {sans_coordonnees.sum()} sans coordonnées (écartées)")
    stations = stations[~sans_coordonnees]

    doublons = stations.duplicated(subset="station_code")
    if doublons.any():
        print(f"Codes de station en double écartés : {doublons.sum()}")
    return stations[~doublons].reset_index(drop=True)


def lire_villes(engine):
    """Lit les villes de la météo dans Neon (table villes)."""
    # Une station frontalière française doit désormais être rattachée
    # à une ville française, même si Genève est plus proche.
    villes = pd.read_sql("""
        SELECT ville_id, nom_ville, latitude, longitude
        FROM villes WHERE code_pays = 'FR' ORDER BY ville_id
    """, engine)
    if villes.empty:
        raise ValueError("Aucune ville française. Lancer load_meteo.py.")
    return villes


def codes_stations_mesurees(s3, bucket):
    """Codes des stations qui ont des fichiers de mesures dans S3.

    SPO-FR01016_8.parquet → FR01016 ; SPO-CH0048A_00007_100.parquet → CH0048A
    (même règle que dans filtre_pollution.py).
    """
    codes = set()
    for prefixe in PREFIXES_MESURES:
        for cle in lister_cles(s3, bucket, prefixe):
            if cle.endswith(".parquet"):
                nom = cle.split("/")[-1]
                codes.add(nom.replace("SPO-", "").split("_")[0])
    return codes


# ---------------------------------------------------------------------------
# 2. Rattachement à la ville la plus proche
# ---------------------------------------------------------------------------

def distance_km(lat1, lon1, lat2, lon2):
    """Distance à vol d'oiseau (formule de haversine), en km. Fonctionne avec des tableaux numpy."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * np.arcsin(np.sqrt(a))


def rattacher(stations, villes):
    """Ajoute à chaque station la ville la plus proche (ville_id) et la distance en km."""
    ids = []
    distances = []
    latitudes = villes["latitude"].to_numpy()
    longitudes = villes["longitude"].to_numpy()
    # Une station à la fois, mais les 66 distances sont calculées ensemble.
    # argmin donne une position dans le tableau, pas un identifiant Neon.
    for station in stations.itertuples():
        km = distance_km(station.latitude, station.longitude, latitudes, longitudes)
        position = km.argmin()
        ids.append(int(villes["ville_id"].iloc[position]))
        distances.append(round(float(km[position]), 2))

    stations = stations.copy()
    stations["ville_id"] = ids
    stations["distance_ville_km"] = distances
    return stations


# ---------------------------------------------------------------------------
# 3. Contrôles et bilan
# ---------------------------------------------------------------------------

def controler(stations, villes):
    """Vérifie la table avant écriture. Lève une erreur si un contrôle échoue."""
    if stations.empty or not stations["station_code"].str.startswith("FR", na=False).all():
        raise ValueError("codes de station français attendus")
    if not stations["station_code"].is_unique:
        raise ValueError("code de station en double")
    if not stations["code_pays"].eq(PAYS).all():
        raise ValueError("code pays inattendu")
    if not stations["latitude"].between(-90, 90).all():
        raise ValueError("latitude impossible")
    if not stations["longitude"].between(-180, 180).all():
        raise ValueError("longitude impossible")
    if not stations["ville_id"].isin(villes["ville_id"]).all():
        raise ValueError("ville inconnue")
    if not (stations["distance_ville_km"] >= 0).all():
        raise ValueError("distance négative")
    print(f"Contrôles OK : {len(stations)} stations")


def afficher_bilan(stations, codes_mesures):
    """Résume le rattachement et le lien avec les fichiers de mesures."""
    proches = stations["distance_ville_km"] <= RAYON_INDICATIF_KM
    print(f"Stations à moins de {RAYON_INDICATIF_KM} km d'une ville : {proches.sum()} sur {len(stations)}")
    print("Types de station :", stations["type_station"].value_counts().to_dict())

    avec_mesures = stations["station_code"].isin(codes_mesures)
    print(f"Stations avec des fichiers de mesures dans S3 : {avec_mesures.sum()}")
    sans_meta = sorted(codes_mesures - set(stations["station_code"]))
    if sans_meta:
        print(f"Stations mesurées mais absentes des métadonnées ({len(sans_meta)}) : " + ", ".join(sans_meta))


# ---------------------------------------------------------------------------
# 4. Écriture dans Neon
# ---------------------------------------------------------------------------

def ecrire(engine, stations):
    """Écrit les stations dans Neon (mise à jour par clé, aucune suppression), en une transaction."""
    lignes = stations[[
        "station_code", "code_pays", "type_station", "zone",
        "latitude", "longitude", "ville_id", "distance_ville_km",
    ]].astype(object).where(stations.notna(), None)   # NaN → NULL pour PostgreSQL

    with engine.begin() as conn:
        conn.execute(text(SQL_CREATION))
        avant = conn.execute(text("SELECT COUNT(*) FROM stations")).scalar()
        conn.execute(text(SQL_UPSERT), lignes.to_dict(orient="records"))
        apres = conn.execute(text("SELECT COUNT(*) FROM stations")).scalar()

    print(f"stations : {apres - avant} ajoutée(s), {len(lignes) - (apres - avant)} mise(s) à jour, "
          f"{apres} au total dans la table")


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Mise à jour de la table des stations dans Neon")
    parser.add_argument("--dry-run", action="store_true",
                        help="calculer et contrôler sans écrire dans la base")
    args = parser.parse_args()

    s3, bucket = connecter_s3()
    engine = connecter_db()

    try:
        stations = lire_metadonnees(s3, bucket)
        villes = lire_villes(engine)
        print(f"Villes de la météo : {len(villes)}")

        stations = rattacher(stations, villes)
        controler(stations, villes)
        afficher_bilan(stations, codes_stations_mesurees(s3, bucket))

        if args.dry_run:
            print("Mode --dry-run : aucune écriture dans la base.")
        else:
            ecrire(engine, stations)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
