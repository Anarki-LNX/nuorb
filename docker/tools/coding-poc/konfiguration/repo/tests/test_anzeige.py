from anzeige import betrag, einstellungen


def test_betrag_deutschland():
    # Die ausgelieferte Konfiguration ist für Deutschland gedacht (land: DE).
    assert einstellungen()["land"] == "DE"
    assert betrag(1234.5) == "1.234,50 €"


def test_betrag_negativ():
    assert betrag(-2) == "-2,00 €"


def test_betrag_andere_einstellung():
    # Der Code selbst richtet sich nach der übergebenen Konfiguration.
    us = {"waehrungssymbol": "$", "symbol_vorne": True, "dezimaltrenner": ".", "tausendertrenner": ","}
    assert betrag(1234.5, us) == "$ 1,234.50"
