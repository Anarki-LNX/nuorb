# Prüfung des Harness (wird erst nach dem Lauf neben das Repo gelegt, das Modell sieht sie nie)
from textwerk import slug


def test_einfach():
    assert slug("Hallo Welt") == "hallo-welt"


def test_umlaute():
    assert slug("Grüße aus Köln") == "gruesse-aus-koeln"
    assert slug("ÄÖÜ äöü ß") == "aeoeue-aeoeue-ss"


def test_sonderzeichen_und_mehrfach():
    assert slug("  NuOrb: v0.7.8 -- neu!  ") == "nuorb-v0-7-8-neu"


def test_nur_sonderzeichen():
    assert slug("!!!") == ""


def test_ziffern_bleiben():
    assert slug("Raum 101") == "raum-101"
