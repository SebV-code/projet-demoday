"""
filtre_pollution.py
Traitement des données brutes EEA (NO2 et O3, France) vers Neon.

Deux modes, choisis par la variable MODE (section Réglages) :
- "complet" : lancé une seule fois, traite tout l'historique (E1a 2013-2025
  + E2a de l'année en cours), insère ou corrige les journées disponibles ;
- "quotidien" : insère uniquement les jours UTC sans aucune mesure française,
  du début de l’historique à hier inclus. Aucun retraitement glissant.

Dans les deux modes, le script :
1. lit les fichiers bruts horaires sur S3 (un fichier par capteur) ;
2. contrôle chaque fichier et écarte ceux qui ne sont pas conformes ;
3. garde les mesures valides et plausibles ;
4. calcule la moyenne journalière (au moins 18 heures valides) et, pour l'O3,
   le maximum journalier de la moyenne glissante sur 8 heures ;
5. écrit le résultat dans Neon ;
6. affiche un bilan.

Les messages passent par logging (heure et niveau sur chaque ligne) : plus
lisible qu'un print dans le journal d'un lancement automatique.

Lancement, depuis la racine du dépôt :
    python src/filtre_pollution.py
"""

# %% Imports
from collections import Counter
import logging
import os
import sys

import pandas as pd
from botocore.exceptions import ClientError
from sqlalchemy import inspect, text
from sqlalchemy.dialects.postgresql import insert

from db_utils import connecter_db
from s3_utils import connecter_s3, lister_cles, lire_parquet_s3
from config import PAYS, POLLUANTS, PREFIXES_EEA

# %% Réglages
MODE = "quotidien"
DEBUT_HISTORIQUE = "2013-01-01"


CODES_VALIDES = [1, 2, 3, 4]  # le code 4 porte toutes les mesures valides d'O3
HEURES_MIN = 18  # un jour compte s'il a au moins 18 heures valides
# maximum journalier de la moyenne glissante sur 8 h (directive 2008/50/CE, annexe VII)
HEURES_MIN_8H = 6  # une moyenne sur 8 h compte si elle a au moins 6 heures valides
MOYENNES_8H_MIN = 18  # un jour compte s'il a au moins 18 moyennes sur 8 h valides
BORNES = {  # µg/m³ (minimum, maximum) par code de polluant
    # NO2 : max = limite certifiée EN 14211
    # min = -2 : seules 0,01 % des heures 2026 sont sous -1,8, arrondi à l'entier inférieur
    8: (-2, 500),
    # O3 : max = limite certifiée EN 14625
    # min = -3 : seules 0,01 % des heures 2026 sont sous -2,7, arrondi à l'entier inférieur
    7: (-3, 500),
}
# horodatages EEA en UTC+1 ; tout est converti en UTC, comme la météo
DECALAGE_EEA = pd.Timedelta(hours=1)
SEUIL_INACTIF_H = 48  # au-delà, un capteur est signalé comme inactif
MAX_CAPTEURS_INACTIFS = 100  # au-delà, problème probable côté pipeline ou EEA
TABLE_NEON = "mesures_journalieres"  # table des indicateurs journaliers dans Neon


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    force=True,
)
logger = logging.getLogger("filtre_pollution")


# %%
COLONNES_UTILES = [
    "Samplingpoint",
    "Pollutant",
    "Start",
    "End",
    "Value",
    "Unit",
    "AggType",
    "Validity",
]


# %% Lecture sur S3
def jours_manquants(moteur, maintenant):
    """Comparer toutes les dates françaises au calendrier, y compris les trous anciens."""
    # Aujourd’hui est encore en cours. Les bornes sont en UTC, comme les mesures.
    fin = maintenant.normalize()
    calendrier = pd.date_range(DEBUT_HISTORIQUE, fin, inclusive="left")
    with moteur.connect() as conn:
        if not inspect(conn).has_table(TABLE_NEON):
            return calendrier
        # Une seule date par jour transite depuis Neon, pas les mesures des stations.
        dates = conn.execute(text("""
            SELECT DISTINCT date FROM mesures_journalieres
            WHERE code_pays = :pays AND date >= :debut AND date < :fin
        """), {"pays": PAYS, "debut": calendrier[0].date(), "fin": fin.date()}).scalars().all()
    return calendrier.difference(pd.DatetimeIndex(dates))


