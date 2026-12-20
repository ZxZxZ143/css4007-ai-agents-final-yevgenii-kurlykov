from types import SimpleNamespace as NS

import pytest

from deskpilot.desktop.types import DesktopError, Rect
from deskpilot.desktop.uia import _ComBackend


class Item:
    CurrentControlType = 50026
    CurrentClassName = "NamedContainerAutomationPeer"
    CurrentAutomationId = "image"
    CurrentProcessId = 7
    CurrentIsEnabled = True
    CurrentIsOffscreen = False
    CurrentBoundingRectangle = NS(left=10, top=20, right=100, bottom=120)

    def GetRuntimeId(self):
        return (1, 2)


class Hits:
    def __init__(self, items):
        self.items, self.Length = items, len(items)

    def GetElement(self, i):
        return self.items[i]


def backend(items, parent):
    b = _ComBackend.__new__(_ComBackend)
    b._ui = NS(UIA_AutomationIdPropertyId=1, UIA_GroupControlTypeId=50026, TreeScope_Subtree=7)
    root = NS(FindAll=lambda scope, condition: Hits(items))
    b._auto = NS(
        ElementFromHandle=lambda hwnd: root,
        CreatePropertyCondition=lambda *a: None,
        RawViewWalker=NS(GetParentElement=lambda el: parent if isinstance(el, Item) else None),
    )
    b.root_of = lambda el: 123
    b._comtypes = NS(COMError=type("COMError", (Exception,), {}))
    return b


def scroll():
    return NS(
        CurrentProcessId=7, CurrentClassName="ScrollViewer", CurrentAutomationId="scrollViewer"
    )


def test_canvas_unique_verified():
    assert backend([Item()], scroll()).paint_canvas(123, 7) == (Rect(10, 20, 100, 120), (1, 2))


@pytest.mark.parametrize(
    "items,parent,pid",
    [
        ([], scroll(), 7),
        ([Item(), Item()], scroll(), 7),
        ([Item()], scroll(), 8),
        ([Item()], None, 7),
        (
            [Item()],
            NS(CurrentProcessId=7, CurrentClassName="other", CurrentAutomationId="scrollViewer"),
            7,
        ),
    ],
)
def test_canvas_fails_closed(items, parent, pid):
    with pytest.raises(DesktopError):
        backend(items, parent).paint_canvas(123, pid)
