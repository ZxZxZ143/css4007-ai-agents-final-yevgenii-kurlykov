import pytest

from deskpilot.router import parse_device_level


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("установи громкость на шестьдесят процентов", ("volume", 60)),
        ("поставь яркость на тридцать пять", ("brightness", 35)),
        ("сделай громкость сто", ("volume", 100)),
        ("set volume to 20 percent", ("volume", 20)),
        ("увеличь громкость на тридцать", None),
        ("поставь громкость на двадцать ноль", None),
        ("поставь яркость на ноль", None),
        ("поставь громкость на 30 и яркость на 40", None),
    ],
)
def test_levels(text, expected):
    assert parse_device_level(text) == expected


def test_bounded_digits_and_return_destination():
    assert parse_device_level("установи громкость на " + "9" * 5000) is None
    assert parse_device_level("верни яркость на сто") == ("brightness", 100)
    assert parse_device_level("верни яркость") is None
    assert parse_device_level("верни громкость на сто") is None
