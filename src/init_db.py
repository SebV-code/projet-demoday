"""Initialiser une base Neon une seule fois à partir du schéma SQL du dépôt."""
from pathlib import Path

from db_utils import connecter_db


SCHEMA = Path(__file__).resolve().parents[1] / "sql/schema.sql"


def initialiser_schema(moteur):
    """Créer les tables manquantes, sans toucher aux tables existantes."""
    # schema.sql ne contient que des CREATE TABLE simples. On ignore les
    # commentaires et on exécute chaque instruction dans une même transaction.
    sql = "\n".join(ligne for ligne in SCHEMA.read_text(encoding="utf-8").splitlines()
                    if not ligne.lstrip().startswith("--"))
    with moteur.begin() as conn:
        for instruction in sql.split(";"):
            if instruction.strip():
                conn.exec_driver_sql(instruction)


def main():
    moteur = connecter_db()
    try:
        initialiser_schema(moteur)
        print("Schéma initialisé : les tables existantes sont conservées.")
    finally:
        moteur.dispose()


if __name__ == "__main__":
    main()
