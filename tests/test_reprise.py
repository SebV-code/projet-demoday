"""Tests de rattrapage sans réseau, avec une base SQLite en mémoire."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import filtre_pollution as fp


class Reprise(unittest.TestCase):
    def setUp(self):
        self.db = create_engine("sqlite://")
        self.addCleanup(self.db.dispose)
        self.now = pd.Timestamp("2026-12-23 14:00")
        config = patch.multiple(fp, DEBUT_HISTORIQUE="2026-12-10", MODE="quotidien")
        config.start()
        self.addCleanup(config.stop)

    def ajouter(self, dates, pays="FR"):
        with self.db.begin() as conn:
            conn.execute(text(fp.CREATION_TABLE))
            for date in dates:
                conn.execute(text("""
                    INSERT INTO mesures_journalieres VALUES
                    (:station, :pays, 'O3', :jour, 42, 42)
                """), dict(station=pays+"01016", pays=pays, jour=date.date()))

    def source(self, debut, fin):
        heures = pd.date_range(debut, fin, freq="h", inclusive="left") + fp.DECALAGE_EEA
        return pd.DataFrame(dict(Start=heures, End=heures+pd.Timedelta(hours=1),
                                 Samplingpoint="FR/SPO-FR01016_7", Pollutant=7,
                                 Value=20., Validity=4, AggType="hour", Unit="ug.m-3"))

    def test_trous_et_relance(self):
        dates = pd.date_range("2026-12-10", "2026-12-22")
        trous = dates[[2, 3, 5, 12]]
        self.ajouter(dates.difference(trous))
        self.ajouter(trous, "CH")
        self.assertTrue(fp.jours_manquants(self.db, self.now).equals(trous))
        brut = self.source("2026-12-10", "2026-12-23")
        # La première moyenne du 12 inclut 7 mesures à 100 et une à 20.
        brut.loc[brut.Start.between("2026-12-11 18:00", "2026-12-12 00:00"), "Value"] = 100.
        with patch.object(fp, "connecter_s3", return_value=(None, "test")) as s3,              patch.object(fp, "lister_cles", return_value=["test.parquet"]),              patch.object(fp, "lire_parquet_s3", return_value=brut):
            self.assertEqual(fp.charger(self.db, self.now), 0)
            self.assertEqual(fp.charger(self.db, self.now), 0)
            s3.assert_called_once()
        with self.db.connect() as conn:
            valeurs = dict(conn.execute(text("""
                SELECT date, max_moyenne_glissante_8h FROM mesures_journalieres WHERE code_pays='FR'
            """)).all())
            self.assertEqual(len(valeurs), 13)
            self.assertEqual(valeurs["2026-12-12"], 90)
            self.assertEqual(valeurs["2026-12-11"], 42)

    def test_reprise_annee_precedente(self):
        self.now = pd.Timestamp("2027-01-02")
        self.ajouter(pd.date_range("2026-12-11","2026-12-31"))
        with patch.object(fp, "connecter_s3", return_value=(None, "test")),              patch.object(fp, "lister_cles", return_value=["test.parquet"]),              patch.object(fp, "lire_parquet_s3", side_effect=[
                 self.source("2027-01-01","2027-01-02"), self.source("2026-12-10","2026-12-11")]):
            self.assertEqual(fp.charger(self.db, self.now), 0)
        self.assertTrue(fp.jours_manquants(self.db, self.now).empty)

    def test_jour_non_disponible(self):
        self.assertEqual(len(fp.jours_manquants(self.db, self.now)), 13)
        with patch.object(fp, "connecter_s3", return_value=(None, "test")),              patch.object(fp, "lister_cles", return_value=["test.parquet"]),              patch.object(fp, "lire_parquet_s3", return_value=self.source("2026-12-10","2026-12-22 12:00")):
            self.assertEqual(fp.charger(self.db, self.now), 0)
        self.assertEqual(list(fp.jours_manquants(self.db, self.now)), [pd.Timestamp("2026-12-22")])
