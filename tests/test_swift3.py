from deskpilot.app_names import canonical_app, simple_launch
from deskpilot.policy.launch import direct_launch_goal


def test_spoken_names():
    assert simple_launch("открой стиму") == "Steam"
    assert simple_launch("открой окно дискорда") == "Discord"
    assert canonical_app("чата джипи ти") == "ChatGPT"
    assert canonical_app("chatgpt.exe") == "ChatGPT"
    assert direct_launch_goal("открой стиму") == "steam"


def test_reject_extra_content():
    for text in ("открой стим и удали файлы", "открой C:\\steam.exe", "открой https://steam"):
        assert simple_launch(text) is None
