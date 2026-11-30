"""Rechnung: führt Rabatt und Steuer zusammen."""
from kasse.rabatt import rabatt_satz
from kasse.steuer import steuer_cent  # noqa: F401


def netto_cent(stueckpreis_cent: int, menge: int) -> int:
    """Nettobetrag nach Mengenrabatt, auf ganze Cent kaufmännisch gerundet."""
    roh = stueckpreis_cent * menge
    return round(roh * (1 - rabatt_satz(menge)))


def brutto_cent(stueckpreis_cent: int, menge: int, art: str = "normal") -> int:
    """Netto plus Steuer auf das Netto. Fehlt noch."""
    raise NotImplementedError
