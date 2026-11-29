from textwerk import woerter_zaehlen


def test_woerter_zaehlen():
    assert woerter_zaehlen("eins zwei  drei") == 3
    assert woerter_zaehlen("") == 0
