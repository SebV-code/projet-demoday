"""
filtre_pollution.py
Traitement des données brutes EEA (NO2 et O3, France) vers Neon.

Deux modes, choisis par la variable MODE (section Réglages) :
- "complet" : lancé une seule fois, traite tout l'historique (E1a 2013-2025
  + E2a de l'année en cours), insère ou corrige les journées disponibles ;
- "quotidien" : lancé chaque matin, traite les données récentes (E2a) et
  recalcule les 7 derniers jours, car les réseaux corrigent leurs données
  pendant environ 24 heures.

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
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from db_utils import connecter_db
from s3_utils import connecter_s3, lister_cles, lire_parquet_s3
from config import PAYS, POLLUANTS, PREFIXES_EEA

# %% Réglages
MODE = "quotidien"  # "complet" : une seule fois (E1a + E2a) ; "quotidien" : chaque matin (E2a)

# Fichiers bruts sur S3 (bucket air-meteo-jedha-nd), voir docs/extraction.md
JEUX_PAR_MODE = {
    "complet": ["E1a", "E2a"],
    "quotidien": ["E2a"],
}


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
JOURS_A_RECALCULER = 7  # fenêtre recalculée chaque matin sur 7 jours glissants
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
def lister_fichiers(s3, bucket):
    """Renvoie les fichiers à traiter selon le MODE, sous forme de paires (jeu, clé S3)."""
    fichiers = []
    for jeu in JEUX_PAR_MODE[MODE]:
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
def heures_utiles(brut, maintenant):
    """Aligner les heures EEA sur les dates UTC utilisées par la météo."""
    brut["Start"] = brut["Start"] - DECALAGE_EEA
    brut["End"] = brut["End"] - DECALAGE_EEA
    if MODE == "complet":
        return brut
    # Garder 7 heures de la veille pour calculer la première fenêtre O3.
    debut = maintenant.normalize() - pd.Timedelta(days=JOURS_A_RECALCULER, hours=7)
    return brut[brut["Start"] >= debut]


def verifier_activite(propre, maintenant, nom, inactifs):
    """Un capteur sans mesure récente doit apparaître dans le bilan."""
    derniere = propre["Start"].max()
    if pd.isna(derniere):
        inactifs.append((nom, None))
        return
    ecart = (maintenant - derniere).total_seconds() / 3600
    if ecart > SEUIL_INACTIF_H:
        inactifs.append((nom, ecart))


def traiter_fichiers(s3, bucket, fichiers, maintenant):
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

        brut = heures_utiles(brut, maintenant)
        if brut.empty:
            inactifs.append((nom, None))
            continue
        propre, compteurs = nettoyer_heures(brut, maintenant)
        totaux.update(compteurs)
        if jeu == "E2a":
            verifier_activite(propre, maintenant, nom, inactifs)
        if propre.empty:
            continue
        jours = agreger_date(propre)
        tables.append(jours)

    journalier = pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
    return journalier, totaux, inactifs


# %% Fenêtre des derniers jours
def garder_derniers_jours(journalier, maintenant):
    """Garde les JOURS_A_RECALCULER derniers jours, sans le jour en cours."""
    if journalier.empty:
        return journalier
    aujourdhui = maintenant.normalize()
    debut = aujourdhui - pd.Timedelta(days=JOURS_A_RECALCULER)
    fenetre = (journalier["date"] >= debut) & (journalier["date"] < aujourdhui)
    return journalier[fenetre]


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
        elif MODE == "quotidien":
            raison = (
                f"aucun jour avec {HEURES_MIN} heures valides dans les "
                f"{JOURS_A_RECALCULER} derniers jours : fichiers S3 pas à jour ?"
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


# %% Lancement
def main():
    maintenant = pd.Timestamp.now(tz="UTC").tz_localize(None)
    if MODE not in JEUX_PAR_MODE:
        raise ValueError(f"MODE inconnu : {MODE} (attendu : complet ou quotidien)")
    logger.info(
        f"Début du traitement en mode {MODE}, heure de lancement UTC : {maintenant}"
    )

    # 1. Connexion à S3 et liste des fichiers à lire, selon le MODE
    s3, bucket = connecter_s3()
    fichiers = lister_fichiers(s3, bucket)
    if not fichiers:
        logger.error(f"Aucun fichier trouvé sur S3 pour {JEUX_PAR_MODE[MODE]}")
        return 1
    for jeu in JEUX_PAR_MODE[MODE]:
        nombre = len([cle for j, cle in fichiers if j == jeu])
        logger.info(f"{jeu} : {nombre} fichiers trouvés")

    # 2. Lecture, nettoyage, moyennes journalières : une seule table pour tous les jeux
    journalier, totaux, inactifs = traiter_fichiers(s3, bucket, fichiers, maintenant)

    # 3. À envoyer : les 7 derniers jours en quotidien, tout en complet (sauf aujourd'hui)
    if MODE == "quotidien":
        a_envoyer = garder_derniers_jours(journalier, maintenant)
    elif journalier.empty:
        a_envoyer = journalier
    else:
        a_envoyer = journalier[journalier["date"] < maintenant.normalize()]
    ecrire_bilan(totaux, inactifs, a_envoyer)

    # 4. Envoi vers Neon (la table n'est pas touchée si rien n'est à envoyer)
    # Déclencher l’alerte AVANT toute écriture. Une panne générale du réseau
    # de capteurs ne doit pas être publiée comme une journée ordinaire.
    if a_envoyer.empty or len(inactifs) > MAX_CAPTEURS_INACTIFS:
        return 1
    moteur = connecter_db()
    try:
        envoyer_vers_neon(moteur, a_envoyer)
    finally:
        moteur.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
