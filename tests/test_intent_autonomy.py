"""Deterministic intent hints: bilingual units and conservative autonomy.

Standard-library tests; no QGIS, provider, or tool execution.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from QGISIA2.voice_intents import parse_intent


class TestIntentAutonomy(unittest.TestCase):
    def assert_buffer(self, text, distance=None):
        expected = {"action": "buffer", "params": {} if distance is None else {"distance": distance}}
        self.assertEqual(parse_intent(text), expected, text)

    def test_positive_bilingual_buffer(self):
        for text, distance in (
            ("Crée un buffer de 500 m.", 500),
            ("Create a 500 m buffer.", 500),
            ("Crée une zone tampon de 250 mètres.", 250),
            ("Create a 250 meter proximity zone around the layer.", 250),
            ("Buffer 500m", 500),
            ("Peux-tu créer un tampon de 30 m ?", 30),
            ("Can you create a 0.5 km buffer?", 500),
            ("Crée une zone tampon de 1,25 kilomètres.", 1250),
            ("Generate a buffer of 2.5 kilometers.", 2500),
            ("Fais un buffer de 2,5 m", 2.5),
            ("Make a buffer of 0.25 meters", 0.25),
            ("Create a .5 m buffer", 0.5),
            ("Crée un buffer de 0,001 km", 1),
        ):
            with self.subTest(text=text):
                self.assert_buffer(text, distance)

    def test_missing_ambiguous_or_unsupported_distance(self):
        for text in (
            "Crée un buffer",
            "Crée un buffer de 150",
            "Create a buffer of 100 or 200 m",
            "Crée un buffer de 10-20 m",
            "Crée un buffer de 1 500 mètres",
            "Crée un buffer de 1,500 mètres",
            "Crée un buffer de 1.500 mètres",
            "Crée un buffer de -50 m",
            "Crée un buffer de −50 m",
            "Crée un buffer de 0 m",
            "Crée un buffer de 0,0001 m",
            "Create a 1001 km buffer",
            "Crée un buffer de 50 cm",
            "Generate a 30 ft buffer",
            "Create a 2 mm buffer",
            "Create a 100 m² buffer",
            "Create a 100 m2 buffer",
            "Create a 100 square meters buffer",
            "Crée un buffer de 100 mètres carrés",
            "Create a 2 m / s buffer",
            "Create a 10% buffer",
            "Create a 1e3 m buffer",
            "Create a 1/2 m buffer",
            "Create a 1:1000 scale buffer",
            "Crée un buffer d'environ 50 m",
            "Create an around 50 m buffer",
            "Create a buffer of 10 m diameter",
            "Create a 10 m wide buffer",
            "Create a 100 m buffer for layer 2",
            "Create a buffer of at least 100 m",
            "Crée un buffer de moins de 100 m",
            "Create a buffer of >100 m",
            "Create a 100 m one-sided buffer",
            "Create a 100 m buffer inside the polygon",
            "Create a 100 m dissolved buffer",
        ):
            with self.subTest(text=text):
                self.assert_buffer(text)

    def test_negative_informational_and_compound_requests(self):
        for text in (
            "Ne crée pas de buffer de 500 m",
            "N'ajoute pas un buffer de 500 m",
            "Don't create a 500 m buffer",
            "Do not create a 500 m buffer",
            "Without creating a 100 m buffer, show me the layer",
            "Explique la signification du NDVI, sans modifier la carte.",
            "Explain the meaning of NDVI without changing the map.",
            "What is a 100 m buffer?",
            "How can I create a 100 m buffer?",
            "Décris un buffer de 100 m",
            "Compare a 100 m buffer",
            "If possible in theory create a 100 m buffer",
            "Imagine a 100 m buffer",
            "Create a buffer of 100 m and export PDF",
            "Create a buffer of 100 m then delete the source layer",
            "Create a buffer of 100 m; hide roads",
            "Create a buffer of 100 m. Delete roads",
            "Create a buffer of 100 m, delete roads",
            "I created a buffer of 100 m",
            "An example has a buffer of 100 m",
            "Ajoute un fond de carte puis crée une zone tampon de 100 m",
            "Create a buffer of 100 m and roads",
            "A buffer is 100 m",
            "buffer is 100 m",
            "This number denotes a buffer of 100 m and nothing else",
            "This explanation describes a buffer",
            "fond",
            "",
            "x" * 5000,
        ):
            with self.subTest(text=text[:80]):
                self.assertEqual(parse_intent(text), {"action": "unknown", "params": {}})

    def test_other_affirmative_actions_preserved(self):
        samples = {
            "Ajoute un fond de carte.": "add_basemap",
            "Add a basemap.": "add_basemap",
            "Calcule le NDVI.": "compute_ndvi",
            "Calcule un indice de végétation.": "compute_ndvi",
            "Compute NDVI.": "compute_ndvi",
            "Charge une image satellite.": "load_satellite",
            "Load satellite imagery.": "load_satellite",
            "Exporte la mise en page en PDF.": "export_layout",
            "Export the layout as PDF.": "export_layout",
        }
        for text, action in samples.items():
            with self.subTest(text=text):
                self.assertEqual(parse_intent(text), {"action": action, "params": {}})


if __name__ == "__main__":
    unittest.main()
