"""
extract_meteo.py — Météo historique ERA5 (Google Earth Engine) → S3.

Source : collection ECMWF/ERA5/HOURLY (réanalyse météo de l'ECMWF), via Google Earth Engine.
Pour chaque ville de la liste VILLES et chaque jour (jour UTC), le script calcule des
indicateurs météo journaliers, puis envoie un fichier CSV par mois dans S3 :
    data/raw/era5_fr/era5_AAAA_MM.csv

Les calculs sont faits sur les serveurs de Google, par tranches de 7 jours
(au-delà, Earth Engine renvoie "Too many concurrent aggregations").

Idempotent : un mois complet déjà présent dans S3 est sauté, s'il contient bien
tous ses jours pour toutes les villes (sinon, il est réextrait).
Le mois en cours (incomplet) est toujours ré-extrait et remplacé.

En cas d'échec (après toutes les tentatives), le script se termine avec le code 1 :
le workflow GitHub Actions s'arrête alors avant le chargement dans la base.

Prérequis :
    - un projet Google Cloud enregistré pour Earth Engine (usage non commercial) ;
    - une authentification Earth Engine faite une fois sur la machine
      (dans un notebook : ee.Authenticate(auth_mode="notebook")) ;
    - ou, pour un lancement automatique (GitHub Actions) : GEE_SERVICE_ACCOUNT_KEY
      dans le .env ou les secrets, avec le contenu JSON de la clé d'un compte de service ;
    - dans le .env : GEE_PROJECT=<id du projet>, plus les variables AWS (voir s3_utils.py).

Lancement, depuis la racine du repo :
    python src/extract_meteo.py
"""

import argparse
from calendar import monthrange
import json
import os
import time
from datetime import date, timedelta

import ee
import pandas as pd

from botocore.exceptions import BotoCoreError, ClientError
from requests import RequestException
from config import FICHIER_VILLES, PREFIXE_METEO, CACHE_METEO
from s3_utils import (connecter_s3, envoyer_dataframe_csv, envoyer_octets,
                      inventaire_meteo, existe_dans_s3, lire_csv_fr)


# ---------------------------------------------------------------------------
# 1. Configuration
# ---------------------------------------------------------------------------

ANNEE_DEBUT = 2013

ECHELLE_M = 27830          # taille d'une maille ERA5 (0.25°) en mètres
NB_ESSAIS = 3              # nombre de tentatives par mois avant abandon
JOURS_PAR_REQUETE = 7      # taille des tranches envoyées à Earth Engine (limite de calcul)

# Conserver les identifiants historiques, utilisés par les stations et les rapports.
VILLES = pd.read_csv(FICHIER_VILLES).to_dict("records")
IDS = {v["id"] for v in VILLES}
if not IDS or len(IDS) != len(VILLES) or any(v["country"] != "FR" for v in VILLES):
    raise ValueError("Référentiel des villes françaises incohérent")

# Colonnes du CSV final, dans cet ordre
COLONNES = [
    "id", "countryCode", "cityName", "latitude", "longitude", "date_utc",
    "temp_c", "temp_max_c", "rh_pct", "wind_ms", "mslp_hpa", "pblh_m",
    "gust_ms", "cloud_fraction", "precip_mm", "solar_mj_m2",
    "hours_in_day", "accum_hours",
]


# ---------------------------------------------------------------------------
# 2. Connexion à Earth Engine
# ---------------------------------------------------------------------------

def connecter_earth_engine():
    """Initialise Earth Engine avec le projet Google Cloud indiqué dans le .env.

    Deux modes d'authentification :
      - GEE_SERVICE_ACCOUNT_KEY renseignée (GitHub Actions) : compte de service,
        à partir du contenu JSON de sa clé ;
      - sinon (PC d'un membre de l'équipe) : jeton créé une fois par ee.Authenticate.
    """
    projet = os.getenv("GEE_PROJECT")
    if not projet:
        raise RuntimeError("GEE_PROJECT manquant dans le fichier .env")

    # Sur Cloud Run, utiliser l’identité du job. Aucune clé Google à distribuer.
    if os.getenv("CLOUD_RUN_JOB"):
        import google.auth
        identite, _ = google.auth.default()
        ee.Initialize(credentials=identite, project=projet)
        return

    cle = os.getenv("GEE_SERVICE_ACCOUNT_KEY")
    try:
        if cle:
            email = json.loads(cle)["client_email"]   # l'adresse du compte est dans la clé
            identifiants = ee.ServiceAccountCredentials(email, key_data=cle)
            ee.Initialize(identifiants, project=projet)
        else:
            ee.Initialize(project=projet)
    except Exception as erreur:
        if cle:
            message = ("Connexion à Earth Engine impossible avec le compte de service : "
                       "clé invalide, ou rôles manquants dans le projet Google Cloud ?")
        else:
            message = ("Connexion à Earth Engine impossible. Authentification à refaire ? "
                       "(dans un notebook : ee.Authenticate(auth_mode=\"notebook\"))")
        raise RuntimeError(message) from erreur


