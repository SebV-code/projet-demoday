"""Simulations locales. Aucun secret, accès réseau ou compte cloud requis."""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "deploy")]
import gcp
import pipeline as pl
import surveillance


class Controles(unittest.TestCase):
    def setUp(self):
        self.db = create_engine("sqlite://")
        self.addCleanup(self.db.dispose)
        horloge = patch.object(pl, "maintenant", return_value=datetime(2013, 1, 4, tzinfo=timezone.utc))
        horloge.start()
        self.addCleanup(horloge.stop)
        with self.db.begin() as conn:
            conn.execute(text(pl.SCHEMA.read_text().replace("BIGSERIAL", "INTEGER")))

    def test_controle_france(self):
        donnees = pd.DataFrame(dict(code_pays=["FR", "CH", "FR"],
                                     date=["2013-01-01", "2013-01-02", "2013-01-03"]))
        donnees.to_sql("mesures_journalieres", self.db, index=False)
        bilan = pl.controler(self.db, "pollution")
        self.assertEqual(bilan["jours_manquants"], 1)
        self.assertEqual(bilan["statut"], "avertissement")

    def extraction(self, fichiers=2):
        return dict(statut="succes", fichiers=fichiers, debut=pl.maintenant())

    def test_echec_meteo(self):
        with patch.object(pl.extract_meteo, "main", side_effect=ValueError("secret")), patch.object(pl.load_meteo, "main") as chargement, patch.object(pl, "journal") as journal:
            resultat = pl.extraire("meteo")
            self.assertEqual(resultat["statut"], "echec")
            self.assertEqual(resultat["erreur"], "ValueError")
            self.assertNotIn("secret", str(journal.call_args_list))
            chargement.assert_not_called()

    def test_historique(self):
        with patch.object(pl.load_meteo, "main", return_value=132), patch.object(pl, "controler", return_value={"statut":"succes", "jours_manquants":0}):
            self.assertEqual(pl.executer(self.db, "meteo", self.extraction()), "succes")
        with self.db.connect() as conn:
            row = conn.execute(text("SELECT * FROM historique_actualisations")).mappings().one()
            self.assertEqual(row["lignes_traitees"], 132)
            self.assertEqual(row["fichiers_actualises"], 2)

    def test_verrou_sql_refuse(self):
        moteur = MagicMock()
        conn = moteur.connect.return_value.execution_options.return_value.__enter__.return_value
        conn.scalar.return_value = False
        with patch.object(pl, "connecter_db", return_value=moteur), patch.object(pl, "executer") as lancer:
            resultats = {}
            self.assertFalse(pl.charger_neon({nom:self.extraction() for nom in pl.SEUILS}, resultats))
            lancer.assert_not_called()
            self.assertEqual(resultats, {"pollution":"echec", "meteo":"echec"})

    def test_alerte_absence(self):
        with patch.object(surveillance, "connecter_db"), patch.object(surveillance, "recent", return_value=False):
            self.assertEqual(surveillance.main(), 1)

    def test_extractions_avant_neon_indisponible(self):
        ordre = []
        def extraire(nom):
            ordre.append("S3/"+nom)
            return 2
        def neon():
            ordre.append("Neon")
            raise RuntimeError("Quota")
        with patch.object(pl.extract_eea, "main", side_effect=lambda:extraire("pollution")), patch.object(pl.extract_meteo, "main", side_effect=lambda:extraire("meteo")), patch.object(pl, "connecter_db", side_effect=neon), patch.object(pl, "journal") as journal:
            self.assertEqual(pl.main(), 1)
            self.assertEqual(ordre, ["S3/pollution", "S3/meteo", "Neon"])
            bilan = journal.call_args.kwargs
            self.assertEqual(bilan["extractions"], {"pollution":"succes", "meteo":"succes"})
            self.assertEqual(bilan["chargements"], {"pollution":"echec", "meteo":"echec"})

    def test_echec_extraction_pollution_charge_meteo(self):
        moteur = MagicMock()
        with patch.object(pl.extract_eea, "main", side_effect=SystemExit(1)), patch.object(pl.extract_meteo, "main", return_value=3) as meteo, patch.object(pl, "connecter_db", return_value=moteur), patch.object(pl, "executer", return_value="succes") as charger:
            self.assertEqual(pl.main(), 1)
            meteo.assert_called_once()
            self.assertEqual(charger.call_count, 1)
            self.assertEqual(charger.call_args.args[1], "meteo")

    def test_deux_chargements_meme_si_le_premier_echoue(self):
        moteur = MagicMock()
        with patch.object(pl, "extraire", return_value=self.extraction()) as extraire, patch.object(pl, "connecter_db", return_value=moteur), patch.object(pl, "executer", side_effect=[RuntimeError(), "succes"]) as executer:
            self.assertEqual(pl.main(), 1)
            self.assertEqual(extraire.call_count, 2)
            self.assertEqual(executer.call_count, 2)

    def test_aucun_neon_si_aucune_extraction_validee(self):
        with patch.object(pl.extract_eea, "main", side_effect=RuntimeError()), patch.object(pl.extract_meteo, "main", side_effect=RuntimeError()), patch.object(pl, "connecter_db") as connecter:
            self.assertEqual(pl.main(), 1)
            connecter.assert_not_called()

    def test_bilan_chargement_meme_si_historique_inaccessible(self):
        moteur = MagicMock()
        moteur.begin.side_effect = RuntimeError()
        with patch.object(pl.load_meteo, "main", return_value=132) as charge, patch.object(pl, "controler", return_value={"statut":"succes"}), patch.object(pl, "journal") as journal:
            self.assertEqual(pl.executer(moteur, "meteo", self.extraction()), "echec")
            charge.assert_called_once()
            self.assertEqual(journal.call_args.kwargs["statut"], "succes")
            self.assertFalse(journal.call_args.kwargs["historique_ok"])

    def test_executer_charge_puis_ecrit_bilan_echec(self):
        with patch.object(pl.load_meteo, "main", side_effect=ValueError("secret")):
            self.assertEqual(pl.executer(self.db, "meteo", self.extraction()), "echec")
        with self.db.connect() as conn:
            row = conn.execute(text("SELECT * FROM historique_actualisations")).mappings().one()
            self.assertEqual(row["message_erreur"], "chargement / ValueError")
            self.assertTrue(row["date_fin"])


