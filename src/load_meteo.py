"""
load_meteo.py — Nettoyage de la météo ERA5 (S3) et chargement dans la base Neon.

Entrée  : les CSV mensuels de S3, era5_AAAA_MM.csv (France ou archives mixtes) (produits par extract_meteo.py)
Sortie : villes, meteo_journaliere et suivi_meteo_s3 (ETag par fichier).

Seuls les CSV nouveaux ou modifiés sont téléchargés. Après nettoyage, seuls
les relevés nouveaux ou corrigés sont envoyés à Neon. La validation de la
couverture et la mise à jour des ETag font partie de la même transaction.

Règles de nettoyage :
  - on ne garde que les jours complets : hours_in_day == 24 et accum_hours == 24
    (le dernier jour disponible d'ERA5 est souvent incomplet) ;
  - on supprime les doublons (même ville, même jour) ;
  - on écarte les lignes dont une valeur météo est manquante ;
  - on corrige les petits débordements dus aux calculs (ex. humidité à 100,02 %) :
    humidité ramenée dans [0, 100], nuages dans [0, 1], valeurs physiques positives >= 0.

Les tables sont créées si elles n'existent pas, avec la même définition que sql/schema.sql.

Lancement, depuis la racine du repo :
    python src/load_meteo.py              # nettoyage + chargement
    python src/load_meteo.py --rescan     # revérifier tous les CSV sans supprimer de lignes
    python src/load_meteo.py --dry-run    # nettoyage et contrôles seulement, sans toucher à la base
"""

import argparse

import pandas as pd
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from db_utils import connecter_db
from s3_utils import connecter_s3, inventaire_meteo, lire_csv_fr
from config import FICHIER_VILLES, ARCHIVES

IDS_FR = set(pd.read_csv(FICHIER_VILLES)["id"])

COLONNES_METEO = [
    "temp_c", "temp_max_c", "rh_pct", "wind_ms", "gust_ms", "mslp_hpa",
    "pblh_m", "cloud_fraction", "precip_mm", "solar_mj_m2",
]

# Variables physiquement positives ou nulles
COLONNES_POSITIVES = ["wind_ms", "gust_ms", "pblh_m", "precip_mm", "solar_mj_m2"]

# Même définition que dans sql/schema.sql : toute modification doit être faite aux deux endroits
SQL_CREATION = """
CREATE TABLE IF NOT EXISTS villes (
    ville_id       SMALLINT PRIMARY KEY,
    nom_ville      TEXT NOT NULL,
    code_pays      CHAR(2) NOT NULL CHECK (code_pays IN ('FR', 'CH')),
    latitude       DOUBLE PRECISION NOT NULL,
    longitude      DOUBLE PRECISION NOT NULL
);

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

CREATE TABLE IF NOT EXISTS suivi_meteo_s3 (
    cle TEXT PRIMARY KEY,
    etag TEXT NOT NULL
);
"""

SQL_UPSERT_VILLE = """
INSERT INTO villes (ville_id, nom_ville, code_pays, latitude, longitude)
VALUES (:ville_id, :nom_ville, :code_pays, :latitude, :longitude)
ON CONFLICT (ville_id) DO UPDATE SET
    nom_ville    = EXCLUDED.nom_ville,
    code_pays    = EXCLUDED.code_pays,
    latitude     = EXCLUDED.latitude,
    longitude    = EXCLUDED.longitude
WHERE (villes.nom_ville, villes.code_pays, villes.latitude, villes.longitude)
   IS DISTINCT FROM (EXCLUDED.nom_ville, EXCLUDED.code_pays, EXCLUDED.latitude, EXCLUDED.longitude);
"""


# ---------------------------------------------------------------------------
# 1. Lecture depuis S3
# ---------------------------------------------------------------------------

def inventaire(s3, bucket):
    fichiers = inventaire_meteo(s3, bucket)
    verifier(bool(fichiers), "aucun CSV météo dans S3")
    return dict(fichiers.values())


def lire_meteo_s3(s3, bucket, fichiers):
    morceaux = []
    for cle, etag in sorted(fichiers.items()):
        df = lire_csv_fr(s3, bucket, cle, etag)
        dates = pd.to_datetime(df["date_utc"])
        verifier(not df.empty and dates.dt.strftime("era5_%Y_%m.csv").eq(
            cle.split("/")[-1]).all(), f"dates incohérentes dans {cle}")
        morceaux.append(df)
    return pd.concat(morceaux, ignore_index=True)