# ---------------------------------------------------------------------------
# 3. Calculs Earth Engine (exécutés côté serveur Google)
# ---------------------------------------------------------------------------

def collection_villes():
    """Transforme la liste VILLES en FeatureCollection de points."""
    features = []
    for v in VILLES:
        point = ee.Feature(
            ee.Geometry.Point([v["lon"], v["lat"]]),
            {
                "id": v["id"],
                "countryCode": v["country"],
                "cityName": v["city"],
                "latitude": v["lat"],
                "longitude": v["lon"],
            },
        )
        features.append(point)
    return ee.FeatureCollection(features)


def humidite(image):
    """Humidité relative en %, formule de Magnus avec températures en °C."""
    temperature = image.select("temperature_2m").subtract(273.15)
    rosee = image.select("dewpoint_temperature_2m").subtract(273.15)
    return rosee.expression(
        "100 * exp(17.625 * d / (243.04 + d) - 17.625 * t / (243.04 + t))",
        {"d": rosee, "t": temperature},
    ).rename("rh_pct")


def vitesse_vent(image):
    """Les composantes est-ouest et nord-sud sont perpendiculaires (m/s)."""
    u = image.select("u_component_of_wind_10m")
    v = image.select("v_component_of_wind_10m")
    return u.pow(2).add(v.pow(2)).sqrt().rename("wind_ms")


def enrichir(image):
    return image.addBands(humidite(image)).addBands(vitesse_vent(image))


def image_journaliere(horaire, jour):
    """Une image multi-bandes avec les indicateurs météo d'un jour UTC."""
    jour = ee.Date(jour)
    lendemain = jour.advance(1, "day")

    # Variables instantanées : les 24 images de 00:00 à 23:00 UTC
    inst = horaire.filterDate(jour, lendemain)

    # Variables cumulées (pluie, rayonnement) : ERA5 les attribue à l'heure
    # qui SE TERMINE au timestamp → 01:00 du jour à 00:00 du lendemain
    cumul = horaire.filterDate(jour.advance(1, "hour"), lendemain.advance(1, "hour"))

    # La moyenne des vitesses horaires diffère de la vitesse du vent moyen.
    # On calcule donc les grandeurs physiques avant de regrouper les heures.
    enrichi = inst.map(enrichir)

    # Conversions ERA5 : K → °C, Pa → hPa, m → mm et J/m² → MJ/m².
    return ee.Image.cat([
        enrichi.select("temperature_2m").mean().subtract(273.15).rename("temp_c"),
        enrichi.select("temperature_2m").max().subtract(273.15).rename("temp_max_c"),
        enrichi.select("rh_pct").mean().rename("rh_pct"),
        enrichi.select("wind_ms").mean().rename("wind_ms"),
        enrichi.select("mean_sea_level_pressure").mean().divide(100).rename("mslp_hpa"),
        enrichi.select("boundary_layer_height").mean().rename("pblh_m"),
        enrichi.select("instantaneous_10m_wind_gust").max().rename("gust_ms"),
        enrichi.select("total_cloud_cover").mean().rename("cloud_fraction"),
        cumul.select("total_precipitation").sum().multiply(1000).max(0).rename("precip_mm"),
        cumul.select("surface_solar_radiation_downwards").sum().divide(1e6).rename("solar_mj_m2"),
        ee.Image.constant(inst.size()).rename("hours_in_day"),
        ee.Image.constant(cumul.size()).rename("accum_hours"),
    ])


