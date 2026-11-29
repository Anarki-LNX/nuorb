import pytest

from rechner import median, mittelwert, spannweite


def test_mittelwert():
    assert mittelwert([1, 2, 3, 4]) == 2.5


def test_median_ungerade():
    assert median([5, 1, 3]) == 3


def test_median_gerade():
    assert median([4, 1, 3, 2]) == 2.5


def test_median_gerade_zwei():
    assert median([10, 20]) == 15


def test_spannweite():
    assert spannweite([3, 9, -2]) == 11


def test_leer():
    with pytest.raises(ValueError):
        median([])