# ---------------------------------------------------------------------------
# 2. Nettoyage
# ---------------------------------------------------------------------------

def nettoyer(meteo):
    """Applique les règles de nettoyage et affiche ce qui a été écarté ou corrigé."""
    df = meteo.copy()
    df["date_utc"] = pd.to_datetime(df["date_utc"]).dt.date

    # Jours complets uniquement
    complets = (df["hours_in_day"] == 24) & (df["accum_hours"] == 24)
    print(f"Jours incomplets écartés : {(~complets).sum()}")
    df = df[complets]

    # Doublons (même ville, même jour)
    doublons = df.duplicated(subset=["id", "date_utc"])
    print(f"Doublons écartés : {doublons.sum()}")
    df = df[~doublons]

    # Valeurs manquantes
    manquantes = df[COLONNES_METEO].isna().any(axis=1)
    print(f"Lignes avec une valeur manquante écartées : {manquantes.sum()}")
    df = df[~manquantes].copy()

    # Petits débordements de calcul : on les ramène dans les bornes physiques
    corrections = {
        "rh_pct": ((df["rh_pct"] < 0) | (df["rh_pct"] > 100)).sum(),
        "cloud_fraction": ((df["cloud_fraction"] < 0) | (df["cloud_fraction"] > 1)).sum(),
    }
    df["rh_pct"] = df["rh_pct"].clip(0, 100)
    df["cloud_fraction"] = df["cloud_fraction"].clip(0, 1)
    for colonne in COLONNES_POSITIVES:
        corrections[colonne] = (df[colonne] < 0).sum()
        df[colonne] = df[colonne].clip(lower=0)
    corrigees = {c: int(n) for c, n in corrections.items() if n > 0}
    print("Valeurs ramenées dans les bornes :", corrigees if corrigees else "aucune")

    print(f"Après nettoyage : {len(df)} lignes")
    return df


def separer_tables(df):
    """Construit les deux tables à charger : villes et météo journalière."""
    villes = (
        df[["id", "cityName", "countryCode", "latitude", "longitude"]]
        .drop_duplicates(subset="id")
        .rename(columns={"id": "ville_id", "cityName": "nom_ville", "countryCode": "code_pays"})
        .sort_values("ville_id")
        .reset_index(drop=True)
    )
    meteo = (
        df[["id", "date_utc"] + COLONNES_METEO]
        .rename(columns={"id": "ville_id"})
        .sort_values(["ville_id", "date_utc"])
        .reset_index(drop=True)
    )
    return villes, meteo


# ---------------------------------------------------------------------------
# 3. Contrôles de qualité
# ---------------------------------------------------------------------------

def verifier(condition, message):
    """Lève une erreur si la condition est fausse.

    Remplace assert, qui est ignoré quand Python est lancé avec l'option -O.
    """
    if not condition:
        raise ValueError(f"Contrôle échoué : {message}")


def controler(villes, meteo):
    """Vérifie les données avant chargement. Lève une erreur si un contrôle échoue."""
    verifier(not meteo.empty, "aucun relevé complet")
    verifier(set(villes["ville_id"]) == IDS_FR, "liste des villes françaises incomplète")
    verifier(villes["ville_id"].is_unique, "identifiant de ville en double")
    verifier(set(villes["code_pays"]) == {"FR"}, "code pays inattendu")
    verifier(not meteo.duplicated(subset=["ville_id", "date_utc"]).any(), "doublon ville/jour")
    verifier(set(meteo["ville_id"]) <= set(villes["ville_id"]), "ville inconnue dans la météo")
    verifier(meteo[COLONNES_METEO].notna().all().all(), "valeur manquante")
    verifier(meteo["rh_pct"].between(0, 100).all(), "humidité hors [0, 100]")
    verifier(meteo["cloud_fraction"].between(0, 1).all(), "couverture nuageuse hors [0, 1]")
    verifier((meteo[COLONNES_POSITIVES] >= 0).all().all(), "valeur négative")
    verifier(meteo["temp_c"].between(-50, 50).all(), "température moyenne hors [-50, 50] °C")

    # Deux mois corrigés peuvent être séparés par des mois inchangés.
    for mois, groupe in meteo.groupby(pd.to_datetime(meteo["date_utc"]).dt.to_period("M")):
        verifier(groupe["ville_id"].nunique() == len(villes), f"ville absente en {mois}")
        verifier_couverture(groupe.groupby("ville_id")["date_utc"].agg(["min", "max", "count"]))
    print(f"Contrôles OK pour {len(villes)} villes et {len(meteo)} relevés.")