def table_periode(horaire, points, debut, fin):
    """FeatureCollection : une ligne par ville et par jour, de debut (inclus) à fin (exclu)."""
    debut = ee.Date(debut)
    fin = ee.Date(fin)
    decalages = ee.List.sequence(0, fin.difference(debut, "day").subtract(1))

    def un_jour(decalage):
        jour = debut.advance(decalage, "day")
        echantillon = image_journaliere(horaire, jour).sampleRegions(
            collection=points,
            properties=["id", "countryCode", "cityName", "latitude", "longitude"],
            scale=ECHELLE_M,
            geometries=False,
            tileScale=4,
        )
        return echantillon.map(lambda f: f.set("date_utc", jour.format("YYYY-MM-dd")))

    return ee.FeatureCollection(decalages.map(un_jour)).flatten()


def dernier_jour_complet(horaire):
    """Date (exclue) de fin : minuit UTC du dernier jour disponible, qui peut être incomplet."""
    derniere = ee.Date(horaire.sort("system:time_start", False).first().get("system:time_start"))
    texte = derniere.format("YYYY-MM-dd").getInfo()   # getInfo() : rapatrie la valeur en Python
    return date.fromisoformat(texte)


# ---------------------------------------------------------------------------
# 4. Découpage en mois
# ---------------------------------------------------------------------------

def liste_des_mois(annee_debut, fin_exclue):
    """Liste de (debut, fin, complet) pour chaque mois jusqu'à fin_exclue."""
    mois = []
    debut = date(annee_debut, 1, 1)
    while debut < fin_exclue:
        # Le calendrier connaît aussi les années bissextiles et le passage à janvier.
        nb_jours = monthrange(debut.year, debut.month)[1]
        fin_mois = debut + timedelta(days=nb_jours)
        fin = min(fin_mois, fin_exclue)
        mois.append((debut, fin, fin == fin_mois))
        debut = fin_mois
    return mois


def periode_complete(df, debut, fin):
    """Un doublon ne doit pas masquer une ville absente ou un jour manquant."""
    dates = pd.date_range(debut, fin, inclusive="left").strftime("%Y-%m-%d")
    attendus = pd.MultiIndex.from_product([IDS, dates])
    presents = pd.MultiIndex.from_frame(df[["id", "date_utc"]])
    return (len(presents) == len(attendus) and presents.is_unique
            and presents.isin(attendus).all()
            and df[["hours_in_day", "accum_hours"]].eq(24).all().all())


