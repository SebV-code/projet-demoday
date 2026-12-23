"""
check_connexions.py — Vérifie en une commande que tous les accès du projet fonctionnent.

À lancer après avoir rempli son fichier .env (copie de .env.example), depuis la racine du repo :
    python src/check_connexions.py

Tests effectués (chacun affiche OK ou ÉCHEC avec la cause) :
  1. variables présentes dans le .env
  2. bucket S3 (AWS)
  3. base PostgreSQL (Neon)
  4. API de l'EEA (mesures de qualité de l'air)
  5. Zenodo (métadonnées des stations)
  6. Google Earth Engine (météo ERA5)

Aucun secret n'est affiché : seulement les noms des variables et le résultat des tests.
Code de sortie : 0 si tout est OK, 1 sinon.
"""

import os
import sys

import requests
from config import URL_ZENODO
from dotenv import find_dotenv, load_dotenv

VARIABLES_REQUISES = [
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_DEFAULT_REGION",
    "S3_BUCKET",
    "DATABASE_URL",
    "GEE_PROJECT",
]

URL_API_EEA = "https://eeadmz1-downloads-api-appservice.azurewebsites.net/Country"


def test_variables():
    manquantes = [v for v in VARIABLES_REQUISES if not os.getenv(v)]
    if manquantes:
        raise RuntimeError("variables manquantes ou vides : " + ", ".join(manquantes))
    return f"{len(VARIABLES_REQUISES)} variables présentes"


def test_s3():
    from s3_utils import connecter_s3

    s3, bucket = connecter_s3()
    reponse = s3.list_objects_v2(Bucket=bucket, MaxKeys=1)
    return f"bucket « {bucket} » accessible ({reponse.get('KeyCount', 0)} fichier lu pour le test)"


def test_neon():
    from sqlalchemy import text

    from db_utils import connecter_db

    engine = connecter_db()   # même connexion que les scripts du projet
    # Libérer les ressources même si la requête échoue.
    try:
        with engine.connect() as conn:
            nom = conn.execute(text("SELECT current_database()")).scalar()
    finally:
        engine.dispose()
    return f"connecté à la base « {nom} »"


def test_api_eea():
    reponse = requests.get(URL_API_EEA, timeout=30)
    reponse.raise_for_status()
    return f"API joignable ({len(reponse.json())} pays référencés)"


def test_zenodo():
    # HEAD : demande seulement les informations du fichier, sans le télécharger
    reponse = requests.head(URL_ZENODO, timeout=30, allow_redirects=True)
    reponse.raise_for_status()
    return "fichier de métadonnées disponible"


def test_earth_engine():
    import ee

    from extract_meteo import connecter_earth_engine

    connecter_earth_engine()   # même connexion que le script (jeton local ou compte de service)
    ee.Number(1).getInfo()   # petit calcul côté Google pour vérifier que tout répond
    return f"connecté au projet « {os.getenv('GEE_PROJECT')} »"


TESTS = [
    (".env", test_variables),
    ("S3 (AWS)", test_s3),
    ("Neon (PostgreSQL)", test_neon),
    ("API EEA", test_api_eea),
    ("Zenodo", test_zenodo),
    ("Earth Engine", test_earth_engine),
]


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    chemin_env = find_dotenv(usecwd=True)
    if not chemin_env:
        print("ÉCHEC : aucun fichier .env trouvé. Copiez .env.example en .env et remplissez-le.")
        sys.exit(1)
    load_dotenv(chemin_env)
    print("Fichier .env utilisé :", chemin_env)
    print()

    echecs = []
    for nom, test in TESTS:
        try:
            message = test()
            print(f"  OK     {nom:<20} {message}")
        except Exception as erreur:
            echecs.append(nom)
            # Une exception réseau peut contenir une URL privée. On donne
            # le type de panne, sans recopier la chaîne de connexion.
            cause = type(erreur).__name__
            if nom == ".env":
                cause = str(erreur)
            print(f"  ÉCHEC  {nom:<20} {cause}")
    print()
    if echecs:
        print(f"{len(echecs)} test(s) en échec sur {len(TESTS)}.")
        if "Earth Engine" in echecs:
            print("Pour Earth Engine, une authentification est peut-être à (re)faire :")
            print('  dans un notebook : ee.Authenticate(auth_mode="notebook")')
        sys.exit(1)
    print(f"Tout est OK ({len(TESTS)} tests).")


if __name__ == "__main__":
    main()
