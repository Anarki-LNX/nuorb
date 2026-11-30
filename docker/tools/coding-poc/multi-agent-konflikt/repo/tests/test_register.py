from werkzeuge.register import UMRECHNER, umrechnen


def test_meter():
    assert umrechnen("meter_in_fuss", 1) == 3.2808


def test_celsius_eingetragen():
    assert umrechnen("celsius_in_fahrenheit", 100) == 212.0


def test_kilogramm_eingetragen():
    assert umrechnen("kilogramm_in_pfund", 1) == 2.2046


def test_alle_drei():
    assert sorted(UMRECHNER) == ["celsius_in_fahrenheit", "kilogramm_in_pfund", "meter_in_fuss"]
