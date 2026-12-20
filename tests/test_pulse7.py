import logging
from pathlib import Path

import pytest

from deskpilot.adapters.apps import MockProcessLayer
from deskpilot.adapters.base import ToolContext
from deskpilot.adapters.launcher import LaunchArgs, LaunchTools, MockCatalogLayer
from deskpilot.policy import PathPolicy
from deskpilot.policy.launch import CatalogEntry
from deskpilot.settings import Settings

PATH = r"C:\Program Files\Example\example.exe"


def setup(tmp_path: Path, args: str = ""):
    entry = CatalogEntry("Example", PATH, PATH, PATH, args)
    process = MockProcessLayer()
    catalog = MockCatalogLayer([entry])
    settings = Settings(allowed_roots=(tmp_path,))
    context = ToolContext(run_id="run", settings=settings, path_policy=PathPolicy([tmp_path]))
    return LaunchTools(catalog, process), catalog, process, context


def test_reuses_unique_exact_foreground(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    tools, catalog, process, ctx = setup(tmp_path)
    win = process.add_window(PATH)
    process.focus(win)
    process.calls.clear()
    with caplog.at_level(logging.DEBUG):
        result = tools.launch(LaunchArgs(name="Example"), ctx)
    assert result.verified and result.hwnd == win.hwnd and result.window == "existing"
    assert not catalog.started and process.calls.count("windows") == 1
    assert catalog.reads == 1
    assert "catalog refresh" in caplog.text


@pytest.mark.parametrize("case", ["multiple", "different"])
def test_no_reuse_without_unique_exact_foreground(tmp_path: Path, case: str):
    tools, catalog, process, ctx = setup(tmp_path)
    win = process.add_window(
        PATH if case != "different" else r"C:\Program Files\Example\sub\example.exe"
    )
    if case != "background":
        process.focus(win)
    if case == "multiple":
        process.add_window(PATH)
    tools.launch(LaunchArgs(name="Example"), ctx)
    assert len(catalog.started) == 1
    # One initial enumeration and one enumeration per verification poll.
    assert process.calls.count("windows") == process.calls.count("foreground") + (
        0 if case == "background" else 1
    )


def test_reuses_unique_exact_background(tmp_path: Path):
    tools, catalog, process, ctx = setup(tmp_path)
    win = process.add_window(PATH)
    result = tools.launch(LaunchArgs(name="Example"), ctx)
    assert result.verified and result.hwnd == win.hwnd and result.window == "existing"
    assert not catalog.started and process.foreground() == win


def test_packaged_window_is_never_reused(tmp_path: Path):
    from deskpilot.policy.launch import CatalogEntry

    tools, catalog, process, ctx = setup(tmp_path)
    family = "Example.App_8wekyb3d8bbwe"
    catalog.items = [CatalogEntry("Example", family + "!App", family + "!App")]
    win = process.add_window(PATH, package=family)
    process.focus(win)
    process.calls.clear()
    tools.launch(LaunchArgs(name="Example"), ctx)
    assert "launch" in process.calls


def test_executable_with_arguments_is_not_reused(tmp_path: Path):
    from deskpilot.adapters.base import ToolError

    tools, catalog, process, ctx = setup(tmp_path, "--source-shortcut-location=start-menu")
    # Use the policy's supported Chrome shortcut arguments.
    chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    catalog.items = [
        CatalogEntry("Chrome", chrome, chrome, chrome, "--source-shortcut-location=start-menu")
    ]
    win = process.add_window(chrome)
    process.focus(win)
    try:
        tools.launch(LaunchArgs(name="Chrome"), ctx)
    except ToolError as exc:
        pytest.fail(f"Chrome shortcut unexpectedly rejected: {exc}")
    assert not catalog.started
