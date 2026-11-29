"""Betragsanzeige nach den Einstellungen in config/anzeige.json."""
import json
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config" / "anzeige.json"


def einstellungen(pfad=CONFIG):
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def betrag(wert, cfg=None):
    """Betrag mit Tausender- und Dezimaltrenner und Währungssymbol aus der Konfiguration."""
    cfg = cfg or einstellungen()
    ganz, _, rest = f"{abs(wert):,.2f}".partition(".")
    ganz = ganz.replace(",", cfg["tausendertrenner"])
    text = ganz + cfg["dezimaltrenner"] + rest
    if wert < 0:
        text = "-" + text
    if cfg.get("symbol_vorne"):
        return cfg["waehrungssymbol"] + " " + text
    return text + " " + cfg["waehrungssymbol"]
