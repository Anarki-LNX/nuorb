"""Rabatte. Staffel: ab 10 Stück 5 %, ab 50 Stück 10 % (jeweils einschließlich)."""


def rabatt_satz(menge: int) -> float:
    if menge > 50:
        return 0.10
    if menge > 10:
        return 0.05
    return 0.0
