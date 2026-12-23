"""Extraire vers S3, puis charger Neon. Chaque étape a son propre bilan."""
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from db_utils import connecter_db
import extract_eea
import extract_meteo
import filtre_pollution
import load_meteo

EXECUTION = os.getenv("CLOUD_RUN_EXECUTION") or str(uuid.uuid4())
# Jours de décalage tolérés. ERA5 est publié avec plus de retard que l’EEA.
SEUILS = {"pollution": 2, "meteo": 14}
SCHEMA = Path(__file__).resolve().parents[1] / "sql/historique_actualisations.sql"


def journal(message, niveau="INFO", **details):
    """Cloud Logging reconnaît automatiquement severity dans une ligne JSON."""
    print(json.dumps(dict(message=message, severity=niveau, execution=EXECUTION,
                          **details), ensure_ascii=False), flush=True)


def maintenant():
    return datetime.now(timezone.utc)


def controler(moteur, nom):
    """Une date présente ne garantit pas la couverture de toutes les villes."""
    if nom == "meteo":
        sql = """
            SELECT date_utc AS jour, COUNT(*) AS n
            FROM meteo_journaliere JOIN villes USING (ville_id)
            WHERE code_pays='FR' GROUP BY date_utc
        """
    else:
        sql = """
            SELECT date AS jour, COUNT(*) AS n FROM mesures_journalieres
            WHERE code_pays='FR' GROUP BY date
        """
    with moteur.connect() as conn:
        dates = pd.read_sql(text(sql), conn, parse_dates=["jour"])
    dates = dates[dates.jour >= "2013-01-01"]
    if dates.empty:
        raise ValueError("table vide")
    fin = dates.jour.max().date()
    age = (maintenant().date() - fin).days
    if age < 1:
        raise ValueError("date hors période")
    # Séparer les lacunes internes de la latence normale du fournisseur.
    nb_attendu = (fin - datetime(2013, 1, 1).date()).days + 1
    trous = nb_attendu - len(dates)
    if nom == "meteo":
        trous += int((dates.n != len(load_meteo.IDS_FR)).sum())
    statut = "avertissement" if trous or age > SEUILS[nom] else "succes"
    return dict(statut=statut, derniere_date=fin.isoformat(), jours_manquants=trous,
                retard_jours=age)


def extraire(nom):
    """S3 est indépendant de Neon : ne pas ouvrir de connexion SQL ici."""
    debut = maintenant()
    journal("Début", phase="extraction", pipeline=nom)
    bilan = dict(statut="echec", fichiers=0, erreur=None)
    try:
        # Les scripts publient et contrôlent les fichiers dans S3 eux-mêmes.
        fonction = extract_eea.main if nom == "pollution" else extract_meteo.main
        bilan["fichiers"] = fonction()
        bilan["statut"] = "succes"
    except (Exception, SystemExit) as exc:
        # Ne jamais envoyer une URL signée ou un mot de passe aux journaux.
        bilan["erreur"] = type(exc).__name__

    journal("Bilan", "INFO" if bilan["statut"] == "succes" else "ERROR",
            phase="extraction", pipeline=nom,
            duree_s=round((maintenant()-debut).total_seconds()), **bilan)
    return dict(bilan, debut=debut)


