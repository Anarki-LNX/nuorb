"""Kleine Statistik-Hilfen für das NuOrb-Coding-Testrepo."""


def mittelwert(werte):
    """Arithmetisches Mittel einer nicht leeren Liste von Zahlen."""
    if not werte:
        raise ValueError("mittelwert() braucht mindestens einen Wert")
    return sum(werte) / len(werte)


def median(werte):
    """Median einer nicht leeren Liste von Zahlen."""
    if not werte:
        raise ValueError("median() braucht mindestens einen Wert")
    sortiert = sorted(werte)
    mitte = len(sortiert) // 2
    if len(sortiert) % 2 == 1:
        return sortiert[mitte]
    return (sortiert[mitte] + sortiert[mitte + 1]) / 2


def spannweite(werte):
    """Abstand zwischen größtem und kleinstem Wert."""
    if not werte:
        raise ValueError("spannweite() braucht mindestens einen Wert")
    return max(werte) - min(werte)
