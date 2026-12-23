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
    Pour les fichiers récents, une requête HTTP conditionnelle peut éviter le
    téléchargement. Si le serveur renvoie le fichier, on compare son contenu
    avant de le publier. Le suivi des versions est conservé dans S3.

LIMITE CONNUE : un fichier VÉRIFIÉ déjà présent dans S3 n'est pas retéléchargé, même si
l'EEA l'a modifié depuis. Pour forcer la mise à jour, mettre FORCER = True.

En cas d'échec (après toutes les tentatives), le script se termine avec le code 1 :
le workflow GitHub Actions s'arrête alors avant le chargement dans la base.

Lancement, depuis la racine du repo :
    python src/extract_eea.py
"""

import hashlib
import json
import sys
from collections import Counter
import time

from urllib.parse import urlsplit
import requests
from botocore.exceptions import BotoCoreError, ClientError
from config import PAYS, POLLUANTS, PREFIXES_EEA

from s3_utils import connecter_s3, envoyer_octets, lister_objets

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
        "suivre": False,
    },
    {
        "nom": "non vérifiées (E2a)",
        "dataset": 1,
        "prefixe": PREFIXES_EEA["E2a"],
        "suivre": True,
    },
]

FORCER = False         # True = télécharger et réécrire tous les fichiers, E1a inclus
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


def lire_suivi(s3, bucket, cle, objets):
    """Le premier passage fonctionne même si le fichier de suivi n’existe pas."""
    if cle not in objets or FORCER:
        return {}
    contenu = s3.get_object(Bucket=bucket, Key=cle)["Body"].read()
    return json.loads(contenu)


def synchroniser_fichier(session, s3, bucket, url, cle, ancien):
    """Renvoie la nouvelle fiche de suivi, le résultat et les octets reçus."""
    # L’ETag EEA identifie une version chez le fournisseur. Seul le serveur
    # EEA peut confirmer qu’elle est encore actuelle. Ne jamais lui envoyer
    # l’ETag S3, qui concerne notre propre copie.
    entetes = {}
    if ancien.get("etag_eea"):
        entetes["If-None-Match"] = ancien["etag_eea"]

    reponse = session.get(url, headers=entetes, timeout=120)
    # Certains hébergeurs refusent les requêtes conditionnelles.
    # Dans ce cas, on revient à un GET ordinaire et on compare le contenu.
    if entetes and reponse.status_code in (400, 412, 501):
        reponse = session.get(url, timeout=120)
    if reponse.status_code == 304 and entetes:
        # S3 contient encore la bonne version. Aucun Parquet reçu ni envoyé.
        return ancien, "non_telecharge", 0

    reponse.raise_for_status()
    contenu = reponse.content
    # Certains serveurs renvoient une page d’erreur avec un statut 200.
    # Contrôler les marqueurs Parquet avant de remplacer un fichier valide.
    if reponse.status_code != 200 or not contenu.startswith(b"PAR1") or not contenu.endswith(b"PAR1"):
        raise ValueError("Réponse EEA inattendue ou Parquet incomplet")

    # Si le serveur ignore la condition HTTP ou ne fournit aucun ETag,
    # la comparaison des empreintes évite quand même les doublons dans S3.
    empreinte = hashlib.sha256(contenu).hexdigest()
    if empreinte == ancien.get("sha256"):
        etag_s3 = ancien["etag_s3"]
        resultat = "identique"
    else:
        envoi = envoyer_octets(s3, bucket, cle, contenu)
        etag_s3 = envoi["ETag"]
        resultat = "envoye"

    fiche = {"etag_eea": reponse.headers.get("ETag"), "etag_s3": etag_s3, "sha256": empreinte}
    return fiche, resultat, len(contenu)


def transferer(session, s3, bucket, url, cle, ancien):
    """Laisser au serveur cinq puis dix secondes pour récupérer en cas de panne."""
    for essai in range(1, NB_ESSAIS + 1):
        try:
            return synchroniser_fichier(session, s3, bucket, url, cle, ancien)
        except (requests.RequestException, BotoCoreError, ClientError, ValueError) as erreur:
            print(f"Essai {essai}/{NB_ESSAIS} pour {cle} : {type(erreur).__name__}")
            if essai < NB_ESSAIS:
                time.sleep(5 * essai)
    return None


def extraire_jeu(s3, bucket, jeu, stats=None):
    """Comparer les versions des Parquet sans requête HEAD par fichier."""
    prefixe = jeu["prefixe"]
    dossier = f"{prefixe}{PAYS}/"
    print(f"\n=== Données {jeu['nom']} vers {dossier} ===")
    urls = demander_urls(PAYS, jeu["dataset"])
    objets = lister_objets(s3, bucket, dossier)

    # Un seul fichier JSON pour les mesures récentes, partagé entre le PC
    # et GitHub Actions. Les lecteurs de pollution ne lisent que les .parquet.
    cle_suivi = dossier + "suivi_eea.json"
    suivi = lire_suivi(s3, bucket, cle_suivi, objets) if jeu["suivre"] else {}
    nouveau = suivi.copy()
    bilan = Counter()
    echecs = []

    # Réutiliser la connexion HTTP entre les requêtes vers le même serveur.
    with requests.Session() as session:
        for numero, url in enumerate(urls, start=1):
            cle = cle_s3_depuis_url(url, prefixe)
            if numero % 50 == 0:
                print(f"  {numero} / {len(urls)}")

            # E1a reste une archive. On conserve les fichiers déjà présents.
            if not jeu["suivre"] and cle in objets and not FORCER:
                bilan["archives"] += 1
                continue

            ancien = suivi.get(cle, {})
            # Si quelqu’un a remplacé ou supprimé la copie S3, le suivi
            # précédent ne garantit plus son contenu. Reprendre le fichier.
            if cle not in objets or objets[cle] != ancien.get("etag_s3"):
                ancien = {}

            transfert = transferer(session, s3, bucket, url, cle, ancien)
            if transfert is None:
                echecs.append(cle)
                continue

            fiche, resultat, taille = transfert
            if jeu["suivre"]:
                nouveau[cle] = fiche
            bilan[resultat] += 1
            bilan["recus"] += taille
            if resultat == "envoye":
                bilan["envois"] += taille

    # Une panne sur un capteur ne doit pas faire perdre le suivi des autres.
    # Une relance à l’identique n’écrit même pas le JSON.
    if nouveau != suivi:
        envoyer_octets(s3, bucket, cle_suivi, json.dumps(nouveau, sort_keys=True).encode())

    print(f"{len(urls)} fichiers EEA, {bilan['archives']} archives conservées, "
          f"{bilan['non_telecharge']} téléchargements évités (HTTP 304), "
          f"{bilan['identique']} fichiers reçus identiques.")
    print(f"Parquet : {bilan['recus'] / 1e6:.2f} Mo reçus, {bilan['envoye']} envoyés "
          f"vers S3 ({bilan['envois'] / 1e6:.2f} Mo), {len(echecs)} échecs.")
    for cle in echecs:
        print("  Échec :", cle)
    if stats is not None:
        stats.update(bilan)
    return echecs


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------

def main():
    s3, bucket = connecter_s3()

    echecs = []
    stats = Counter()
    for jeu in JEUX_DE_DONNEES:
        echecs += extraire_jeu(s3, bucket, jeu, stats)

    if echecs:
        print(f"\n{len(echecs)} fichier(s) en échec au total : relancer le script pour les retenter.")
        # Code de sortie 1 : signale l'échec (GitHub Actions n'exécute alors pas le chargement)
        sys.exit(1)
    return stats["envoye"]


if __name__ == "__main__":
    main()
