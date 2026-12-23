"""API Prediction pollution
La documentation est accessible dans docs/api.md.
"""

from contextlib import asynccontextmanager
from datetime import date, timedelta
import os
import logging
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal, get_args

import joblib
import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from fastapi import FastAPI, Form, HTTPException
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator, ValidationError


###############################################################################
# CHARGEMENT DES MODELES JOBLIB
###############################################################################

RACINE = Path(__file__).resolve().parents[1]
DOSSIER_MODELES = RACINE / "models"
MODELES = {}
MOTEUR = None
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Charger les modèles une seule fois, au démarrage du serveur."""
    global MOTEUR
    MODELES.clear()
    for polluant in ("O3", "NO2"):
        chemin = DOSSIER_MODELES / f"modele_{polluant}.joblib"
        # Charger uniquement les fichiers de confiance produits par le projet.
        paquet = joblib.load(chemin)
        logger.info("Modèle %s chargé depuis %s", polluant, chemin)
        if not isinstance(paquet, dict) or not {"modele", "variables"} <= paquet.keys():
            raise ValueError(f"{chemin.name} : dictionnaire modele / variables attendu.")
        variables = list(paquet["variables"])
        if (not variables or not all(isinstance(v, str) for v in variables)
                or len(set(variables)) != len(variables)
                or not callable(getattr(paquet["modele"], "predict", None))):
            raise ValueError(f"{chemin.name} : modèle ou liste de variables invalide.")
        MODELES[polluant] = {"modele": paquet["modele"], "variables": variables}
    # La connexion Neon est utilisée uniquement par les routes ville.
    load_dotenv(RACINE / ".env")
    url = os.getenv("DATABASE_URL")
    if url:
        MOTEUR = create_engine(
            make_url(url).set(drivername="postgresql+psycopg"),
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "connect_timeout": 15,
                "options": "-c default_transaction_read_only=on -c statement_timeout=30000",
            },
        )
    try:
        yield
    finally:
        MODELES.clear()
        if MOTEUR is not None:
            MOTEUR.dispose()
            MOTEUR = None

###############################################################################
# CREATION DE L'APPLICATION FASTAPI
###############################################################################


app = FastAPI(title="Prédiction des niveaux de pollution O3 et NO2", lifespan=lifespan)

###############################################################################
# MODULE PYDANTIC DE VERIFICATION DE VALIDITE DES DONNEES
###############################################################################

class FormulairePrediction(BaseModel):
    """Formulaire Swagger prérempli à partir des données historiques de NO2, Metz (FR01011), le 25/11/2025."""

    # Plages de travail retenues pour le projet, pas des limites physiques.
    # Les champs omis utilisent les valeurs par défaut ci-dessous.
    model_config = ConfigDict(extra="forbid", validate_default=True)
    polluant: Literal["O3", "NO2"] = "NO2"
    temp_c: FiniteFloat = Field(default=4.797998, ge=-15, le=35, description="Température moyenne (°C)")
    temp_max_c: FiniteFloat = Field(default=5.6928344, ge=-10, le=45, description="Température maximale (°C)")
    rh_pct: FiniteFloat = Field(default=93.01052, ge=0, le=100, description="Humidité relative (%)")
    wind_ms: FiniteFloat = Field(default=3.390558, ge=0, le=20, description="Vent moyen (m/s)")
    mslp_hpa: FiniteFloat = Field(default=1004.33484, ge=960, le=1060, description="Pression au niveau de la mer (hPa)")
    pblh_m: FiniteFloat = Field(default=397.4661, ge=0, le=2500, description="Hauteur de couche limite (m)")
    gust_ms: FiniteFloat = Field(default=9.140328, ge=0, le=45, description="Rafales (m/s)")
    cloud_fraction: FiniteFloat = Field(default=0.99363583, ge=0, le=1, description="Fraction nuageuse (0 à 1)")
    precip_mm: FiniteFloat = Field(default=5.7816505, ge=0, le=150, description="Précipitations (mm/jour)")
    solar_mj_m2: FiniteFloat = Field(default=1.14144, ge=0, le=35, description="Rayonnement solaire (MJ/m²/jour)")
    mois: int = Field(default=11, ge=1, le=12, description="1 = janvier, 12 = décembre")
    jour_semaine: int = Field(default=1, ge=0, le=6, description="0 = lundi, 6 = dimanche ; week-end calculé")
    type_station: Literal["background", "industrial", "traffic"] = "background"
    zone: Literal["rural", "rural-nearcity", "rural-regional", "suburban", "urban"] = "urban"
    code_pays: Literal["FR"] = "FR"
    veille: FiniteFloat = Field(default=16.558333333333334, ge=0, le=300,
        description="Pollution de la veille (µg/m³) : NO2 de 0 à 200 (moyenne), O3 de 0 à 300 (max glissant 8 h). Le défaut concerne NO2 : remplacer cette valeur pour O3.")
    temp_max_c_veille: FiniteFloat = Field(default=7.9586425, ge=-10, le=45, description="Température maximale de la veille (°C)")
    wind_ms_veille: FiniteFloat = Field(default=3.4431777, ge=0, le=20, description="Vent moyen de la veille (m/s)")
    pblh_m_veille: FiniteFloat = Field(default=319.69586, ge=0, le=2500, description="Hauteur de couche limite de la veille (m)")
    precip_mm_veille: FiniteFloat = Field(default=3.830433, ge=0, le=150, description="Précipitations de la veille (mm/jour)")
    solar_mj_m2_veille: FiniteFloat = Field(default=2.009536, ge=0, le=35, description="Rayonnement solaire de la veille (MJ/m²/jour)")

    ###############################################################################
    # CHANGEMENT DE LA PLAGE ACCEPTABLE EN FONCTION DU POLLUANT
    ###############################################################################


    @model_validator(mode="after")
    def verifier_veille(self):
        # La borne haute dépend du polluant sélectionné.
        if self.polluant == "NO2" and self.veille > 200:
            raise ValueError("Pour NO2, veille doit être comprise entre 0 et 200 µg/m³.")
        return self

###############################################################################
# ENDPOINT PREDICT DE L'API 
###############################################################################


@app.post("/predict")
def predire_formulaire(formulaire: Annotated[FormulairePrediction, Form()]):

    """Remplir les champs puis cliquer sur Execute pour obtenir une prédiction."""

    valeurs = formulaire.model_dump(exclude={"polluant", "type_station", "zone", "code_pays"})
    valeurs["week_end"] = int(formulaire.jour_semaine >= 5)
    
    # Même encodage que pd.get_dummies dans le notebook d'entraînement.
    for nom in ("type_station", "zone", "code_pays"):
        for categorie in get_args(FormulairePrediction.model_fields[nom].annotation):
            valeurs[f"{nom}_{categorie}"] = int(getattr(formulaire, nom) == categorie)
    paquet = MODELES.get(formulaire.polluant)
    if paquet is None:
        raise HTTPException(status_code=503, detail="Modèle indisponible pour ce polluant.")

    variables = paquet["variables"]
    # Les modèles d'origine ont appris sur la France ET la Suisse. Le
    # formulaire n'autorise plus que FR, mais ces modèles attendent encore CH.
    # Les futurs modèles entraînés uniquement sur la France n'en auront pas besoin.
    if "code_pays_CH" in variables:
        valeurs["code_pays_CH"] = 0

    if set(variables) != set(valeurs):
        raise HTTPException(status_code=500, detail="Le modèle ne correspond pas aux champs du formulaire.")

    # L'ordre des colonnes doit être identique à celui de l'entraînement.
    entree = pd.DataFrame([valeurs], columns=variables)
    try:
        prediction = float(paquet["modele"].predict(entree)[0])
        if not isfinite(prediction):
            raise ValueError("Prédiction non finie.")
    except Exception:
        logger.exception("Échec de prédiction pour %s", formulaire.polluant)
        raise HTTPException(status_code=500, detail="Échec du calcul de prédiction.") from None

    return {"polluant": formulaire.polluant, "prediction": prediction, "unite": "µg/m³"}

##############################################################################
# ENDPOINT SANTE DE L'API VERIFIE QUE LES MODELES SONT ACCESSIBLES 
##############################################################################

@app.get("/health")
def sante():
    """Contrôle de disponibilité utilisé par Render."""
    if not MODELES:
        raise HTTPException(status_code=503, detail="Aucun modèle chargé.")
    return {"statut": "ok", "modeles_charges": sorted(MODELES)}


###############################################################################
# PREDICTION PAR VILLE : UNE PREDICTION PAR STATION, PUIS UNE MOYENNE
###############################################################################

METEO = ["temp_c", "temp_max_c", "rh_pct", "wind_ms", "mslp_hpa",
         "pblh_m", "gust_ms", "cloud_fraction", "precip_mm", "solar_mj_m2"]
METEO_VEILLE = ["temp_max_c", "wind_ms", "pblh_m", "precip_mm", "solar_mj_m2"]


def lire(sql, parametres=None):
    """Exécuter une requête en lecture seule ; ne jamais exposer l’URL Neon."""
    if MOTEUR is None:
        raise HTTPException(status_code=503, detail="Configurer DATABASE_URL pour consulter les villes.")
    try:
        with MOTEUR.connect() as connexion:
            return connexion.execute(text(sql), parametres or {}).mappings().all()
    except SQLAlchemyError:
        # Pas de trace SQL ici : l’adresse de connexion doit rester privée.
        logger.error("Lecture Neon impossible pour la prédiction par ville.")
        raise HTTPException(status_code=503, detail="Lecture de la base indisponible.") from None


@app.get("/villes")
def lister_villes():
    """Consulter les villes et leurs identifiants avant de remplir /predict/ville."""
    return [dict(ville) for ville in lire("""
        SELECT v.ville_id, v.nom_ville, v.code_pays
        FROM villes v
        WHERE v.code_pays='FR'
          AND EXISTS (SELECT 1 FROM stations s WHERE s.ville_id=v.ville_id AND s.code_pays='FR'
                      AND s.distance_ville_km<=20)
        ORDER BY v.nom_ville, v.code_pays, v.ville_id
    """)]


class DemandeVille(BaseModel):
    """Trois champs Swagger ; l’identifiant évite les noms de villes ambigus."""
    model_config = ConfigDict(extra="forbid")
    ville_id: int = Field(gt=0, description="Identifiant à récupérer dans GET /villes")
    jour: date = Field(description="Date historique au format AAAA-MM-JJ")
    polluant: Literal["NO2", "O3"] = "NO2"


@app.post("/predict/ville")
def predire_ville(demande: Annotated[DemandeVille, Form()]):
    """Prédire chaque station utilisable, puis renvoyer la synthèse de la ville."""
    if demande.polluant not in MODELES:
        raise HTTPException(status_code=503, detail="Modèle indisponible pour ce polluant.")
    villes = lire("SELECT ville_id, nom_ville, code_pays FROM villes WHERE code_pays='FR' AND ville_id=:ville_id",
                  {"ville_id": demande.ville_id})
    if not villes:
        raise HTTPException(status_code=404, detail="Ville inconnue.")

    # La météo est commune aux stations associées à la même ville.
    # La pollution de la veille et les catégories restent propres à la station.
    colonnes = ", ".join("w." + nom for nom in METEO)
    precedentes = ", ".join("wp." + nom + " AS " + nom + "_veille" for nom in METEO_VEILLE)
    stations = lire(f"""
        SELECT s.station_code, s.type_station, s.zone, s.code_pays, s.distance_ville_km,
               {colonnes}, {precedentes},
               CASE WHEN :polluant='O3' THEN p.max_moyenne_glissante_8h
                    ELSE p.moyenne END AS veille
        FROM stations s
        LEFT JOIN meteo_journaliere w ON w.ville_id=s.ville_id AND w.date_utc=:jour
        LEFT JOIN meteo_journaliere wp ON wp.ville_id=s.ville_id AND wp.date_utc=:veille
        LEFT JOIN mesures_journalieres p ON p.station_code=s.station_code
             AND p.polluant=:polluant AND p.date=:veille
        WHERE s.code_pays='FR' AND s.ville_id=:ville_id
          AND EXISTS (SELECT 1 FROM mesures_journalieres m
                      WHERE m.station_code=s.station_code AND m.polluant=:polluant)
        ORDER BY s.station_code
    """, {"ville_id": demande.ville_id, "jour": demande.jour,
          "veille": demande.jour - timedelta(days=1), "polluant": demande.polluant})

    predictions = []
    exclues = []
    for station in stations:
        code = station["station_code"]
        # Même limite de distance que dans le notebook d’entraînement.
        distance = station["distance_ville_km"]
        if distance is None or not isfinite(distance) or not 0 <= distance <= 20:
            exclues.append({"station_code": code, "raison": "Distance à la ville absente ou supérieure à 20 km."})
            continue

        valeurs = {nom: station[nom] for nom in METEO}
        valeurs.update({nom + "_veille": station[nom + "_veille"] for nom in METEO_VEILLE})
        valeurs.update(
            polluant=demande.polluant, mois=demande.jour.month,
            jour_semaine=demande.jour.weekday(), veille=station["veille"],
            type_station=station["type_station"], zone=station["zone"], code_pays=station["code_pays"],
        )
        try:
            # Fournir tous les champs : aucune donnée manquante n’utilise les défauts de Metz.
            formulaire = FormulairePrediction(**valeurs)
        except ValidationError as erreur:
            champs = [".".join(map(str, e["loc"])) or "veille" for e in erreur.errors()]
            exclues.append({"station_code": code, "raison": "Données absentes ou hors plage : " + ", ".join(champs)})
            continue

        resultat = predire_formulaire(formulaire)
        predictions.append({"station_code": code, "prediction": resultat["prediction"]})

    if not predictions:
        raise HTTPException(status_code=404, detail={
            "message": "Aucune station utilisable pour cette ville, cette date et ce polluant.",
            "stations_exclues": exclues,
        })

    return {
        "ville_id": demande.ville_id, "ville": villes[0]["nom_ville"],
        "jour": demande.jour, "polluant": demande.polluant,
        "prediction_moyenne": sum(p["prediction"] for p in predictions) / len(predictions),
        "unite": "µg/m³", "nombre_stations": len(predictions),
    }