def verifier_couverture(stats):
    verifier(stats["min"].nunique() == 1 and stats["max"].nunique() == 1,
             "périodes différentes selon les villes")
    jours = (stats["max"].iloc[0] - stats["min"].iloc[0]).days + 1
    verifier(stats["count"].eq(jours).all(), "jour manquant pour au moins une ville")


# ---------------------------------------------------------------------------
# 4. Chargement dans la base
# ---------------------------------------------------------------------------

def differences(conn, meteo):
    """Comparer à la précision REAL de Neon, seulement sur les mois concernés."""
    # Une seule lecture pour une reprise de tout l’historique, une par mois
    # pour des corrections isolées. Les mesures suisses restent hors comparaison.
    requete = text("""
        SELECT m.* FROM meteo_journaliere m JOIN villes v ON v.ville_id=m.ville_id
        WHERE v.code_pays='FR' AND m.date_utc >= :debut AND m.date_utc < :fin
    """)
    mois = pd.PeriodIndex(meteo["date_utc"], freq="M").unique().sort_values()
    plages = []
    for periode in mois:
        debut = periode.start_time.date()
        fin = (periode + 1).start_time.date()
        if plages and plages[-1]["fin"] == debut:
            plages[-1]["fin"] = fin
        else:
            plages.append({"debut": debut, "fin": fin})
    ancien = pd.concat([pd.read_sql(requete, conn, params=plage) for plage in plages])
    if ancien.empty:
        return meteo
    ancien["date_utc"] = pd.to_datetime(ancien["date_utc"]).dt.date
    cles = ["ville_id", "date_utc"]
    source = meteo.set_index(cles)[COLONNES_METEO]
    cible = ancien.set_index(cles)[COLONNES_METEO]
    verifier(cible.index.isin(source.index).all(), "relevés déjà chargés absents des CSV")
    # PostgreSQL stocke ces variables en REAL (32 bits). Sans conversion,
    # les arrondis pourraient provoquer de fausses corrections à chaque passage.
    different = source.astype("float32").ne(cible.reindex(source.index).astype("float32"))
    return meteo.loc[different.any(axis=1).to_numpy()]


def upsert(table, conn, keys, data_iter):
    """Convertir le lot fourni par Pandas en une requête PostgreSQL."""
    lignes = [dict(zip(keys, row)) for row in data_iter]
    requete = insert(table.table).values(lignes)
    # EXCLUDED représente la ligne proposée quand la clé existe déjà.
    conn.execute(requete.on_conflict_do_update(
        index_elements=["ville_id", "date_utc"],
        set_={c: requete.excluded[c] for c in COLONNES_METEO},
    ))


def lire_suivi(conn):
    """Dernière version de chaque fichier dont le chargement a été validé."""
    return dict(conn.execute(text("SELECT cle, etag FROM suivi_meteo_s3")).all())


def choisir_fichiers(fichiers, historique, rescan):
    # Une archive mixte peut être remplacée par une version FR du même mois.
    noms = {cle.split("/")[-1] for cle in fichiers}
    for cle in historique:
        verifier(cle in fichiers or (cle.startswith(ARCHIVES) and cle.split("/")[-1] in noms),
                 f"CSV précédemment chargé absent de S3 : {cle}")
    lot = {}
    for cle, etag in fichiers.items():
        if rescan or historique.get(cle) != etag:
            lot[cle] = etag
    return lot