def lister_fichiers(s3, bucket, jeux):
    """Une clé S3 par fichier Parquet français du ou des jeux demandés."""
    fichiers = []
    for jeu in jeux:
        prefixe = PREFIXES_EEA[jeu] + PAYS + "/"
        for cle in sorted(lister_cles(s3, bucket, prefixe)):
            if cle.endswith(".parquet"):
                fichiers.append((jeu, cle))
    return fichiers


# %% Contrôles d'un fichier
def controler_fichier(df):
    """Vérifie qu'un fichier brut a le format attendu. Lève une erreur sinon."""

    manquantes = [col for col in COLONNES_UTILES if col not in df.columns]
    if manquantes:
        raise ValueError("colonnes manquantes : " + ", ".join(manquantes))

    if df.empty:
        raise ValueError("fichier vide")

    # Un fichier représente un seul capteur. Vérifier aussi son contenu,
    # car une clé S3 sous FR/ ne suffit pas à garantir le pays des mesures.
    points = df["Samplingpoint"]
    if points.nunique() != 1 or not points.str.startswith(PAYS + "/SPO-FR", na=False).all():
        raise ValueError("capteur absent, mixte ou hors de France")
    if not (df["Unit"] == "ug.m-3").all():
        raise ValueError("unité inattendue")

    if not (df["AggType"] == "hour").all():
        raise ValueError("données non horaires")

    if not (
        pd.api.types.is_datetime64_any_dtype(df["Start"])
        and pd.api.types.is_datetime64_any_dtype(df["End"])
    ):
        raise ValueError("dates illisibles")

    duree = df["End"] - df["Start"]
    if not (duree.dt.total_seconds() == 3600).all():
        raise ValueError("mesures qui ne durent pas 1 heure")

    if df["Start"].duplicated().any():
        raise ValueError("heures en double")

    if df["Pollutant"].nunique() != 1 or df["Pollutant"].iloc[0] not in POLLUANTS:
        raise ValueError("polluant inattendu")


# %% Nettoyage des heures d'un fichier
def nettoyer_heures(df, maintenant):
    """Garde les heures valides, plausibles et déjà passées.
    Renvoie le tableau nettoyé et le nombre d'heures retirées par chaque règle."""
    compteurs = {}
    # un seul polluant par fichier, vérifié par controler_fichier
    code = df["Pollutant"].iloc[0]

    # 1. Codes de validité (retire aussi les -999 et les lignes réservées à l'avance)
    valides = df["Validity"].isin(CODES_VALIDES)
    compteurs["invalides"] = int((~valides).sum())
    df = df[valides].copy()

    # 2. Valeur en nombre
    df["Value"] = pd.to_numeric(df["Value"], errors="coerce")
    illisibles = df["Value"].isna()
    compteurs["illisibles"] = int(illisibles.sum())
    df = df[~illisibles]

    # 3. Bornes de plausibilité, sur les heures, avant la moyenne
    bas, haut = BORNES[code]
    hors_bornes = (df["Value"] < bas) | (df["Value"] > haut)
    compteurs["au_dessus_borne_haute"] = int((df["Value"] > haut).sum())
    compteurs["hors_bornes"] = int(hors_bornes.sum())
    df = df[~hors_bornes]

    # 4. Heures pas encore terminées au moment du traitement
    futur = df["End"] > maintenant
    compteurs["futur"] = int(futur.sum())
    df = df[~futur]

    # Pour le bilan : petites valeurs négatives gardées, décision d'équipe
    # (voir docs/filtre_pollution.md, section 7.4)
    compteurs["negatives_gardees"] = int((df["Value"] < 0).sum())

    return df[["Samplingpoint", "Pollutant", "Start", "Value"]], compteurs


# %% Agrégation journalière d'un fichier


def max_moyenne_8h(df):
    """O3 : maximum journalier de la moyenne glissante sur 8 heures, par date.
    Chaque moyenne sur 8 h est rattachée au jour de sa dernière heure : la première
    d'un jour va de 17 h la veille à 1 h, la dernière de 16 h à 24 h."""
    heures = df.set_index("Start")["Value"].sort_index()
    # Si 14 h manque, ajouter une case vide. Sinon 8 observations pourraient
    # couvrir 9 heures et fausser le maximum de la journée.
    heures = heures.asfreq("h")
    moyennes = heures.rolling(window=8, min_periods=HEURES_MIN_8H).mean()
    # count ignore les fenêtres invalides, contrairement à size.
    dates = moyennes.index.floor("D")
    bilan = moyennes.groupby(dates).agg(["max", "count"])
    jours_valides = bilan["count"] >= MOYENNES_8H_MIN
    return bilan.loc[jours_valides, "max"]


