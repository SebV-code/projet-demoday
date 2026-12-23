"""Contrôle quotidien indépendant. Aucune lecture de S3 ni écriture en base."""
import json
import sys

from sqlalchemy import text
from db_utils import connecter_db


def recent(moteur):
    # Les deux chaînes doivent avoir abouti dans la même exécution.
    with moteur.connect() as conn:
        return conn.scalar(text("""
            SELECT EXISTS (
                SELECT execution FROM historique_actualisations
                WHERE date_fin >= CURRENT_TIMESTAMP - INTERVAL '8 days'
                  AND statut IN ('succes','avertissement')
                  AND pipeline IN ('pollution','meteo')
                GROUP BY execution HAVING COUNT(DISTINCT pipeline) = 2
            )
        """))


def main():
    try:
        moteur = connecter_db()
        try:
            ok = recent(moteur)
        finally:
            moteur.dispose()
        message = "Actualisation récente" if ok else "Aucune actualisation complète depuis huit jours"
    except Exception as exc:
        ok = False
        message = "Historique inaccessible / " + type(exc).__name__
    print(json.dumps({"severity": "INFO" if ok else "ERROR", "message": message}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