class Deploiement(unittest.TestCase):
    def test_image(self):
        with tempfile.TemporaryDirectory() as dossier:
            destination = Path(dossier)
            gcp.contexte(destination)
            fichiers = [p for p in destination.rglob("*") if p.is_file()]
            self.assertEqual(len(fichiers), len(gcp.SCRIPTS)+4)
            self.assertFalse(any(p.name.startswith(".") for p in fichiers))
            self.assertTrue((destination/"data/reference/villes.csv").is_file())
            self.assertTrue((destination/"src/pipeline.py").is_file())

    def test_horaire(self):
        with patch.object(gcp, "gc", side_effect=["", "", "ENABLED"]) as cli:
            gcp.planifier(gcp.JOB, "0 6 * * 1", "test")
            args = cli.call_args_list[1].args
            self.assertIn("--schedule=0 6 * * 1", args)
            self.assertIn("--time-zone=Europe/Paris", args)
            self.assertIn("--oauth-service-account-email=test", args)

    def test_planifier_meme_si_neon_indisponible(self):
        # La mise à jour des sources ne dépend pas du quota Neon.
        with patch.object(sys, "argv", ["gcp.py", "planifier"]), patch.object(gcp, "prevol"), patch.object(gcp, "compte_service", return_value="horloge"), patch.object(gcp, "planifier") as planifier:
            gcp.main()
            planifier.assert_called_once_with(gcp.JOB, "0 6 * * 1", "horloge")

    def test_secrets(self):
        with patch.object(gcp, "gc", return_value="") as cli:
            gcp.secrets({nom:"confidentiel" for nom in gcp.SECRETS}, "pipeline", False)
            for appel in cli.call_args_list:
                self.assertNotIn("confidentiel", str(appel.args))
            self.assertEqual(sum("entree" in appel.kwargs for appel in cli.call_args_list), 3)

    def test_maj_image_seulement(self):
        with patch.object(sys, "argv", ["gcp.py", "maj"]), patch.object(gcp, "prevol"), patch.object(gcp, "construire", return_value="image:v2"), patch.object(gcp, "gc") as cli:
            gcp.main()
            cli.assert_called_once_with("run", "jobs", "update", gcp.JOB,
                                        "--region="+gcp.REGION, "--image=image:v2", afficher=True)

    def test_alertes_scheduler_et_cloud_run(self):
        # Vérifier la règle envoyée à Monitoring sans requêtes réseau.
        with patch.object(gcp, "gc", return_value="token"), patch.object(gcp.requests, "Session") as session:
            requete = session.return_value.request
            canal = {"type": "email", "labels": {"email_address": "test@example.com"}, "name": "canal"}
            reponses = [{"notificationChannels": [canal]}, {"alertPolicies": []}, {}]
            requete.side_effect = [MagicMock(ok=True, **{"json.return_value": r}) for r in reponses]
            gcp.alertes("test@example.com")
            politique = requete.call_args.kwargs["json"]
            filtre = politique["conditions"][0]["conditionMatchedLog"]["filter"]
            self.assertIn('resource.type="cloud_run_job"', filtre)
            self.assertIn('resource.labels.job_name="pollution-meteo"', filtre)
            self.assertIn('resource.type="cloud_scheduler_job"', filtre)
            self.assertIn('resource.labels.job_id="pollution-meteo"', filtre)
            self.assertNotIn("pollution-surveillance", filtre)
            self.assertEqual(politique["notificationChannels"], ["canal"])
