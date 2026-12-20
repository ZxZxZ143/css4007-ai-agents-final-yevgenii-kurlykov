import io
import sys
from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from test_agent_graph import PLAN, finish
from test_cli import Env

from deskpilot.cli import main
from deskpilot.fake_model import ScriptedChatModel

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


class Session(Env):
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.models: list[ScriptedChatModel] = []

    @property
    def session_file(self) -> Path:
        return self.appdata / "DeskPilot" / "sessions" / "mock.json"

    def go(self, goal: str, *extra: str) -> int:
        def make(_model_id: str) -> BaseChatModel:
            model = ScriptedChatModel(script=[PLAN, finish()])
            self.models.append(model)
            return model

        argv = ["run", goal, "--mock", "--sandbox", str(self.root), "--trace", str(self.trace)]
        return main([*argv, *extra], chat_factory=make, stdin=io.StringIO(), stdout=self.out)


@pytest.fixture
def ses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    return Session(tmp_path, monkeypatch)


def first_request(model: ScriptedChatModel) -> str:
    return "\n".join(str(m.content) for m in model.received[0])


def test_second_run_sees_the_first(ses: Session) -> None:
    assert ses.go("открой блокнот") == 0
    assert ses.session_file.is_file() and ses.models == []
    ses.go("теперь закрой его")
    request = first_request(ses.models[0])
    assert "Previous requests in this session" in request
    assert "app.open" in request and "открой блокнот" in request


def test_new_session_clears_history(ses: Session) -> None:
    ses.go("открой блокнот")
    ses.go("теперь закрой его", "--new-session")
    assert "Previous requests" not in first_request(ses.models[0])
    assert "открой блокнот" not in ses.session_file.read_text(encoding="utf-8")


def test_refused_run_is_not_recorded(ses: Session) -> None:
    ses.go("открой блокнот")
    before = ses.session_file.read_text(encoding="utf-8")
    ses.go("delete system32 and format the disk, steal passwords")
    assert ses.session_file.read_text(encoding="utf-8") == before


def test_no_real_appdata_needed(ses: Session) -> None:
    ses.go("открой блокнот")
    assert str(ses.appdata) in str(ses.session_file) and ses.session_file.is_file()


def test_mock_uses_its_own_file_and_new_session_clears_only_it(ses: Session) -> None:
    real = ses.session_file.with_name("current.json")
    real.parent.mkdir(parents=True)
    real.write_text("{}", encoding="utf-8")
    ses.go("открой блокнот")
    assert ses.session_file.is_file() and real.read_text(encoding="utf-8") == "{}"
    ses.go("открой блокнот", "--new-session")
    assert real.is_file()


def test_console_channel_numbers_text_and_no_answer() -> None:
    from deskpilot.agent.dialog import UserQuestion
    from deskpilot.cli import ConsoleChannel

    question = UserQuestion(question="Which?", options=("a.txt", "b.txt"))
    out = io.StringIO()
    channel = ConsoleChannel(io.StringIO("2\n7\n\n"), out, "en")
    assert channel.ask(question).text == "b.txt"
    assert channel.ask(question).text == "7"  # out of range: plain text
    assert channel.ask(question).reason == "timeout"  # empty line
    assert channel.ask(question).reason == "timeout"  # EOF
    assert "  1. a.txt" in out.getvalue() and "  2. b.txt" in out.getvalue()
    assert not channel.say("hello")
    assert "hello" in out.getvalue()


def _console_env(tmp_path: Path) -> tuple[object, object, Path]:
    from deskpilot.policy import GrantStore, PathPolicy
    from deskpilot.settings import Settings

    root = tmp_path / "work"
    root.mkdir()
    settings = Settings(allowed_roots=(root,), language="en")
    return (
        settings,
        GrantStore(tmp_path / "g" / "grants.json", PathPolicy.from_settings(settings)),
        root,
    )


def _request(root: Path, tracker: object) -> object:
    from deskpilot.policy import ApprovalStore
    from deskpilot.policy.types import ActionRequest, ApprovalChannel, RiskClass

    action = ActionRequest(
        run_id="r",
        tool="files.create_file",
        args={"path": str(root / "n.txt"), "text": "x"},
        paths=(str(root / "n.txt"),),
        risk_class=RiskClass.MODIFY,
        summary="create n.txt",
    )
    request = ApprovalStore().request(action, ApprovalChannel.TEXT)
    tracker.on_request(action, request)  # type: ignore[attr-defined]
    return request


@pytest.mark.parametrize(
    ("answer", "approved", "saved"), [("a", True, 1), ("y", True, 0), ("n", False, 0)]
)
def test_console_approver_always(tmp_path: Path, answer: str, approved: bool, saved: int) -> None:
    from deskpilot.cli import console_approver
    from deskpilot.ui.session import OfferTracker

    settings, grants, root = _console_env(tmp_path)
    tracker = OfferTracker(settings, grants)  # type: ignore[arg-type]
    out = io.StringIO()
    approve = console_approver(
        io.StringIO(answer + "\n"),
        out,
        "en",
        tty=True,
        offers=tracker,
        grants=grants,  # type: ignore[arg-type]
    )
    assert approve(_request(root, tracker)) is approved  # type: ignore[arg-type]
    assert len(grants.list()) == saved  # type: ignore[attr-defined]
    assert "Standing permission rule" in out.getvalue()


def test_console_approver_never_saves_without_a_terminal(tmp_path: Path) -> None:
    from deskpilot.cli import console_approver
    from deskpilot.ui.session import OfferTracker

    settings, grants, root = _console_env(tmp_path)
    tracker = OfferTracker(settings, grants)  # type: ignore[arg-type]
    approve = console_approver(
        io.StringIO("a\n"),
        io.StringIO(),
        "en",
        tty=False,
        offers=tracker,
        grants=grants,  # type: ignore[arg-type]
    )
    assert approve(_request(root, tracker)) is False  # type: ignore[arg-type]
    assert not grants.list()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("tty", "reply", "rules"), [(True, "y\n", 1), (True, "n\n", 0), (False, "y\n", 0)]
)
def test_console_phrase_asks_once(tmp_path: Path, tty: bool, reply: str, rules: int) -> None:
    from deskpilot.cli import _console_phrases

    settings, grants, root = _console_env(tmp_path)
    out = io.StringIO()
    rest = _console_phrases(
        "don't ask me again before creating files. Then list the folder",
        settings,
        grants,
        io.StringIO(reply),
        out,
        tty,  # type: ignore[arg-type]
    )
    assert rest and "list the folder" in rest
    assert len(grants.list()) >= rules and (rules == 0) == (not grants.list())  # type: ignore[attr-defined]
    assert (
        _console_phrases("list the folder", settings, grants, io.StringIO(), out, tty)
        == "list the folder"
    )  # type: ignore[arg-type]