def preparer_lot(s3, bucket, fichiers, historique, lot):
    """Les téléchargements et le nettoyage se déroulent hors transaction."""
    dernier = max(fichiers, key=lambda cle: cle.split("/")[-1])
    propre = nettoyer(lire_meteo_s3(s3, bucket, lot))
    if propre.empty:
        verifier(len(lot) == 1 and dernier in lot and dernier not in historique,
                 "aucun relevé complet dans le lot")
        print("Aucun jour complet, nouvel essai au prochain lancement.")
        return None
    mois_valides = set(pd.to_datetime(propre["date_utc"]).dt.strftime("era5_%Y_%m.csv"))
    for cle in list(lot):
        if cle.split("/")[-1] not in mois_valides:
            verifier(cle not in historique and cle == dernier,
                     f"aucun relevé complet dans {cle}")
            # Un nouveau mois peut débuter par un jour encore incomplet.
            del lot[cle]
    villes, meteo = separer_tables(propre)
    controler(villes, meteo)
    return villes, meteo


def enregistrer(conn, villes, meteo, lot):
    """Les données et les ETag sont validés ensemble ou annulés ensemble."""
    delta = differences(conn, meteo)
    # Un identifiant déjà attribué à un autre pays signale un référentiel erroné.
    autres = conn.execute(text("SELECT ville_id FROM villes WHERE code_pays <> 'FR'")).scalars()
    verifier(IDS_FR.isdisjoint(autres), "identifiant de ville déjà utilisé hors France")
    conn.execute(text(SQL_UPSERT_VILLE), villes.to_dict(orient="records"))
    if not delta.empty:
        delta.to_sql("meteo_journaliere", conn, if_exists="append", index=False,
                     method=upsert, chunksize=2000)

    stats = pd.read_sql(text("""
        SELECT ville_id, MIN(date_utc) AS min, MAX(date_utc) AS max, COUNT(*) AS count
        FROM meteo_journaliere JOIN villes USING(ville_id) WHERE code_pays='FR' GROUP BY ville_id
    """), conn, parse_dates=["min", "max"])
    verifier(set(stats["ville_id"]) == set(villes["ville_id"]), "liste des villes incomplète")
    verifier_couverture(stats)
    conn.execute(text("""
        INSERT INTO suivi_meteo_s3 (cle, etag) VALUES (:cle, :etag)
        ON CONFLICT (cle) DO UPDATE SET etag = EXCLUDED.etag
    """), [{"cle": k, "etag": v} for k, v in lot.items()])
    return len(delta)


def synchroniser(engine, s3, bucket, rescan=False):
    fichiers = inventaire(s3, bucket)
    with engine.begin() as conn:
        for instruction in SQL_CREATION.split(";"):
            if instruction.strip():
                conn.execute(text(instruction))
        historique = lire_suivi(conn)
        contient_meteo = conn.execute(text("""
            SELECT EXISTS (SELECT 1 FROM meteo_journaliere
                           JOIN villes USING(ville_id) WHERE code_pays='FR')
        """)).scalar()

    lot = choisir_fichiers(fichiers, historique, rescan or not contient_meteo)
    print(f"{len(lot)} CSV à lire sur {len(fichiers)}.")
    if not lot:
        return 0

    tables = preparer_lot(s3, bucket, fichiers, historique, lot)
    if tables is None:
        return 0
    villes, meteo = tables
    with engine.begin() as conn:
        # Deux tâches GitHub peuvent se chevaucher. La seconde doit vérifier
        # que la première n’a pas déjà publié une version plus récente.
        conn.execute(text("LOCK TABLE suivi_meteo_s3 IN SHARE ROW EXCLUSIVE MODE"))
        verifier(lire_suivi(conn) == historique, "chargement concurrent, relancer le script")
        return enregistrer(conn, villes, meteo, lot)


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Nettoyage et chargement de la météo ERA5 dans Neon")
    parser.add_argument("--dry-run", action="store_true",
                        help="nettoyer et contrôler sans écrire dans la base")
    parser.add_argument("--rescan", action="store_true", help="revérifier tous les CSV")
    args = parser.parse_args()
    s3, bucket = connecter_s3()
    if args.dry_run:
        brut = lire_meteo_s3(s3, bucket, inventaire(s3, bucket))
        villes, meteo = separer_tables(nettoyer(brut))
        controler(villes, meteo)
        verifier_couverture(meteo.groupby("ville_id")["date_utc"].agg(["min", "max", "count"]))
        print("Mode --dry-run : tous les CSV vérifiés sans connexion à Neon.")
        return

    engine = connecter_db()
    try:
        nb = synchroniser(engine, s3, bucket, args.rescan)
        print(f"Chargement validé, {nb} relevés ajoutés ou corrigés.")
        return nb
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
