"""Register aller Umrechner: Name -> Funktion. Jeder neue Umrechner wird hier eingetragen."""
from werkzeuge.laenge import meter_in_fuss

UMRECHNER = {
    "meter_in_fuss": meter_in_fuss,
}


def umrechnen(name: str, wert: float) -> float:
    return UMRECHNER[name](wert)