def executer(moteur, nom, extraction):
    """Charger une chaîne et, lorsque Neon le permet, enregistrer son historique."""
    debut = maintenant()
    journal("Début", phase="chargement", pipeline=nom)
    identifiant = None
    historique_ok = True
    # Le début SQL est conservé pour repérer les arrêts brutaux pendant le
    # chargement. Un problème d'historique ne doit pas interdire le chargement.
    try:
        with moteur.begin() as conn:
            identifiant = conn.execute(text("""
                INSERT INTO historique_actualisations (execution, pipeline, date_debut, statut)
                VALUES (:execution, :nom, :debut, 'en_cours') RETURNING id
            """), dict(execution=EXECUTION, nom=nom,
                       debut=extraction["debut"])).scalar_one()
    except Exception as exc:
        historique_ok = False
        journal("Historique inaccessible", "ERROR", pipeline=nom, erreur=type(exc).__name__)

    etape = "chargement"
    bilan = dict(statut="echec", fichiers=extraction["fichiers"], lignes=0,
                 derniere_date=None, jours_manquants=None, erreur=None)
    try:
        if nom == "pollution":
            if filtre_pollution.charger(moteur, pd.Timestamp.now(tz="UTC").tz_localize(None), bilan):
                raise RuntimeError("chargement refusé")
        else:
            bilan["lignes"] = load_meteo.main()
        etape = "controle"
        bilan.update(controler(moteur, nom))
    except (Exception, SystemExit) as exc:
        bilan["erreur"] = f"{etape} / {type(exc).__name__}"

    fin = maintenant()
    if identifiant is not None:
        try:
            with moteur.begin() as conn:
                conn.execute(text("""
                    UPDATE historique_actualisations SET date_fin=:fin, statut=:statut,
                        fichiers_actualises=:fichiers, lignes_traitees=:lignes,
                        derniere_date=:derniere_date, jours_manquants=:jours_manquants,
                        message_erreur=:erreur WHERE id=:id
                """), dict(bilan, id=identifiant, fin=fin))
        except Exception as exc:
            historique_ok = False
            journal("Historique inaccessible", "ERROR", pipeline=nom, erreur=type(exc).__name__)

    niveau = {"succes": "INFO", "avertissement": "WARNING", "echec": "ERROR"}
    journal("Bilan", niveau[bilan["statut"]], phase="chargement", pipeline=nom,
            duree_s=round((fin-debut).total_seconds()), historique_ok=historique_ok, **bilan)
    # Signaler aussi un échec d'audit au planificateur et à la surveillance.
    return bilan["statut"] if historique_ok else "echec"


def charger_neon(extractions, resultats):
    """Un verrou PostgreSQL protège uniquement la phase de chargement."""
    moteur = None
    eligibles = [nom for nom in SEUILS if extractions[nom]["statut"] == "succes"]
    if not eligibles:
        return
    try:
        moteur = connecter_db()
        with moteur.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if not conn.scalar(text("SELECT pg_try_advisory_lock(7100626)")):
                raise RuntimeError("Chargement déjà en cours")
            try:
                # La table d'historique est utile, mais Cloud Logging reste
                # disponible même lorsque cette création ou Neon échoue.
                try:
                    conn.execute(text(SCHEMA.read_text(encoding="utf-8")))
                except Exception as exc:
                    journal("Création historique impossible", "ERROR", erreur=type(exc).__name__)

                for nom in eligibles:
                    try:
                        resultats[nom] = executer(moteur, nom, extractions[nom])
                    except (Exception, SystemExit) as exc:
                        resultats[nom] = "echec"
                        journal("Bilan", "ERROR", phase="chargement", pipeline=nom,
                                statut="echec", erreur=type(exc).__name__)
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(7100626)"))
    except Exception as exc:
        # Exemple : quota Neon épuisé. Les extractions sont déjà terminées.
        # Chaque chargement qui n'a pas démarré reçoit un bilan explicite.
        journal("Erreur infrastructure Neon", "ERROR", erreur=type(exc).__name__)
        for nom in eligibles:
            if nom not in resultats:
                resultats[nom] = "echec"
                journal("Bilan", "ERROR", phase="chargement", pipeline=nom,
                        statut="echec", erreur="Neon / " + type(exc).__name__)
        return False
    finally:
        if moteur is not None:
            moteur.dispose()
    return True


def main():
    # 1. Terminer toutes les extractions avant de tenter le moindre accès SQL.
    extractions = {nom: extraire(nom) for nom in SEUILS}
    # 2. Ne pas charger une source dont la publication a échoué. Les fichiers
    # déjà publiés dans S3 sont conservés et seront repris au prochain passage.
    resultats = {}
    for nom, bilan in extractions.items():
        if bilan["statut"] != "succes":
            resultats[nom] = "ignore"
            journal("Bilan", "ERROR", phase="chargement", pipeline=nom,
                    statut="ignore", erreur="Extraction en echec")
    neon_ok = charger_neon(extractions, resultats)
    # 3. Un résultat global en échec déclenche une alerte, sans annuler les
    # étapes qui ont déjà réussi. Les bilans individuels montrent lesquelles.
    echec = neon_ok is False or any(s in ("echec", "ignore") for s in resultats.values())
    niveau = "ERROR" if echec else ("WARNING" if "avertissement" in resultats.values() else "INFO")
    journal("Actualisation terminee", niveau,
            extractions={nom: b["statut"] for nom, b in extractions.items()},
            chargements=resultats)
    return int(echec)


if __name__ == "__main__":
    sys.exit(main())
