from deskpilot.adapters import launcher
from deskpilot.adapters.apps import Window
from deskpilot.policy.launch import CatalogEntry, Decision


def test_only_signed_narrow_helper_is_eligible(monkeypatch):
    monkeypatch.setattr(launcher, "verify_publisher_signature", lambda _: True)
    entry = CatalogEntry("Steam", "", "", r"C:\\Apps\\Steam\\steam.exe")
    decision = Decision("exe", real=entry.target)
    helper = Window(1, 1, r"C:\\Apps\\Steam\\bin\\steamwebhelper.exe")
    unrelated = Window(2, 2, r"C:\\Apps\\Steam\\other\\steamwebhelper.exe")
    assert launcher._focus_identity(helper, entry, decision)
    assert not launcher._focus_identity(unrelated, entry, decision)
    monkeypatch.setattr(launcher, "verify_publisher_signature", lambda _: False)
    assert not launcher._focus_identity(helper, entry, decision)


def test_discord_helper_requires_exact_version_path(monkeypatch):
    monkeypatch.setattr(launcher, "verify_publisher_signature", lambda _: True)
    entry = CatalogEntry("Discord", "", "", r"C:\\Apps\\Discord\\Discord.exe")
    decision = Decision("exe", real=entry.target)
    assert launcher._focus_identity(
        Window(1, 1, r"C:\\Apps\\Discord\\app-1.2.3\\Discord.exe"), entry, decision
    )
    assert not launcher._focus_identity(
        Window(1, 1, r"C:\\Apps\\Discord\\app-fake\\Discord.exe"), entry, decision
    )


def test_other_drive_is_not_helper():
    entry = CatalogEntry("Steam", "", "", r"C:\Apps\Steam\steam.exe")
    decision = Decision("exe", real=entry.target)
    assert not launcher._focus_identity(Window(1, 1, r"D:\steamwebhelper.exe"), entry, decision)


def test_signed_steam_cef_helper(monkeypatch):
    monkeypatch.setattr(launcher, "verify_publisher_signature", lambda _: True)
    entry = CatalogEntry("Steam", "", "", r"C:\Apps\Steam\steam.exe")
    decision = Decision("exe", real=entry.target)
    assert launcher._focus_identity(
        Window(1, 1, r"C:\Apps\Steam\bin\cef\cef.win64\steamwebhelper.exe"),
        entry,
        decision,
    )
