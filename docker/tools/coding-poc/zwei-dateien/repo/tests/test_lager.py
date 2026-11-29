from lager import brutto, positionspreis, summe


def test_brutto():
    assert brutto(100) == 119.0
    assert brutto(10) == 11.9


def test_position_ohne_rabatt():
    assert positionspreis(10, 9) == 107.1


def test_position_mit_rabatt_genau_ab_grenze():
    # 10 Stück: Rabatt gilt AB 10 Stück
    assert positionspreis(10, 10) == 113.05


def test_position_mit_rabatt():
    assert positionspreis(10, 20) == 226.1


def test_summe():
    assert summe([(10, 9), (10, 10)]) == 220.15
