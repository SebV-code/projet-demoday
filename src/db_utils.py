"""
db_utils.py — Fonctions communes pour se connecter à la base PostgreSQL (Neon).

L'adresse de connexion est lue dans le fichier .env (jamais écrite dans le code) :
    DATABASE_URL=postgresql://utilisateur:mot_de_passe@hote/neondb?sslmode=require
"""

import os

from dotenv import find_dotenv, load_dotenv
from sqlalchemy import create_engine


def connecter_db():
    """Charge le .env et renvoie un « engine » SQLAlchemy connecté à la base Neon."""
    load_dotenv(find_dotenv(usecwd=True))

    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL manquant dans le fichier .env")

    # Indique à SQLAlchemy d'utiliser le pilote psycopg (version 3)
    url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    # La connexion réseau ne sera ouverte qu’au premier connect() ou begin().
    return create_engine(url)
