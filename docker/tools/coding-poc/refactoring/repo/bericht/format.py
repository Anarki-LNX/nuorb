"""Zahlen für Berichte im deutschen Format."""


def euro(wert):
    """1234.5 -> '1.234,50 €'"""
    negativ = wert < 0
    text = f"{abs(wert):,.2f}"
    text = text.replace(",", "X").replace(".", ",").replace("X", ".")
    if negativ:
        text = "-" + text
    return text + " €"


def prozent(wert):
    """0.1234 -> '12,3 %'"""
    zahl = wert * 100
    negativ = zahl < 0
    text = f"{abs(zahl):,.1f}"
    text = text.replace(",", "X").replace(".", ",").replace("X", ".")
    if negativ:
        text = "-" + text
    return text + " %"


def stueck(wert):
    """12500 -> '12.500 Stk.'"""
    negativ = wert < 0
    text = f"{abs(wert):,.0f}"
    text = text.replace(",", "X").replace(".", ",").replace("X", ".")
    if negativ:
        text = "-" + text
    return text + " Stk."
