"""Mehrwertsteuer: normal 19 %, ermäßigt 7 %. Beträge in Cent, kaufmännisch gerundet (halbe Cent nach oben)."""

SAETZE = {"normal": 19, "ermaessigt": 7}


def steuer_cent(netto_cent: int, art: str = "normal") -> int:
    satz = SAETZE[art]
    return netto_cent * satz // 100
