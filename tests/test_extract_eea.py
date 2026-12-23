"""Simulations HTTP et S3 sans réseau ni identifiants."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import extract_eea as eea


class Transferts(unittest.TestCase):
    def setUp(self):
        self.url = "https://exemple.fr/FR/SPO-FR01016_8.parquet"
        self.jeu = eea.JEUX_DE_DONNEES[1]
        self.cle = eea.cle_s3_depuis_url(self.url, self.jeu["prefixe"])
        self.s3 = Mock()
        self.s3.put_object.return_value = {"ETag": '"s3-v1"'}
        self.session = Mock()
        self.objets = {}

    def lancer(self, *reponses):
        self.session.get.side_effect = reponses
        with patch.object(eea, "demander_urls", return_value=[self.url]),              patch.object(eea, "lister_objets", return_value=self.objets),              patch.object(eea.requests, "Session") as session, patch.object(eea.time, "sleep"):
            session.return_value.__enter__.return_value = self.session
            return eea.extraire_jeu(self.s3, "test", self.jeu)

    def initialiser(self, entetes=None):
        self.objets[self.cle] = '"version-avant-initialisation"'
        self.assertEqual(self.lancer(Mock(status_code=200, headers=entetes or {},
                                          content=b"PAR1premierPAR1")), [])
        self.assertEqual(self.s3.put_object.call_count, 2)
        cache = self.s3.put_object.call_args.kwargs
        self.objets[cache["Key"]] = '"json"'
        self.objets[self.cle] = '"s3-v1"'
        self.s3.get_object.return_value = {"Body": io.BytesIO(cache["Body"])}
        self.s3.put_object.reset_mock()

    def test_304(self):
        self.initialiser({"ETag": '"eea-1"'})
        self.assertEqual(self.lancer(Mock(status_code=304)), [])
        self.assertEqual(self.session.get.call_args.kwargs["headers"], {"If-None-Match": '"eea-1"'})
        self.s3.put_object.assert_not_called()

    def test_sans_etag(self):
        self.initialiser()
        self.assertEqual(self.lancer(Mock(status_code=200, headers={}, content=b"PAR1premierPAR1")), [])
        self.s3.put_object.assert_not_called()

    def test_modification_meme_taille(self):
        self.initialiser({"ETag": '"eea-1"'})
        self.assertEqual(self.lancer(Mock(status_code=200, headers={"ETag": '"eea-2"'},
                                          content=b"PAR1deuxiemPAR1")), [])
        self.assertEqual(self.s3.put_object.call_count, 2)

    def test_s3_supprime(self):
        self.initialiser({"ETag": '"eea-1"'})
        del self.objets[self.cle]
        self.lancer(Mock(status_code=200, headers={}, content=b"PAR1premierPAR1"))
        self.assertEqual(self.session.get.call_args.kwargs["headers"], {})
        self.assertEqual(self.s3.put_object.call_args_list[0].kwargs["Key"], self.cle)

    def test_refus_condition(self):
        self.initialiser({"ETag": '"eea-1"'})
        self.assertEqual(self.lancer(Mock(status_code=412), Mock(status_code=200,
                         headers={"ETag": '"eea-1"'}, content=b"PAR1premierPAR1")), [])
        self.s3.put_object.assert_not_called()

    def test_erreur(self):
        self.initialiser()
        self.assertEqual(self.lancer(*[Mock(status_code=200, content=b"<html>")] * 3), [self.cle])
        self.s3.put_object.assert_not_called()

    def test_archive(self):
        self.jeu = eea.JEUX_DE_DONNEES[0]
        self.objets[eea.cle_s3_depuis_url(self.url, self.jeu["prefixe"])] = '"archive"'
        self.assertEqual(self.lancer(), [])
        self.session.get.assert_not_called()
        self.s3.put_object.assert_not_called()
