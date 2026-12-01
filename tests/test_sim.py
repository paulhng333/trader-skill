import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sim  # noqa: E402

T0 = 1_800_000_000


class FakeMarkt:
    def __init__(self, preise, kerzen=None):
        self.preise = preise  # coin -> (bid, ask)
        self.kerzen_daten = kerzen or {}

    def ticker(self, coins):
        return {
            c: {"bid": self.preise[c][0], "ask": self.preise[c][1],
                "last": (self.preise[c][0] + self.preise[c][1]) / 2}
            for c in coins
        }

    def kerzen(self, coin, intervall_min):
        return self.kerzen_daten.get(coin, [])


class FakeMelder:
    def __init__(self):
        self.gesendet = []

    def senden(self, titel, text, knoepfe=False):
        self.gesendet.append((titel, text, knoepfe))


def kerze(t, o, h, l, c, vol=1.0):
    return [t, str(o), str(h), str(l), str(c), str(c), str(vol), 10]


def konto(kapital=100, einsatz=2, gp=0.5, gf=0.0):
    z = sim.neues_konto(kapital=kapital, einsatz=einsatz, coins=["BTC", "ETH"],
                        gebuehr_prozent=gp, gebuehr_fix=gf, jetzt=T0,
                        rng=random.Random(1))
    z["agenten"][0]["coin"] = "BTC"
    z["agenten"][0]["stil"] = "trendfolger"
    return z


def bereit(z, coin="BTC", t=T0):
    sim.analyse_vermerken(z, coin, "chart", t)
    sim.analyse_vermerken(z, coin, "news", t)


def gekauft(z, stop=95, ziel=110, markt=None):
    bereit(z)
    m = markt or FakeMarkt({"BTC": (99.0, 100.0)})
    return sim.kaufen(z, "A1", stop=stop, ziel=ziel, begruendung="Trend intakt",
                      news="neutral", markt=m, jetzt=T0 + 60)


class KaufTest(unittest.TestCase):
    def test_kauf_zieht_einsatz_ab_und_rechnet_gebuehr(self):
        z = konto()
        p = gekauft(z)
        self.assertAlmostEqual(z["kapital_frei"], 98.0)
        self.assertAlmostEqual(p["menge"], 1.99 / 100.0)
        self.assertAlmostEqual(p["einstieg"], 100.0)
        self.assertEqual(len(z["positionen"]), 1)

    def test_kauf_ohne_news_und_chart_wird_abgelehnt(self):
        z = konto()
        m = FakeMarkt({"BTC": (99.0, 100.0)})
        with self.assertRaises(sim.Fehler):
            sim.kaufen(z, "A1", 95, 110, "x", "y", m, T0)
        sim.analyse_vermerken(z, "BTC", "chart", T0)
        with self.assertRaises(sim.Fehler):  # news fehlen noch
            sim.kaufen(z, "A1", 95, 110, "x", "y", m, T0)

    def test_veraltete_analyse_wird_abgelehnt(self):
        z = konto()
        bereit(z, t=T0)
        m = FakeMarkt({"BTC": (99.0, 100.0)})
        with self.assertRaises(sim.Fehler):
            sim.kaufen(z, "A1", 95, 110, "x", "y", m, T0 + 3601)

    def test_chance_risiko_unter_1_5_wird_abgelehnt(self):
        z = konto()
        with self.assertRaises(sim.Fehler):
            gekauft(z, stop=95, ziel=107)

    def test_stop_ueber_kurs_wird_abgelehnt(self):
        z = konto()
        with self.assertRaises(sim.Fehler):
            gekauft(z, stop=101, ziel=120)

    def test_feste_gebuehr_ab_einsatz_wird_abgelehnt(self):
        with self.assertRaises(sim.Fehler):
            konto(gf=2.0)

    def test_kauf_waehrend_pause_wird_abgelehnt(self):
        z = konto()
        z["status"] = "wartet"
        with self.assertRaises(sim.Fehler):
            gekauft(z)

    def test_zweiter_kauf_desselben_agenten_wird_abgelehnt(self):
        z = konto()
        gekauft(z)
        with self.assertRaises(sim.Fehler):
            gekauft(z)