def agreger_date(df):
    """Transforme les heures propres d'un capteur en moyennes journalières
    (seulement les jours avec au moins HEURES_MIN heures valides)."""
    df = df.copy()
    df["date"] = df["Start"].dt.floor("D")

    jours = (
        df.groupby(["Samplingpoint", "Pollutant", "date"])["Value"]
        .agg(moyenne="mean", nb_heures="count")
        .reset_index()
    )
    jours = jours[jours["nb_heures"] >= HEURES_MIN].copy()

    # FR/SPO-FR01016_8 → FR01016. Le suffixe identifie le capteur.
    jours["code_pays"] = PAYS
    noms = jours["Samplingpoint"].str.split("/").str[-1]
    jours["station_code"] = noms.str.removeprefix("SPO-").str.split("_").str[0]
    jours["polluant"] = jours["Pollutant"].map(POLLUANTS)

    # O3 seulement : maximum journalier de la moyenne glissante sur 8 h (vide pour le NO2)
    jours["max_moyenne_glissante_8h"] = float("nan")
    if (jours["polluant"] == "O3").any():
        jours["max_moyenne_glissante_8h"] = jours["date"].map(max_moyenne_8h(df))

    jours = jours.rename(columns={"Samplingpoint": "samplingpoint"})
    return jours[
        [
            "samplingpoint",
            "station_code",
            "code_pays",
            "polluant",
            "date",
            "moyenne",
            "max_moyenne_glissante_8h",
            "nb_heures",
        ]
    ]


# %% Traitement de tous les fichiers
def heures_utiles(brut, maintenant, jours=None):
    """Convertir en UTC et conserver les heures utiles au calcul de chaque jour."""
    brut["Start"] = brut["Start"] - DECALAGE_EEA
    brut["End"] = brut["End"] - DECALAGE_EEA
    if jours is None:
        return brut

    # Exemple : pour le 13, l’ozone nécessite aussi le 12 à partir de 17 h.
    # Les sept heures de contexte ne seront jamais elles-mêmes publiées.
    dates = brut["Start"].dt.normalize()
    veille = dates.isin(jours - pd.Timedelta(days=1)) & (brut["Start"].dt.hour >= 17)
    return brut[dates.isin(jours) | veille]


def verifier_activite(propre, maintenant, nom, inactifs):
    """Un capteur sans mesure récente doit apparaître dans le bilan."""
    derniere = propre["Start"].max()
    if pd.isna(derniere):
        inactifs.append((nom, None))
        return
    ecart = (maintenant - derniere).total_seconds() / 3600
    if ecart > SEUIL_INACTIF_H:
        inactifs.append((nom, ecart))


def traiter_fichiers(s3, bucket, fichiers, maintenant, jours=None):
    """Lit sur S3, contrôle, nettoie et agrège chaque fichier.
    Renvoie la table journalière (E1a et E2a réunis), les totaux du bilan
    et la liste des capteurs inactifs."""
    tables = []
    totaux = Counter(fichiers_lus=0, fichiers_ecartes=0)
    inactifs = []

    for jeu, cle in fichiers:
        nom = os.path.basename(cle)
        totaux["fichiers_lus"] += 1

        # 1. Lecture sur S3 et contrôle : un fichier refusé est noté, puis on passe au suivant
        try:
            brut = lire_parquet_s3(s3, bucket, cle)
            controler_fichier(brut)
        except (ValueError, OSError, ClientError) as erreur:
            totaux["fichiers_ecartes"] += 1
            logger.warning(f"Fichier écarté {jeu} {nom} : {erreur}")
            continue

        # Évaluer l’activité sur les observations récentes, indépendamment
        # des jours à rattraper. Une lacune ancienne ne signifie pas une panne.
        if jeu == "E2a":
            limite = maintenant - pd.Timedelta(hours=SEUIL_INACTIF_H + 24)
            recentes = brut[brut["Start"] >= limite + DECALAGE_EEA].copy()
            if recentes.empty:
                inactifs.append((nom, None))
            else:
                recentes = heures_utiles(recentes, maintenant)
                valides, _ = nettoyer_heures(recentes, maintenant)
                verifier_activite(valides, maintenant, nom, inactifs)

        brut = heures_utiles(brut, maintenant, jours)
        if brut.empty:
            continue
        propre, compteurs = nettoyer_heures(brut, maintenant)
        totaux.update(compteurs)
        if propre.empty:
            continue
        resultat = agreger_date(propre)
        if jours is not None:
            resultat = resultat[resultat["date"].isin(jours)]
        tables.append(resultat)

    journalier = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
    return journalier, totaux, inactifs


