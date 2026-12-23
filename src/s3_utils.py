"""
s3_utils.py — Fonctions communes aux scripts d'extraction pour dialoguer avec S3.

Les identifiants sont lus dans le fichier .env (jamais écrits dans le code) :
    AWS_ACCESS_KEY_ID=...
    AWS_SECRET_ACCESS_KEY=...
    AWS_DEFAULT_REGION=eu-west-3
    S3_BUCKET=air-meteo-jedha-nd
"""

import io
import os

import pandas as pd
import boto3
from config import ARCHIVES, PREFIXE_METEO, PAYS
from botocore.exceptions import ClientError
from dotenv import find_dotenv, load_dotenv


def connecter_s3():
    """Charge le .env et renvoie (client S3, nom du bucket)."""
    load_dotenv(find_dotenv(usecwd=True))   # cherche le .env depuis le dossier de lancement, puis au-dessus (comme db_utils.py)

    bucket = os.getenv("S3_BUCKET")
    if not bucket:
        raise RuntimeError("S3_BUCKET manquant dans le fichier .env")

    s3 = boto3.client(
        "s3",
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
        region_name=os.getenv("AWS_DEFAULT_REGION"),
    )
    return s3, bucket


def existe_dans_s3(s3, bucket, cle):
    """True si le fichier `cle` existe déjà dans le bucket.

    head_object demande seulement les informations du fichier, sans le télécharger.
    """
    try:
        s3.head_object(Bucket=bucket, Key=cle)
        return True
    except ClientError as erreur:
        if erreur.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise   # autre problème (droits, réseau…) : on ne le cache pas


def lister_objets(s3, bucket, prefixe):
    """Associe chaque clé à son ETag sans télécharger le contenu."""
    objets = {}
    # S3 renvoie au maximum 1 000 objets par page.
    pages = s3.get_paginator("list_objects_v2")
    for page in pages.paginate(Bucket=bucket, Prefix=prefixe):
        for objet in page.get("Contents", []):
            objets[objet["Key"]] = objet["ETag"]
    return objets


def lister_cles(s3, bucket, prefixe):
    return set(lister_objets(s3, bucket, prefixe))


def inventaire_meteo(s3, bucket):
    """Une seule source par mois, même pendant la transition vers la France."""
    fichiers = {}
    for prefixe in (ARCHIVES, PREFIXE_METEO):
        for cle, etag in lister_objets(s3, bucket, prefixe).items():
            nom = cle.removeprefix(prefixe)
            if nom.startswith("era5_") and nom.endswith(".csv") and "/" not in nom:
                fichiers[nom] = (cle, etag)
    return fichiers


def lire_parquet_s3(s3, bucket, cle):
    """Le fichier reste en mémoire. Aucun fichier temporaire à nettoyer."""
    objet = s3.get_object(Bucket=bucket, Key=cle)
    return pd.read_parquet(io.BytesIO(objet["Body"].read()))


def lire_csv_fr(s3, bucket, cle, etag):
    # Si le fichier change pendant le traitement, S3 refuse la lecture.
    # Ainsi, on ne mémorise jamais le mauvais ETag dans Neon.
    objet = s3.get_object(Bucket=bucket, Key=cle, IfMatch=etag)
    df = pd.read_csv(io.BytesIO(objet["Body"].read()))
    return df.loc[df["countryCode"] == PAYS].copy()


def envoyer_octets(s3, bucket, cle, contenu):
    """Envoie un contenu binaire (bytes) dans S3, sans passer par le disque."""
    return s3.put_object(Bucket=bucket, Key=cle, Body=contenu)


def envoyer_dataframe_csv(s3, bucket, cle, df):
    """Envoie un DataFrame pandas dans S3, au format CSV."""
    contenu = df.to_csv(index=False).encode("utf-8")
    return envoyer_octets(s3, bucket, cle, contenu)["ETag"]