class PruefenTest(unittest.TestCase):
    def test_ziel_erreicht_gibt_gewinn_pause_klon_und_push(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (109.0, 110.0)}, {"BTC": [
            kerze(T0 + 300, 100, 105, 99, 104),
            kerze(T0 + 600, 104, 111, 103, 110),
        ]})
        melder = FakeMelder()
        sim.pruefen(z, m, melder, T0 + 900, random.Random(2))
        self.assertEqual(z["positionen"], [])
        ab = z["abgeschlossen"][0]
        self.assertEqual(ab["grund"], "ziel")
        self.assertAlmostEqual(ab["ausstieg"], 110.0)
        erwartet = 0.0199 * 110 * (1 - 0.005)
        self.assertAlmostEqual(z["kapital_frei"], 98 + erwartet)
        self.assertGreater(ab["ergebnis"], 0)
        self.assertEqual(z["status"], "wartet")
        self.assertEqual(z["ausstehende_klone"], ["A1"])
        self.assertEqual(len(melder.gesendet), 1)
        self.assertTrue(melder.gesendet[0][2])
        self.assertEqual(sim.agent(z, "A1")["status"], "aktiv")

    def test_stop_und_ziel_in_gleicher_kerze_zaehlt_stop(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (100.0, 101.0)}, {"BTC": [kerze(T0 + 300, 100, 111, 94, 100)]})
        sim.pruefen(z, m, FakeMelder(), T0 + 900, random.Random(2))
        self.assertEqual(z["abgeschlossen"][0]["grund"], "stop")
        self.assertAlmostEqual(z["abgeschlossen"][0]["ausstieg"], 95.0)

    def test_kurslucke_unter_stop_wird_zum_eroeffnungskurs_verkauft(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (90.0, 91.0)}, {"BTC": [kerze(T0 + 300, 90, 92, 89, 91)]})
        sim.pruefen(z, m, FakeMelder(), T0 + 900, random.Random(2))
        self.assertAlmostEqual(z["abgeschlossen"][0]["ausstieg"], 90.0)

    def test_kerzen_vor_dem_kauf_werden_ignoriert(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (100.0, 101.0)}, {"BTC": [
            kerze(T0, 100, 100, 80, 100),          # vor dem Kauf (T0+60)
            kerze(T0 + 300, 100, 102, 99, 101),
        ]})
        sim.pruefen(z, m, FakeMelder(), T0 + 900, random.Random(2))
        self.assertEqual(len(z["positionen"]), 1)

    def test_verlust_feuert_und_stellt_neuen_mit_anderem_stil_ein(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (94.0, 95.0)}, {"BTC": [kerze(T0 + 300, 100, 100, 94, 95)]})
        melder = FakeMelder()
        sim.pruefen(z, m, melder, T0 + 900, random.Random(2))
        self.assertEqual(sim.agent(z, "A1")["status"], "gefeuert")
        neu = sim.agent(z, "A2")
        self.assertEqual(neu["status"], "aktiv")
        self.assertNotEqual(neu["stil"], "trendfolger")
        self.assertIsNone(neu["eltern"])
        self.assertEqual(z["status"], "laeuft")
        self.assertEqual(melder.gesendet, [])

    def test_nach_48h_wird_verkauft_und_mini_gewinn_unter_gebuehren_scheitert(self):
        z = konto()
        gekauft(z)
        m = FakeMarkt({"BTC": (100.5, 101.0)}, {"BTC": []})
        sim.pruefen(z, m, FakeMelder(), T0 + 60 + 48 * 3600, random.Random(2))
        ab = z["abgeschlossen"][0]
        self.assertEqual(ab["grund"], "zeit")
        self.assertAlmostEqual(ab["ausstieg"], 100.5)
        self.assertLess(ab["ergebnis"], 0)
        self.assertEqual(sim.agent(z, "A1")["status"], "gefeuert")

    def test_pruefen_traegt_kapitalverlauf_ein(self):
        z = konto()
        vorher = len(z["verlauf"])
        sim.pruefen(z, FakeMarkt({}), FakeMelder(), T0 + 900, random.Random(2))
        self.assertEqual(len(z["verlauf"]), vorher + 1)
        self.assertEqual(z["runde"], 1)


def gewonnen(kapital=100):
    z = konto(kapital=kapital)
    gekauft(z)
    m = FakeMarkt({"BTC": (109.0, 110.0)}, {"BTC": [kerze(T0 + 300, 104, 111, 103, 110)]})
    sim.pruefen(z, m, FakeMelder(), T0 + 900, random.Random(2))
    return z, m


class AntwortTest(unittest.TestCase):
    def test_weiter_stellt_klon_mit_gleichem_stil_ein(self):
        z, m = gewonnen()
        sim.antwort_anwenden(z, "weiter", m, FakeMelder(), T0 + 1000, random.Random(3))
        klon = sim.agent(z, "A2")
        self.assertEqual(klon["eltern"], "A1")
        self.assertEqual(klon["stil"], "trendfolger")
        self.assertEqual(klon["coin"], "BTC")
        self.assertEqual(klon["generation"], 2)
        self.assertEqual(klon["status"], "aktiv")
        self.assertEqual(z["status"], "laeuft")
        self.assertEqual(z["ausstehende_klone"], [])

    def test_weiter_ohne_wartenden_gewinn_ist_fehler(self):
        z = konto()
        with self.assertRaises(sim.Fehler):
            sim.antwort_anwenden(z, "weiter", FakeMarkt({}), FakeMelder(), T0, random.Random(3))

    def test_stopp_schliesst_alle_positionen(self):
        z = konto()
        gekauft(z)
        melder = FakeMelder()
        m = FakeMarkt({"BTC": (102.0, 103.0)})
        sim.antwort_anwenden(z, "stopp", m, melder, T0 + 1000, random.Random(3))
        self.assertEqual(z["positionen"], [])
        self.assertEqual(z["abgeschlossen"][0]["grund"], "stopp")
        self.assertAlmostEqual(z["abgeschlossen"][0]["ausstieg"], 102.0)
        self.assertEqual(z["status"], "gestoppt")
        self.assertEqual(len(melder.gesendet), 1)
        self.assertFalse(melder.gesendet[0][2])

    def test_klon_wartet_wenn_kapital_fehlt(self):
        z, m = gewonnen(kapital=3)
        sim.antwort_anwenden(z, "weiter", m, FakeMelder(), T0 + 1000, random.Random(3))
        self.assertEqual(sim.agent(z, "A2")["status"], "wartet_auf_kapital")

    def test_spielende_wenn_kapital_unter_einsatz(self):
        z = konto(kapital=2)
        gekauft(z)
        m = FakeMarkt({"BTC": (94.0, 95.0)}, {"BTC": [kerze(T0 + 300, 100, 100, 94, 95)]})
        melder = FakeMelder()
        sim.pruefen(z, m, melder, T0 + 900, random.Random(2))
        self.assertEqual(z["status"], "spielende")
        self.assertEqual(len(melder.gesendet), 1)
        with self.assertRaises(sim.Fehler):
            gekauft(z)


