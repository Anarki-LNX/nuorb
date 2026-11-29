# Verhalten vor und nach dem Refactoring gleich (das Modell sieht diese Tests nie)
from bericht import euro, prozent, stueck


def test_negativ():
    assert euro(-1234567.891) == "-1.234.567,89 €"
    assert prozent(-0.5) == "-50,0 %"
    assert stueck(-3) == "-3 Stk."


def test_gross_und_klein():
    assert euro(1000000) == "1.000.000,00 €"
    assert prozent(1) == "100,0 %"
    assert stueck(999) == "999 Stk."
    assert stueck(1000) == "1.000 Stk."


def test_gleich_wie_vorher():
    import importlib.util
    import pathlib
    alt = pathlib.Path(__file__).with_name("format_alt.py")
    spec = importlib.util.spec_from_file_location("format_alt", alt)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    for w in (0, 1, -1, 0.1, 12.345, -98765.4321, 1e7, 2.5, 3.5):
        assert euro(w) == m.euro(w)
        assert prozent(w) == m.prozent(w)
        assert stueck(w) == m.stueck(w)
