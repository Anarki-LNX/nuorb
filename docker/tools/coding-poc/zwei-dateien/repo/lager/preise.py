"""Preise mit Mehrwertsteuer."""
from .konstanten import MWST_SATZ


def brutto(netto):
    """Bruttopreis zu einem Nettopreis, auf Cent gerundet."""
    return round(netto * MWST_SATZ, 2)
