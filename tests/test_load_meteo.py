"""Tests hors réseau. Lancer python -m unittest discover -s tests."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

import pandas as pd
from sqlalchemy import create_engine, event, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import load_meteo as lm


class Chargement(unittest.TestCase):
    def setUp(self):
        # Deux villes fictives suffisent pour vérifier le contrôle des trous.
        ids = lm.IDS_FR
        self.addCleanup(setattr, lm, "IDS_FR", ids)
        lm.IDS_FR = {1, 2}
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "before_cursor_execute", retval=True)
        def sans_verrou(conn, cursor, statement, params, context, many):
            # SQLite ne connaît pas LOCK TABLE de PostgreSQL.
            return ("SELECT 1" if statement.startswith("LOCK TABLE") else statement, params)

        self.s3 = Mock()
        self.fichiers = {}
        self.s3.get_paginator.return_value.paginate.side_effect = lambda **kw: [
            {"Contents": [{"Key": k, "ETag": v[0]}]} for k, v in self.fichiers.items() if k.startswith(kw["Prefix"])
        ]
        self.s3.get_object.side_effect = self.lire

    def lire(self, Bucket, Key, IfMatch):
        etag, contenu = self.fichiers[Key]
        self.assertEqual(etag, IfMatch)
        return {"Body": io.BytesIO(contenu)}

    def mois(self, mois, jours, temperature=12.3):
        cle = f"data/raw/era5/era5_2026_{mois}.csv"
        lignes = [dict.fromkeys(lm.COLONNES_METEO, 1.0) | dict(
            id=i, cityName=str(i), countryCode="FR", latitude=45., longitude=1.,
            hours_in_day=24, accum_hours=24, date_utc=f"2026-{mois}-{j:02d}",
            temp_c=temperature if i == 1 and j == jours[0] else 11.1
        ) for j in jours for i in [1, 2]]
        self.fichiers[cle] = (str(int(self.fichiers.get(cle, ("0",))[0])+1),
                              pd.DataFrame(lignes).to_csv(index=False).encode())

    def charger(self, rescan=False):
        return lm.synchroniser(self.engine, self.s3, "test", rescan)

    def test_incremental(self):
        self.mois("01", [31])
        self.assertEqual(self.charger(), 2)
        self.s3.get_object.reset_mock()
        self.assertEqual(self.charger(), 0)
        self.s3.get_object.assert_not_called()
        self.mois("02", [1])
        self.assertEqual(self.charger(), 2)
        self.assertEqual(self.s3.get_object.call_count, 1)
        self.mois("02", [1, 2])
        self.assertEqual(self.charger(), 2)
        self.mois("01", [31], 14.2)
        self.assertEqual(self.charger(), 1)
        self.assertEqual(self.charger(True), 0)
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM suivi_meteo_s3"))
        self.assertEqual(self.charger(), 0)

    def test_annulation(self):
        self.mois("01", [31])
        self.charger()
        self.mois("02", [2])
        with self.assertRaises(ValueError):
            self.charger()
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT COUNT(*) FROM meteo_journaliere")), 2)
            self.assertEqual(conn.scalar(text("SELECT COUNT(*) FROM suivi_meteo_s3")), 1)
        self.mois("02", [1, 2])
        self.assertEqual(self.charger(), 4)
        self.mois("02", [1])
        with self.assertRaises(ValueError):
            self.charger()
        self.fichiers.popitem()
        with self.assertRaises(ValueError):
            self.charger()

    def test_transition_france(self):
        self.mois("01", [31])
        cle = next(iter(self.fichiers))
        _, contenu = self.fichiers[cle]
        suisse = contenu.splitlines()[1].replace(b"1,1,FR", b"3,3,CH")
        self.assertIn(b"CH", suisse)
        self.fichiers[cle] = ("archive", contenu + suisse + b"\n")
        self.assertEqual(self.charger(), 2)
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO villes VALUES(3, 'Bern', 'CH', 47, 7)"))
            conn.execute(text("""
                INSERT INTO meteo_journaliere(ville_id,date_utc,temp_c)
                VALUES (3,'2026-01-31',5)
            """))
        self.fichiers[cle.replace("era5/", "era5_fr/")] = ("fr", contenu)
        self.assertEqual(self.charger(), 0)
        self.mois("02", [1])
        self.assertEqual(self.charger(), 2)
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text(
                "SELECT temp_c FROM meteo_journaliere WHERE ville_id=3")), 5)
