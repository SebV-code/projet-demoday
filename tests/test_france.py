"""Contrôles locaux de la chaîne française, sans compte AWS, Google ou Neon."""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch, Mock

import pandas as pd
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import extract_eea as eea
import extract_meteo as meteo
import filtre_pollution as pollution
import maj_stations as stations


class France(unittest.TestCase):
    def test_villes(self):
        self.assertEqual(len(meteo.IDS), 66)
        self.assertEqual(next(v["id"] for v in meteo.VILLES if v["city"] == "Pau"), 59)
        self.assertTrue(all(v["country"] == "FR" for v in meteo.VILLES))

    def test_mois(self):
        mois = meteo.liste_des_mois(2024, date(2025, 1, 3))
        self.assertEqual(len(mois), 13)
        self.assertEqual((mois[1][1] - mois[1][0]).days, 29)
        self.assertFalse(mois[-1][2])

    def test_doublon(self):
        df = pd.DataFrame(dict(id=list(meteo.IDS), date_utc="2026-01-01",
                               hours_in_day=24, accum_hours=24))
        dates = date(2026, 1, 1), date(2026, 1, 2)
        self.assertTrue(meteo.periode_complete(df, *dates))
        df.loc[1, "id"] = df.loc[0, "id"]
        self.assertFalse(meteo.periode_complete(df, *dates))

    def test_cache(self):
        cle = "data/raw/era5/era5_2013_01.csv"
        s3 = Mock()
        s3.get_object.return_value = {"Body": Mock(read=lambda: ('{"'+cle+'":"ok"}').encode())}
        with patch.object(sys, "argv", ["extract_meteo.py"]), patch.multiple(
                meteo, connecter_s3=lambda: (s3, "test"), connecter_earth_engine=Mock(),
                collection_villes=Mock(), ee=Mock(), existe_dans_s3=Mock(return_value=True),
                dernier_jour_complet=Mock(return_value=date(2013, 2, 1)),
                inventaire_meteo=Mock(return_value={"era5_2013_01.csv": (cle, "ok")})):
            meteo.main()
        s3.get_object.assert_called_once_with(Bucket="test", Key=meteo.CACHE_METEO)
        s3.put_object.assert_not_called()

    def test_requete_eea(self):
        with patch.object(eea.requests, "post") as post:
            post.return_value.text = "https://exemple.fr/FR/SPO-FR01016_8.parquet?x=1"
            urls = eea.demander_urls(eea.PAYS, 1)
            self.assertEqual(post.call_args.kwargs["json"]["countries"], ["FR"])
            self.assertEqual(eea.cle_s3_depuis_url(urls[0], ""), "FR/SPO-FR01016_8.parquet")
            with self.assertRaises(ValueError):
                eea.cle_s3_depuis_url("https://x/CH/SPO-CH1.parquet", "")

    def test_station_frontaliere(self):
        moteur = create_engine("sqlite://")
        self.addCleanup(moteur.dispose)
        df = pd.DataFrame([[1, "Genève", "CH", 46., 6.], [62, "Annemasse", "FR", 46., 6.2]],
                          columns=["ville_id","nom_ville","code_pays","latitude","longitude"])
        df.to_sql("villes", moteur, index=False)
        villes = stations.lire_villes(moteur)
        station = pd.DataFrame([dict(station_code="FR1", code_pays="FR", latitude=46., longitude=6.)])
        resultat = stations.rattacher(station, villes)
        stations.controler(resultat, villes)
        self.assertEqual(resultat.iloc[0].ville_id, 62)

    def test_ozone_et_utc(self):
        debut = pd.date_range("2026-01-01 18:00", periods=31, freq="h")
        brut = pd.DataFrame(dict(Start=debut, End=debut + pd.Timedelta(hours=1),
                                 Samplingpoint="FR/SPO-FR01016_7", Pollutant=7,
                                 Value=20., Validity=4, AggType="hour", Unit="ug.m-3"))
        maintenant = pd.Timestamp("2026-01-03")
        pollution.controler_fichier(brut)
        propre, _ = pollution.nettoyer_heures(pollution.heures_utiles(brut, maintenant), maintenant)
        jour = pollution.agreger_date(propre).iloc[0]
        self.assertEqual(jour.station_code, "FR01016")
        self.assertEqual(jour.nb_heures, 24)
        self.assertEqual(jour.max_moyenne_glissante_8h, 20)
        brut["Samplingpoint"] = "CH/SPO-CH1_7"
        with self.assertRaises(ValueError):
            pollution.controler_fichier(brut)

    def test_pollution_sans_suppression(self):
        moteur = create_engine("sqlite://")
        self.addCleanup(moteur.dispose)
        df = pd.DataFrame(dict(station_code=["FR1", "FR2"], code_pays="FR", polluant="NO2",
                               date=pd.Timestamp("2026-01-01"), moyenne=10.,
                               max_moyenne_glissante_8h=float("nan")))
        pollution.envoyer_vers_neon(moteur, df)
        with moteur.begin() as conn:
            conn.execute(text("INSERT INTO mesures_journalieres VALUES ('CH1','CH','NO2','2026-01-01',5,NULL)"))
        with patch.object(pollution, "MODE", "complet"):
            pollution.envoyer_vers_neon(moteur, df.iloc[:1].assign(moyenne=15.))
        with moteur.connect() as conn:
            valeurs = dict(conn.execute(text("SELECT station_code, moyenne FROM mesures_journalieres")).all())
            self.assertEqual(valeurs, {"FR1": 15., "FR2": 10., "CH1": 5.})

    def test_alerte_avant_ecriture(self):
        jour = pd.DataFrame({"date": [pd.Timestamp.now().normalize() - pd.Timedelta(days=2)]})
        with patch.multiple(pollution, connecter_s3=lambda: (None, "test"),
                            lister_fichiers=Mock(return_value=[("E2a", "FR")]),
                            traiter_fichiers=Mock(return_value=(jour, {}, [("x", None)] * 101)),
                            jours_manquants=Mock(return_value=pd.DatetimeIndex(jour["date"])),
                            connecter_db=Mock(), ecrire_bilan=Mock()), patch.object(
                                pollution, "envoyer_vers_neon") as db:
            self.assertEqual(pollution.main(), 1)
            db.assert_not_called()