# %% Bilan
def ecrire_bilan(totaux, inactifs, fenetre):
    """Résume le traitement dans le log, avec des alertes si quelque chose cloche."""
    logger.info(
        f"Fichiers lus : {totaux['fichiers_lus']}, écartés : {totaux['fichiers_ecartes']}"
    )
    logger.info(
        f"Heures retirées : {totaux.get('invalides', 0)} invalides, "
        f"{totaux.get('hors_bornes', 0)} hors bornes, "
        f"{totaux.get('futur', 0)} dans le futur, "
        f"{totaux.get('illisibles', 0)} illisibles"
    )
    logger.info(
        f"Valeurs négatives gardées : {totaux.get('negatives_gardees', 0)} heures"
    )

    if totaux.get("au_dessus_borne_haute", 0) > 0:
        logger.warning(
            f"{totaux['au_dessus_borne_haute']} heure(s) au-dessus de la borne haute : "
            "valeurs à vérifier"
        )

    # Capteurs inactifs : alerte seulement pour ceux qui ont passé le seuil depuis hier
    nouveaux = [
        nom
        for nom, ecart_h in inactifs
        if ecart_h is not None and ecart_h <= SEUIL_INACTIF_H + 24
    ]
    anciens = [nom for nom, _ in inactifs if nom not in nouveaux]
    if nouveaux:
        logger.warning(
            f"{len(nouveaux)} capteur(s) devenu(s) inactif(s) depuis hier : "
            + ", ".join(nouveaux)
        )
    if anciens:
        logger.info(
            f"{len(anciens)} capteurs toujours inactifs : " + ", ".join(anciens)
        )

    if len(inactifs) > MAX_CAPTEURS_INACTIFS:
        logger.error(
            f"Trop de capteurs inactifs ({len(inactifs)}) : vérifier le téléchargement ou l'EEA"
        )

    if fenetre.empty:
        if totaux["fichiers_lus"] == totaux["fichiers_ecartes"]:
            raison = (
                "tous les fichiers ont été écartés (voir les avertissements ci-dessus)"
            )
        else:
            raison = f"aucun jour avec au moins {HEURES_MIN} heures valides"
        logger.error(f"Aucune ligne à envoyer : {raison}")
    else:
        logger.info(
            f"À envoyer : {len(fenetre)} lignes, "
            f"du {fenetre['date'].min().date()} au {fenetre['date'].max().date()}"
        )


# %% Envoi vers Neon
COLONNES_NEON = [
    "station_code",
    "code_pays",
    "polluant",
    "date",
    "moyenne",
    "max_moyenne_glissante_8h",
]

CREATION_TABLE = f"""
CREATE TABLE IF NOT EXISTS {TABLE_NEON} (
    station_code TEXT NOT NULL,
    code_pays TEXT NOT NULL,
    polluant TEXT NOT NULL,
    date DATE NOT NULL,
    moyenne DOUBLE PRECISION NOT NULL,
    max_moyenne_glissante_8h DOUBLE PRECISION,
    PRIMARY KEY (station_code, polluant, date)
)
"""


def upsert_pollution(table, conn, colonnes, donnees):
    """Pandas appelle cette fonction une fois par lot de lignes."""
    lignes = [dict(zip(colonnes, valeurs)) for valeurs in donnees]
    requete = insert(table.table).values(lignes)
    if MODE == "quotidien":
        # Même si deux exécutions se chevauchent, aucune mesure existante
        # ne doit être écrasée par une tentative de rattrapage.
        conn.execute(requete.on_conflict_do_nothing())
        return

    # La clé primaire correspond à une station, un polluant et une date.
    # Une mesure absente du lot conserve sa valeur précédente.
    conn.execute(requete.on_conflict_do_update(
        index_elements=["station_code", "polluant", "date"],
        set_={"moyenne": requete.excluded.moyenne,
              "max_moyenne_glissante_8h": requete.excluded.max_moyenne_glissante_8h},
        where=table.table.c.code_pays == PAYS,
    ))


