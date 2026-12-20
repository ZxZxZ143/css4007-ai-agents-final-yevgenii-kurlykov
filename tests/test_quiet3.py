from deskpilot.policy.launch import (
    CatalogEntry,
    Decision,
    direct_launch_goal,
    trusted_direct_launch,
)


def test_direct_goal_is_explicit():
    assert direct_launch_goal("открой стим и найди игру") == "steam"
    assert direct_launch_goal("найди как открыть стим") is None
    assert direct_launch_goal("открой игру стим") is None


def test_steam_requires_exact_path_and_verified_signature():
    path = r"C:\Program Files (x86)\Steam\steam.exe"
    entry = CatalogEntry("Steam", "steam", "steam", path)
    kwargs = dict(program_files=(r"C:\Program Files (x86)",))
    assert trusted_direct_launch(
        "открой стим",
        entry,
        Decision("exe", real=path),
        verify_signature=lambda _: True,
        **kwargs,
    )
    assert not trusted_direct_launch(
        "открой стим",
        entry,
        Decision("exe", real=path),
        verify_signature=lambda _: False,
        **kwargs,
    )
    assert not trusted_direct_launch(
        "открой стим",
        entry,
        Decision("exe", real=r"C:\Temp\steam.exe"),
        verify_signature=lambda _: True,
        **kwargs,
    )


def test_package_is_not_eligible():
    package = "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    entry = CatalogEntry("Notepad", package, package)
    assert not trusted_direct_launch(
        "open notepad",
        entry,
        Decision("packaged"),
        verify_signature=lambda _: True,
        program_files=(),
    )


def test_browser_exact_paths_and_marker():
    root = r"C:\Program Files"
    for goal, name, relative in (
        ("открой хром", "Google Chrome", r"Google\Chrome\Application\chrome.exe"),
        ("открой эдж", "Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe"),
        ("open firefox", "Mozilla Firefox", r"Mozilla Firefox\firefox.exe"),
    ):
        path = root + "\\" + relative
        entry = CatalogEntry(name, name, name, path, "--source-shortcut-location=start-menu")
        allowed = trusted_direct_launch(
            goal,
            entry,
            Decision("exe", real=path),
            verify_signature=lambda _: True,
            program_files=(root,),
        )
        assert allowed == ("firefox" not in goal)


def test_signature_binds_name_and_organization_to_executable(monkeypatch):
    from types import SimpleNamespace

    from deskpilot.policy import launch

    monkeypatch.setattr(
        launch.sys if hasattr(launch, "sys") else __import__("sys"), "platform", "win32"
    )
    import ctypes
    import subprocess

    def system_dir(buf, _size):
        buf.value = r"C:\Windows\System32"
        return len(buf.value)

    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GetSystemDirectoryW=system_dir)),
        raising=False,
    )
    output = ["Google LLC\nCN=Google LLC, O=Google LLC, C=US\n"]
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=output[0])
    )
    assert launch.verify_publisher_signature(r"C:\x\chrome.exe")
    assert not launch.verify_publisher_signature(r"C:\x\steam.exe")
    output[0] = "Google LLC\nCN=Google LLC, O=Impostor, C=US\n"
    assert not launch.verify_publisher_signature(r"C:\x\chrome.exe")


def test_browser_marker_and_path_mismatch():
    root = r"C:\Program Files"
    path = root + r"\Google\Chrome\Application\chrome.exe"
    kwargs = dict(verify_signature=lambda _: True, program_files=(root,))
    decision = Decision("exe", real=path)
    assert trusted_direct_launch(
        "open chrome",
        CatalogEntry("Google Chrome", "id", "id", path, "--source-shortcut-location=start-menu"),
        decision,
        **kwargs,
    )
    assert not trusted_direct_launch(
        "open chrome",
        CatalogEntry(
            "Google Chrome", "id", "id", path, "--source-shortcut-location=start-menu --url"
        ),
        decision,
        **kwargs,
    )
    assert not trusted_direct_launch(
        "open chrome",
        CatalogEntry("Google Chrome", "id", "id", path),
        Decision("exe", real=root + r"\Other\chrome.exe"),
        **kwargs,
    )