class KennzahlenTest(unittest.TestCase):
    def reihe(self, closes):
        return [kerze(T0 + i * 3600, c, c + 1, c - 1, c, vol=10) for i, c in enumerate(closes)]

    def test_steigende_reihe(self):
        k = sim.kennzahlen(self.reihe([100 + i for i in range(200)]))
        self.assertAlmostEqual(k["rsi"], 100.0)
        self.assertEqual(k["trend"], "aufwärts")
        self.assertAlmostEqual(k["sma20"], sum(range(280, 300)) / 20)
        self.assertAlmostEqual(k["kurs"], 299)

    def test_flache_reihe(self):
        k = sim.kennzahlen(self.reihe([100] * 200))
        self.assertAlmostEqual(k["rsi"], 50.0)
        self.assertEqual(k["trend"], "seitwärts")
        self.assertAlmostEqual(k["atr"], 2.0)
        self.assertAlmostEqual(k["volumen_faktor"], 1.0)

    def test_zu_wenige_kerzen(self):
        k = sim.kennzahlen(self.reihe([100, 101, 102]))
        self.assertIsNone(k["sma50"])
        self.assertIsNone(k["rsi"])


class NewsTest(unittest.TestCase):
    def test_filter_nach_coin_und_zeit(self):
        items = [
            {"titel": "Bitcoin hits record", "zeit": T0 - 3600, "link": "a", "quelle": "x"},
            {"titel": "Ethereum upgrade ships", "zeit": T0 - 7200, "link": "b", "quelle": "x"},
            {"titel": "Fed holds rates", "zeit": T0 - 600, "link": "c", "quelle": "x"},
            {"titel": "Bitcoin old news", "zeit": T0 - 30 * 3600, "link": "d", "quelle": "x"},
        ]
        coin, markt = sim.news_filtern(items, "BTC", T0, 24)
        self.assertEqual([i["titel"] for i in coin], ["Bitcoin hits record"])
        titel = [i["titel"] for i in markt]
        self.assertIn("Fed holds rates", titel)
        self.assertNotIn("Bitcoin old news", titel)
        self.assertNotIn("Bitcoin hits record", titel)


class SpeichernTest(unittest.TestCase):
    def test_atomar_speichern_und_laden(self):
        z = konto()
        with tempfile.TemporaryDirectory() as d:
            pfad = Path(d) / "zustand.json"
            sim.speichern(z, pfad)
            self.assertEqual(sim.laden(pfad), z)
            self.assertEqual(os.listdir(d), ["zustand.json"])


class KommandozeileTest(unittest.TestCase):
    def test_befehl_ohne_spiel_sagt_erst_start(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            alt = os.environ.get("TRADER_SKILL_HOME")
            os.environ["TRADER_SKILL_HOME"] = d
            try:
                aus = io.StringIO()
                with contextlib.redirect_stdout(aus):
                    code = sim.main(["status"])
            finally:
                if alt is None:
                    del os.environ["TRADER_SKILL_HOME"]
                else:
                    os.environ["TRADER_SKILL_HOME"] = alt
        self.assertEqual(code, 1)
        self.assertIn("start", aus.getvalue())

    def test_status_bildschirm_zeigt_kapital_und_agenten(self):
        z = konto()
        text = sim.bildschirm_status(z)
        self.assertIn("100,00 €", text)
        self.assertIn("Trendfolger", text)


class CockpitTest(unittest.TestCase):
    def test_daten_sind_eingesetzt_und_html_ist_entschaerft(self):
        z = konto()
        bereit(z)
        sim.kaufen(z, "A1", 95, 110, "</script><img src=x onerror=alert(1)>", "News & mehr",
                   FakeMarkt({"BTC": (99.0, 100.0)}), T0 + 60)
        html = sim.cockpit_html(z)
        self.assertNotIn("/*__DATEN__*/", html)
        self.assertNotIn("</script><img", html)
        self.assertIn("\\u003c/script\\u003e", html)


if __name__ == "__main__":
    unittest.main()
