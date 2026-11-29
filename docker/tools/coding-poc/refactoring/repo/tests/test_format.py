from bericht import euro, prozent, stueck


def test_euro():
    assert euro(1234.5) == "1.234,50 €"
    assert euro(0) == "0,00 €"


def test_prozent():
    assert prozent(0.1234) == "12,3 %"


def test_stueck():
    assert stueck(12500) == "12.500 Stk."
