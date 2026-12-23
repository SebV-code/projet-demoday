"""
extract_eea.py — Mesures de qualité de l'air (NO2 et O3, France) → S3.

Source : service de téléchargement de l'Agence européenne pour l'environnement (EEA)
         https://eeadmz1-downloads-webapp.azurewebsites.net/
Les mesures sont fournies sous forme d'un fichier parquet par point de mesure
(une station x un polluant).

Deux jeux de données sont extraits, chacun dans son propre dossier S3 :

  - données VÉRIFIÉES (E1a) : validées par les pays, publiées avec environ un an de décalage.
    → data/raw/<PAYS>/                       ex. data/raw/FR/SPO-FR01016_8.parquet
    Servent à l'entraînement du modèle. Un fichier déjà présent n'est pas retéléchargé.

  - données NON VÉRIFIÉES (E2a) : transmises en continu, couvrent la période récente
    que les données vérifiées n'ont pas encore rattrapée.
    → data/raw/eea_non_verifiees/<PAYS>/
    Servent à comparer les prédictions du modèle à des mesures récentes.
    Ces fichiers changent chaque jour : ils sont REMPLACÉS à chaque lancement
    (le versioning du bucket conserve les anciennes versions).

Fonctionnement, pour chaque jeu de données :
  1. on demande à l'API EEA la liste des URL des fichiers parquet (pays x polluants) ;
  2. on regarde quels fichiers sont déjà dans S3 ;
  3. on télécharge et on envoie les fichiers manquants (ou tous, si le jeu est à remplacer).

LIMITE CONNUE : un fichier VÉRIFIÉ déjà présent dans S3 n'est pas retéléchargé, même si
l'EEA l'a modifié depuis. Pour forcer la mise à jour, mettre FORCER = True.

En cas d'échec (après toutes les tentatives), le script se termine avec le code 1 :
le workflow GitHub Actions s'arrête alors avant le chargement dans la base.

Lancement, depuis la racine du repo :
    python src/extract_eea.py
"""

import sys
import time

from urllib.parse import urlsplit
import requests
from botocore.exceptions import BotoCoreError, ClientError
from config import PAYS, POLLUANTS, PREFIXES_EEA

from s3_utils import connecter_s3, envoyer_octets, lister_cles

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

API_URLS = "https://eeadmz1-downloads-api-appservice.azurewebsites.net/ParquetFile/urls"

VOCABULAIRE = "http://dd.eionet.europa.eu/vocabulary/aq/pollutant/"
JEUX_DE_DONNEES = [
    {
        "nom": "vérifiées (E1a)",
        "dataset": 2,
        "prefixe": PREFIXES_EEA["E1a"],
        "remplacer": False,
    },
    {
        "nom": "non vérifiées (E2a)",
        "dataset": 1,
        "prefixe": PREFIXES_EEA["E2a"],
        "remplacer": True,
    },
]

FORCER = False         # True = remplacer aussi les fichiers vérifiés déjà présents
NB_ESSAIS = 3          # tentatives par fichier avant abandon


# ---------------------------------------------------------------------------
# Fonctions
# ---------------------------------------------------------------------------

def demander_urls(pays, dataset):
    """Demande à l'API EEA la liste des URL des fichiers parquet pour un pays et un jeu de données."""
    requete = {
        "countries": [pays],
        "cities": [],
        "pollutants": [VOCABULAIRE + str(code) for code in POLLUANTS],
        "dataset": dataset,
        "source": "API",
    }
    reponse = requests.post(API_URLS, json=requete, timeout=120)
    reponse.raise_for_status()

    # La réponse est un texte, une URL par ligne (avec une ligne d'en-tête) :
    # on ne garde que les lignes qui sont des adresses web.
    urls = set()
    for ligne in reponse.text.splitlines():
        url = ligne.strip()
        if url.startswith(("https://", "http://")):
            urls.add(url)
    if not urls:
        raise ValueError(f"Aucun fichier EEA pour {pays}, jeu {dataset}")
    return sorted(urls)


def cle_s3_depuis_url(url, prefixe):
    """Ignorer les paramètres de téléchargement après le nom du fichier."""
    chemin = urlsplit(url).path
    pays, nom = chemin.split("/")[-2:]
    if pays != PAYS or not nom.endswith(".parquet"):
        raise ValueError(f"Chemin EEA inattendu : {chemin}")
    return f"{prefixe}{pays}/{nom}"


def telecharger_et_envoyer(s3, bucket, url, cle):
    """Télécharge un fichier parquet et l'envoie dans S3, avec quelques tentatives.

    Renvoie la taille envoyée (en octets), ou None en cas d'échec.
    """
    for essai in range(1, NB_ESSAIS + 1):
        try:
            reponse = requests.get(url, timeout=120)
            reponse.raise_for_status()
            envoyer_octets(s3, bucket, cle, reponse.content)
            return len(reponse.content)
        except (requests.RequestException, BotoCoreError, ClientError) as erreur:
            print(f"  Essai {essai}/{NB_ESSAIS} échoué pour {cle} → {erreur}")
            if essai < NB_ESSAIS:
                time.sleep(5 * essai)   # on attend un peu plus à chaque essai
    return None


def extraire_jeu(s3, bucket, jeu):
    """Extrait un jeu de données (vérifiées ou non vérifiées) vers son dossier S3."""
    prefixe = jeu["prefixe"]
    remplacer = jeu["remplacer"] or FORCER
    print(f"\n=== Données {jeu['nom']} → {prefixe}<PAYS>/ ===")

    urls = demander_urls(PAYS, jeu["dataset"])
    # Les fichiers récents sont remplacés à chaque passage. Inutile de
    # demander à S3 lesquels existent déjà dans ce cas.
    deja_la = set()
    if not remplacer:
        deja_la = lister_cles(s3, bucket, f"{prefixe}{PAYS}/")

    a_faire = []
    for url in urls:
        cle = cle_s3_depuis_url(url, prefixe)
        if cle not in deja_la:
            a_faire.append((url, cle))
    print(len(a_faire), "fichiers à télécharger")

    # 4. Téléchargement et envoi
    echecs = []
    octets = 0
    for numero, (url, cle) in enumerate(a_faire, start=1):
        if numero % 50 == 0:
            print(f"  {numero} / {len(a_faire)}")
        taille = telecharger_et_envoyer(s3, bucket, url, cle)
        if taille is None:
            echecs.append(cle)
        else:
            octets += taille

    # 5. Bilan
    print(f"Terminé : {len(a_faire) - len(echecs)} fichier(s) envoyé(s) "
          f"({octets / 1e6:.1f} Mo), {len(echecs)} échec(s).")
    for cle in echecs:
        print("  Échec :", cle)
    return echecs


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    s3, bucket = connecter_s3()

    echecs = []
    for jeu in JEUX_DE_DONNEES:
        echecs += extraire_jeu(s3, bucket, jeu)

    if echecs:
        print(f"\n{len(echecs)} fichier(s) en échec au total : relancer le script pour les retenter.")
        # Code de sortie 1 : signale l'échec (GitHub Actions n'exécute alors pas le chargement)
        sys.exit(1)


if __name__ == "__main__":
    main()