class LivraisonERA5(unittest.TestCase):
    def setUp(self):
        self.debut = date(2026, 12, 1)
        self.fin = date(2026, 12, 4)
        self.df = pd.DataFrame([
            dict(dict.fromkeys(meteo.COLONNES, 1), id=str(ville), date_utc=jour,
                 hours_in_day="24", accum_hours=24)
            for jour in pd.date_range(self.debut, periods=3) for ville in meteo.IDS
        ])

    def test_derniere_heure_absente(self):
        self.df.loc[197, "accum_hours"] = 23
        resultat = meteo.jours_publiables(self.df, self.debut, self.fin, False)
        self.assertEqual(len(resultat), 132)
        self.assertEqual(resultat.date_utc.max(), "2026-12-02")

    def test_trou_interieur(self):
        with self.assertRaisesRegex(ValueError, "2026-12-02"):
            meteo.jours_publiables(self.df.drop(70), self.debut, self.fin, False)

    def test_mois_clos(self):
        with self.assertRaisesRegex(ValueError, "2026-12-03"):
            meteo.jours_publiables(self.df.drop(197), self.debut, self.fin, True)

    def test_s3_preserve(self):
        with patch.object(meteo, "extraire_mois", return_value=self.df.drop(197)),              patch.object(meteo, "lire_csv_fr", return_value=self.df),              patch.object(meteo, "envoyer_dataframe_csv") as envoi:
            meteo.publier_mois(None, "test", None, None, self.debut, self.fin,
                               "decembre.csv", False, ("ancien", "etag"))
            envoi.assert_not_called()
