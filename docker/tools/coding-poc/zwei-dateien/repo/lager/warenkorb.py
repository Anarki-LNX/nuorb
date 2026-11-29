"""Warenkorb: Summe mit Mengenrabatt je Position."""
from .konstanten import MENGENRABATT, MENGENRABATT_AB
from .preise import brutto


def positionspreis(netto_stueck, menge):
    """Bruttopreis einer Position. Ab MENGENRABATT_AB Stück gibt es MENGENRABATT Rabatt."""
    summe = brutto(netto_stueck) * menge
    if menge > MENGENRABATT_AB:
        summe = summe * (1 - MENGENRABATT)
    return round(summe, 2)


def summe(positionen):
    """Summe aller Positionen [(netto_stueck, menge), ...]."""
    return round(sum(positionspreis(p, m) for p, m in positionen), 2)