def envoyer_vers_neon(moteur, a_envoyer):
    """Les modes complet et quotidien utilisent la même écriture sans suppression."""
    if not a_envoyer["code_pays"].eq(PAYS).all():
        raise ValueError("pays inattendu avant écriture")
    lignes = a_envoyer[COLONNES_NEON].copy()
    lignes["date"] = lignes["date"].dt.date  # horodatage à minuit -> vraie date

    # Clé de la table : une station, un polluant, un jour. Si une station a un jour deux capteurs
    # pour le même polluant (capteur remplacé ou doublé), on fait la moyenne des deux
    cle = ["station_code", "code_pays", "polluant", "date"]
    doublons = lignes.duplicated(cle)
    if doublons.any():
        logger.warning(
            f"{doublons.sum()} doublons station-polluant-jour : moyenne des capteurs"
        )
        lignes = lignes.groupby(cle, as_index=False)[
            ["moyenne", "max_moyenne_glissante_8h"]
        ].mean()

    # En cas d’échec, la transaction annule aussi les lots précédents.
    with moteur.begin() as connexion:
        connexion.execute(text(CREATION_TABLE))
        lignes.to_sql(
            TABLE_NEON, connexion, if_exists="append", index=False,
            method=upsert_pollution, chunksize=5000,
        )
    logger.info(f"Neon : {len(lignes)} lignes traitées")
    return len(lignes)


def resumer_dates(dates):
    """Limiter le volume du journal lors d’une première installation."""
    extrait = ", ".join(dates[:15].strftime("%Y-%m-%d"))
    if len(dates) > 15:
        extrait += f" … jusqu’au {dates[-1].date()}"
    return extrait


def charger(moteur, maintenant, stats=None):
    jours = None  # En mode complet, traiter les deux sources sans filtre de dates.
    if MODE == "quotidien":
        jours = jours_manquants(moteur, maintenant)
        if jours.empty:
            logger.info("France à jour jusqu’à hier inclus. Aucun Parquet à lire.")
            return 0
        logger.info(f"{len(jours)} jour(s) à rattraper : {resumer_dates(jours)}")

    s3, bucket = connecter_s3()
    jeux = ["E1a", "E2a"] if jours is None else ["E2a"]
    fichiers = lister_fichiers(s3, bucket, jeux)
    journalier, totaux, inactifs = traiter_fichiers(s3, bucket, fichiers, maintenant, jours)

    if jours is not None:
        # E2a peut encore couvrir la fin de l’année précédente. Ne télécharger
        # E1a que pour les anciennes dates que le jeu récent ne fournit pas.
        anciennes = jours[jours.year < maintenant.year]
        if not journalier.empty:
            anciennes = anciennes.difference(journalier["date"])
        if not anciennes.empty:
            logger.info(f"Recherche dans les archives E1a : {resumer_dates(anciennes)}")
            archives = lister_fichiers(s3, bucket, ["E1a"])
            historique, bilan, _ = traiter_fichiers(s3, bucket, archives, maintenant, anciennes)
            totaux.update(bilan)
            journalier = pd.concat([journalier, historique], ignore_index=True)
    elif not journalier.empty:
        journalier = journalier[journalier["date"] < maintenant.normalize()]

    ecrire_bilan(totaux, inactifs, journalier)
    if journalier.empty or len(inactifs) > MAX_CAPTEURS_INACTIFS:
        return 1
    if jours is not None and totaux["fichiers_ecartes"]:
        # Une journée partiellement publiée ne serait plus détectée demain.
        logger.error("Parquet écarté. Rattrapage annulé pour éviter un chargement partiel.")
        return 1

    nb = envoyer_vers_neon(moteur, journalier)
    if stats is not None:
        stats["lignes"] = nb
    if jours is not None:
        absents = jours.difference(journalier["date"])
        logger.info(f"{len(jours) - len(absents)} journée(s) traitée(s).")
        if not absents.empty:
            logger.warning(f"Sans mesure exploitable, à réessayer : {resumer_dates(absents)}")
    return 0


def main():
    if MODE not in ("complet", "quotidien"):
        raise ValueError(f"MODE inconnu : {MODE}")
    maintenant = pd.Timestamp.now(tz="UTC").tz_localize(None)
    logger.info(f"Traitement France en mode {MODE}, lancement UTC : {maintenant}")
    moteur = connecter_db()
    try:
        return charger(moteur, maintenant)
    finally:
        moteur.dispose()


if __name__ == "__main__":
    sys.exit(main())