def extraire_mois(horaire, points, debut, fin):
    """Calcule un mois sur Earth Engine, par tranches de JOURS_PAR_REQUETE jours,
    et rapatrie le tout dans un seul DataFrame.

    Pourquoi des tranches ? Un mois entier en une seule requête dépasse la limite
    d'Earth Engine ("Too many concurrent aggregations"). 7 jours passent sans problème.
    """
    morceaux = []
    tranche_debut = debut
    while tranche_debut < fin:
        tranche_fin = min(tranche_debut + timedelta(days=JOURS_PAR_REQUETE), fin)
        table = table_periode(horaire, points, tranche_debut.isoformat(), tranche_fin.isoformat())
        morceaux.append(ee.data.computeFeatures({
            "expression": table,
            "fileFormat": "PANDAS_DATAFRAME",
        }))
        tranche_debut = tranche_fin
    df = pd.concat(morceaux, ignore_index=True)
    return df.reindex(columns=COLONNES).sort_values(["date_utc", "id"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# 5. Programme principal
# ---------------------------------------------------------------------------

def jours_publiables(df, debut, fin, mois_termine):
    """Accepter un retard en fin de mois courant, jamais un trou entre deux jours."""
    df = df.copy()
    # Harmoniser les types reçus par computeFeatures et ceux des anciens CSV.
    df["date_utc"] = pd.to_datetime(df["date_utc"], utc=True).dt.strftime("%Y-%m-%d")
    for colonne in ["id", "hours_in_day", "accum_hours"]:
        df[colonne] = pd.to_numeric(df[colonne], errors="raise")

    dates = pd.date_range(debut, fin, inclusive="left").strftime("%Y-%m-%d")
    if not df["date_utc"].isin(dates).all() or not df["id"].isin(IDS).all():
        raise ValueError("Date ou identifiant inattendu dans la réponse ERA5")
    if df.duplicated(["date_utc", "id"]).any():
        raise ValueError("Doublon ville/jour dans la réponse ERA5")

    premiere_lacune = None
    mesures = COLONNES[6:-2]  # température, vent, pression, etc.
    for jour in dates:
        lignes = df[df["date_utc"] == jour]
        absentes = sorted(IDS - set(lignes["id"]))
        heures = lignes[["hours_in_day", "accum_hours"]]
        manquantes = lignes[mesures].isna().any(axis=1).sum()
        if absentes or not heures.eq(24).all().all() or manquantes:
            detail = (f"{jour} : {len(lignes)}/{len(IDS)} villes, "
                      f"identifiants absents {absentes[:8]}, "
                      f"heures {heures.drop_duplicates().to_dict('records')}, "
                      f"{manquantes} relevé(s) avec valeur manquante")
            if mois_termine:
                raise ValueError(f"Mois terminé incomplet. {detail}")
            print(f"ERA5 en attente. {detail}")
            if premiere_lacune is None:
                premiere_lacune = jour
        elif premiere_lacune is not None:
            raise ValueError(f"Trou le {premiere_lacune} avant le {jour}. Publication annulée.")

    if premiere_lacune:
        df = df[df["date_utc"] < premiere_lacune]
    return df


def publier_mois(s3, bucket, horaire, points, debut, fin, cle, termine, precedent):
    """Réessayer les pannes réseau. Un contrôle de qualité échoué est signalé immédiatement."""
    for essai in range(1, NB_ESSAIS + 1):
        try:
            brut = extraire_mois(horaire, points, debut, fin)
            df = jours_publiables(brut, debut, fin, termine)
            if df.empty:
                print(f"{cle} : aucun jour complet disponible, S3 inchangé.")
                return None

            # Le chargeur privilégie le fichier FR sur l’archive mixte.
            # Vérifier les deux cas avant de publier une nouvelle version.
            if precedent:
                ancien = lire_csv_fr(s3, bucket, *precedent)
                anciennes_dates = pd.to_datetime(ancien["date_utc"]).dt.date
                derniere = date.fromisoformat(df["date_utc"].max())
                if (anciennes_dates > derniere).any():
                    print(f"{cle} : S3 contient déjà des dates après le {derniere}. Fichier conservé.")
                    return None

            print(f"{cle} : {len(df)} relevés jusqu’au {df['date_utc'].max()} inclus.")
            return envoyer_dataframe_csv(s3, bucket, cle, df)
        except (ee.EEException, RequestException, BotoCoreError, ClientError, OSError) as erreur:
            if essai == NB_ESSAIS:
                raise
            print(f"Nouvel essai pour {cle} après {type(erreur).__name__}")
            time.sleep(10 * essai)


def main():
    parser = argparse.ArgumentParser(description="Extraction ERA5 France")
    parser.add_argument("--rescan", action="store_true", help="revérifier les anciens CSV")
    args = parser.parse_args()
    s3, bucket = connecter_s3()
    connecter_earth_engine()
    horaire = ee.ImageCollection("ECMWF/ERA5/HOURLY")
    points = collection_villes()
    mois = liste_des_mois(ANNEE_DEBUT, dernier_jour_complet(horaire))
    fichiers = inventaire_meteo(s3, bucket)

    # Ce petit index S3 mémorise uniquement les mois terminés et contrôlés.
    # En cas de perte du cache, on relit les CSV sans recalculer les mois valides.
    cache = {}
    if not args.rescan and existe_dans_s3(s3, bucket, CACHE_METEO):
        cache = json.loads(s3.get_object(Bucket=bucket, Key=CACHE_METEO)["Body"].read())

    publies = 0
    valides = {}
    for debut, fin, termine in mois:
        nom = debut.strftime("era5_%Y_%m.csv")
        if termine and nom in fichiers:
            cle, etag = fichiers[nom]
            if cache.get(cle) == etag or periode_complete(
                    lire_csv_fr(s3, bucket, cle, etag), debut, fin):
                valides[cle] = etag
                continue

        # Le mois en cours est recalculé pour récupérer aussi les corrections.
        cle = PREFIXE_METEO + nom
        etag = publier_mois(s3, bucket, horaire, points, debut, fin, cle,
                            termine, fichiers.get(nom))
        if etag is None:
            continue
        publies += 1
        print(f"Mois publié : {cle}")
        if termine:
            valides[cle] = etag

    if valides != cache:
        envoyer_octets(s3, bucket, CACHE_METEO, json.dumps(valides).encode())
    print(f"{len(valides)} mois terminés et contrôlés pour {len(IDS)} villes.")
    return publies


if __name__ == "__main__":
    main()
