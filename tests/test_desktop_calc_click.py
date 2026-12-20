from dataclasses import replace

import pytest

from deskpilot.desktop.policy import is_calculator_clear_click
from deskpilot.desktop.types import AppWindow, Rect, UiElement

R = Rect(0, 0, 10, 10)
WIN = AppWindow(
    1,
    2,
    "calculatorapp.exe",
    r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator_11.2.3.4_x64__8wekyb3d8bbwe"
    r"\CalculatorApp.exe",
    "CalcFrame",
    "Calculator",
    R,
)
EL = UiElement(
    "1", "button", "Clear entry", R, automation_id="clearEntryButton", actions=frozenset({"invoke"})
)


@pytest.mark.parametrize(
    ("ident", "name"),
    [
        ("clearEntryButton", "Clear entry"),
        ("clearEntryButton", "Очистить запись"),
        ("clearButton", "Clear"),
        ("clearButton", "Очистить"),
    ],
)
def test_known_buttons(ident, name):
    assert is_calculator_clear_click(replace(EL, automation_id=ident, name=name), "invoke", WIN)


@pytest.mark.parametrize(
    "element",
    [
        replace(EL, name="Delete"),
        replace(EL, automation_id="clearButton"),
        replace(EL, role="edit"),
        replace(EL, password=True),
        replace(EL, parent_name="Delete files"),
        replace(EL, value="Delete files"),
        replace(EL, actions=frozenset()),
    ],
)
def test_untrusted_elements(element):
    assert not is_calculator_clear_click(element, "invoke", WIN)


@pytest.mark.parametrize(
    "window",
    [
        replace(WIN, image=WIN.image.replace("8wekyb3d8bbwe", "attacker")),
        replace(WIN, image=WIN.image.replace("Program Files", "Users")),
        replace(WIN, elevated=True),
        replace(WIN, title="Security settings"),
        replace(WIN, exe="other.exe"),
    ],
)
def test_untrusted_windows(window):
    assert not is_calculator_clear_click(EL, "invoke", window)


def test_wrong_action():
    assert not is_calculator_clear_click(EL, "toggle", WIN)
