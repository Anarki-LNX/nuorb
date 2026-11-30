from kasse.rabatt import rabatt_satz
from kasse.rechnung import brutto_cent, netto_cent
from kasse.steuer import steuer_cent


def test_rabatt_grenzen():
    assert rabatt_satz(9) == 0.0
    assert rabatt_satz(10) == 0.05
    assert rabatt_satz(49) == 0.05
    assert rabatt_satz(50) == 0.10


def test_steuer_rundet_kaufmaennisch():
    assert steuer_cent(1000) == 190
    assert steuer_cent(250, "ermaessigt") == 18      # 17,5 -> 18
    assert steuer_cent(1050) == 200                  # 199,5 -> 200


def test_netto():
    assert netto_cent(100, 10) == 950


def test_brutto():
    assert brutto_cent(100, 1) == 119
    assert brutto_cent(100, 10) == 950 + 181         # 180,5 -> 181
