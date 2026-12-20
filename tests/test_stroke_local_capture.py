from PIL import Image
from test_desktop_screen import FakeGrabber, Windows, element, make_window

from deskpilot.desktop.screen import Win32Screen
from deskpilot.desktop.types import Rect


def test_local_capture_redacts_without_storing_or_annotating():
    win = make_window()
    screen = Win32Screen(Windows(win), FakeGrabber(Image.new("RGB", (400, 300), "white")))
    secret = element(Rect(110, 60, 150, 90), role="edit", password=True)
    button = element(Rect(200, 100, 250, 130))
    image = screen.capture_local(win, (secret, button))
    assert image.getpixel((20, 20)) == (96, 96, 96)
    assert image.getpixel((100, 50)) == (255, 255, 255)
    assert not screen.store._shots
