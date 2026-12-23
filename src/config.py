"""Paramètres communs des traitements français. Les secrets restent dans .env."""
from pathlib import Path

PAYS = "FR"
POLLUANTS = {8: "NO2", 7: "O3"}
PREFIXES_EEA = {"E1a": "data/raw/", "E2a": "data/raw/eea_non_verifiees/"}

NOM_FICHIER = "EEA_stations_meta_table.parquet"
CLE_METADONNEES = f"data/raw/metadata/{NOM_FICHIER}"
URL_ZENODO = f"https://zenodo.org/records/17085064/files/{NOM_FICHIER}?download=1"

# Les CSV mixtes historiques restent intacts. Pour un même mois, la version
# France est prioritaire dès que le script a terminé de la publier.
ARCHIVES = "data/raw/era5/"
PREFIXE_METEO = "data/raw/era5_fr/"
CACHE_METEO = "data/raw/era5_fr/mois_valides.json"

# Chemin relatif au dépôt, même si Python est lancé depuis un autre dossier.
FICHIER_VILLES = Path(__file__).resolve().parents[1] / "data/reference/villes.csv"
