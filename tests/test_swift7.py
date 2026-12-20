from deskpilot.policy.launch import (
    CatalogEntry,
    Decision,
    direct_launch_goal,
    trusted_direct_launch,
)


def test_discord_exact_identity():
    path = r"C:\Users\user\AppData\Local\Discord\Discord.exe"
    entry = CatalogEntry("Discord", "id", "id", path)
    decision = Decision("exe", real=path)

    def check(entry=entry, decision=decision, root=r"C:\Users\user\AppData\Local"):
        return trusted_direct_launch(
            "открой дискорд",
            entry,
            decision,
            verify_signature=lambda _: True,
            program_files=(),
            local_appdata=root,
        )

    assert direct_launch_goal("открой окно дискорда") == "discord"
    assert check()
    assert not check(root=r"C:\Users\other\AppData\Local")
    assert not check(entry=CatalogEntry("Discord", "id", "id", path, "--bad"))
    assert not check(decision=Decision("exe", real=path, started="Discord.exe"))
