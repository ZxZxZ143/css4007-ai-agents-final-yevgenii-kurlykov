"""Scripted end-to-end flows: REAL desktop tools, real gate and graph, mock layers, scripted model.

Each flow prints and asserts its numbers (model calls, desktop tool calls, graph steps, cards the
person was shown). The model is a script of tool calls; a step may be a function of the messages
so far (it needs ids that exist only at run time: pictures, element refs).
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_desktop_tools import APP, ScriptedUser, box

from deskpilot.adapters.desktop import DesktopHooks
from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.agent.dialog import UserAnswer
from deskpilot.desktop.pointer import MockInput
from deskpilot.desktop.screen import ImageStore, MockScreen
from deskpilot.desktop.types import AppWindow, Rect, UiElement, UiSnapshot
from deskpilot.desktop.uia import MockUia
from deskpilot.desktop.windows import MockWindowSource
from deskpilot.fake_model import ScriptedChatModel, ai_tool_call
from deskpilot.settings import Budgets, Settings
from deskpilot.trace import Outcome

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

Step = AIMessage | Callable[[list[BaseMessage]], AIMessage]
PLAN = ai_tool_call("submit_plan", {"subgoals": ["use the program", "report"]})
FINISH = ai_tool_call("finish", {"summary": "done", "success": True})
GIVE_UP = ai_tool_call("finish", {"summary": "the person stopped me", "success": False})
TABLE: list[str] = []  # one line per flow, shown by `pytest -s` and read by the report


class FlowModel(ScriptedChatModel):
    """Like the scripted model, but a step can be a function of the messages sent."""

    steps: list[Any] = []

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.received.append(list(messages))
        step = self.steps[self.cursor]
        self.cursor += 1
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])


class RenewingUia(MockUia):
    """Like the real UIA layer: every snapshot hands out new element keys."""

    def __init__(self, windows: MockWindowSource) -> None:
        super().__init__(windows)
        self._round = 0

    def snapshot(self, win: AppWindow) -> UiSnapshot:
        snap = super().snapshot(win)
        self._round += 1
        renewed = tuple(replace(e, key=f"{e.key}#{self._round}") for e in snap.elements)
        return UiSnapshot(snap.window, renewed, snap.truncated)

    def _find(self, win: AppWindow, key: str) -> tuple[int, int, UiElement]:
        return super()._find(win, key.split("#")[0])


@dataclass
class Flow:
    result: RunResult
    cards: list[str]
    desktop_calls: int
    user: ScriptedUser | None
    input: MockInput
    src: MockWindowSource
    uia: MockUia
    runtime: Any
    model: FlowModel

    def row(self, name: str) -> str:
        line = (
            f"{name}: outcome={self.result.outcome.value} stop={self.result.stop_reason} "
            f"model_calls={self.result.model_calls} desktop_tool_calls={self.desktop_calls} "
            f"steps={len(self.result.steps)} cards={len(self.cards)}"
        )
        TABLE.append(line)
        print(line)
        return line


class Stage:
    """Mock desktop plus the helpers a flow script needs."""

    def __init__(self, tmp_path: Path, *, renew: bool = False, language: str = "en") -> None:
        self.tmp_path, self.language = tmp_path, language
        self.src = MockWindowSource()
        self.uia: MockUia = RenewingUia(self.src) if renew else MockUia(self.src)
        self.input = MockInput()
        self.store = ImageStore()
        self.hooks = DesktopHooks(
            windows=self.src,
            uia=self.uia,
            screen=MockScreen(store=self.store),
            input=self.input,
            sleep=lambda _s: None,
        )
        self.runtime: Any = None

    # script helpers -------------------------------------------------------------------------

    def ref(self, name: str) -> str:
        """The newest ref the runtime issued for the element called `name`."""
        found = [r for r, info in self.runtime._refs.items() if info.sig[1] == name]
        return max(found, key=lambda r: int(r[1:]))

    def shot(self) -> str:
        return next(reversed(self.runtime._shots))

    @staticmethod
    def call(name: str, **args: Any) -> AIMessage:
        return ai_tool_call(name.replace(".", "__"), args)

    def do(self, name: str, **args: Any) -> Callable[[list[BaseMessage]], AIMessage]:
        """A step whose arguments are computed when the model is asked (`args` may be callables)."""

        def step(_messages: list[BaseMessage]) -> AIMessage:
            return self.call(name, **{k: v() if callable(v) else v for k, v in args.items()})

        return step

    def run(
        self,
        steps: list[Step],
        *,
        user: ScriptedUser | None = None,
        approve: bool = True,
        approver: Callable[[Any], bool] | None = None,
        goal: str = "work with the program on the screen",
    ) -> Flow:
        root = self.tmp_path / "sandbox"
        root.mkdir(exist_ok=True)
        cards: list[str] = []

        def record(request: Any) -> bool:
            cards.append(request.summary)
            return approver(request) if approver is not None else approve

        model = FlowModel(steps=steps)
        deps = build_deps(
            Settings(
                allowed_roots=(root,),
                language=self.language,  # type: ignore[arg-type]
                budgets=Budgets(tool_calls=200, steps=100),
            ),
            goal,
            chat_factory=lambda _id: model,  # type: ignore[arg-type, return-value]
            trace_path=self.tmp_path / "trace.jsonl",
            approver=record,
            desktop=self.hooks,
            user=user,
        )
        self.runtime = deps.desktop
        result = run_goal(goal, deps)
        desktop = sum(1 for s in result.steps if s.tool.startswith("desktop."))
        return Flow(
            result, cards, desktop, user, self.input, self.src, self.uia, self.runtime, model
        )


def start(stage: Stage) -> list[Step]:
    """windows, use (asks), elements: the opening of every flow (window id w1)."""
    return [
        PLAN,
        stage.call("desktop.windows"),
        stage.call("desktop.use", window="w1"),
        stage.call("desktop.elements", window="w1"),
    ]


# (a) toggle a setting ---------------------------------------------------------------------------


def test_flow_a_toggle_a_setting(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Settings", exe=APP)
    toggle = stage.uia.add(
        win, "checkbox", "Dark mode", actions={"toggle"}, rect=box(0), checked=False
    )
    for i in range(1, 5):
        stage.uia.add(win, "button", f"Section {i}", actions={"invoke"}, rect=box(i))
    steps = [
        *start(stage),
        stage.do("desktop.act", ref=lambda: stage.ref("Dark mode"), action="toggle"),
    ]
    flow = stage.run([*steps, FINISH], goal="turn on dark mode in the Settings window")
    flow.row("a toggle a setting")
    state = next(e for e in stage.uia.snapshot(win).elements if e.key.split("#")[0] == toggle.key)
    assert flow.result.outcome is Outcome.COMPLETED and state.checked is True
    assert (flow.result.model_calls, flow.desktop_calls, len(flow.cards)) == (6, 4, 1)
    assert "control the program" in flow.cards[0]  # one card for the program, none for the toggle


# (b) write a chat message and press Send, with approval -----------------------------------------


def test_flow_b_write_a_message_and_send_with_approval(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Team chat", exe=APP)
    stage.uia.add(win, "edit", "Message", actions={"set_text", "focus"}, rect=box(0))
    send = stage.uia.add(win, "button", "Send", actions={"invoke"}, rect=box(1))
    stage.uia.add(win, "list", "History", rect=box(2))
    sent: list[str] = []
    stage.uia.on(send, "invoke", lambda: sent.append("sent"))
    steps = [
        *start(stage),
        stage.do("desktop.set_text", ref=lambda: stage.ref("Message"), text="Meeting at 10"),
        stage.do("desktop.act", ref=lambda: stage.ref("Send"), action="invoke"),
        FINISH,
    ]
    flow = stage.run(steps, goal="write 'Meeting at 10' in the team chat and send it")
    flow.row("b chat message + Send")
    assert flow.result.outcome is Outcome.UNVERIFIED and sent == [
        "sent"
    ]  # a click cannot be read back
    assert len(flow.cards) == 2 and 'Text entered by DeskPilot: "Meeting at 10"' in flow.cards[1]
    assert flow.desktop_calls == 5


def test_flow_b_refused_send_sends_nothing(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Team chat", exe=APP)
    stage.uia.add(win, "edit", "Message", actions={"set_text", "focus"}, rect=box(0))
    send = stage.uia.add(win, "button", "Send", actions={"invoke"}, rect=box(1))
    stage.uia.add(win, "list", "History", rect=box(2))
    sent: list[str] = []
    stage.uia.on(send, "invoke", lambda: sent.append("sent"))
    cards: list[str] = []

    def approver(request: Any) -> bool:
        cards.append(request.summary)
        return "control the program" in request.summary  # the program yes, the Send card no

    steps = [
        *start(stage),
        stage.do("desktop.set_text", ref=lambda: stage.ref("Message"), text="Hi"),
        stage.do("desktop.act", ref=lambda: stage.ref("Send"), action="invoke"),
        GIVE_UP,
    ]
    flow = stage.run(steps, approver=approver)
    flow.row("b2 Send refused")
    assert sent == [] and len(cards) == 2 and flow.result.outcome is not Outcome.COMPLETED


# (c) a program without elements, through pictures -----------------------------------------------


def test_flow_c_program_without_elements_uses_pictures(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Paint-like", exe=APP)
    stage.uia.add(win, "pane", "Canvas", rect=win.rect)
    steps = [
        *start(stage),
        stage.do("desktop.look", window="w1"),
        stage.do("desktop.click", shot_id=stage.shot, x=300, y=200, kind="left"),
        FINISH,
    ]
    flow = stage.run(steps, goal="click in the middle of the paint canvas")
    flow.row("c picture-only program")
    assert flow.result.outcome is Outcome.UNVERIFIED  # a click cannot be read back
    assert [e for e in stage.input.events if e[0] == "click"]
    assert len(flow.cards) >= 2 and any("OpenAI" in c for c in flow.cards)
    assert any("cannot be detected" in c for c in flow.cards)  # the few-elements warning


# (d) a click that opens a modal dialog of the same process ----------------------------------------


def test_flow_d_click_opens_a_modal_dialog_of_the_same_program(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    open_btn = stage.uia.add(win, "button", "Export", actions={"invoke"}, rect=box(0))
    for i in range(1, 4):
        stage.uia.add(win, "button", f"Tool {i}", actions={"invoke"}, rect=box(i))
    done: list[str] = []

    def open_dialog() -> None:
        dialog = stage.src.add(
            "Export options", exe=APP, pid=win.pid, rect=Rect(300, 200, 700, 500)
        )
        ok = stage.uia.add(
            dialog, "button", "Preview", actions={"invoke"}, rect=Rect(320, 300, 420, 330)
        )
        stage.uia.add(dialog, "text", "Format", rect=Rect(320, 240, 420, 270))
        stage.uia.on(ok, "invoke", lambda: done.append("previewed"))

    stage.uia.on(open_btn, "invoke", open_dialog)
    steps = [
        *start(stage),
        stage.do("desktop.act", ref=lambda: stage.ref("Export"), action="invoke"),
        stage.call("desktop.windows"),
        stage.call("desktop.elements", window="w2"),
        stage.do("desktop.act", ref=lambda: stage.ref("Preview"), action="invoke"),
        FINISH,
    ]
    flow = stage.run(steps, goal="export the document with the default options")
    flow.row("d modal dialog of the same process")
    assert flow.result.outcome is Outcome.UNVERIFIED and done == ["previewed"]
    assert len(flow.cards) == 1  # the program was allowed once; its dialog needs no second card


# (e) a form with 14 fields ------------------------------------------------------------------------


def test_flow_e_form_with_14_fields(tmp_path: Path) -> None:
    stage = Stage(tmp_path, renew=True)
    win = stage.src.add("Registration", exe=APP, rect=Rect(100, 100, 900, 900))
    names = [f"Field {i}" for i in range(14)]
    for i, name in enumerate(names):
        stage.uia.add(
            win,
            "edit",
            name,
            actions={"set_text", "focus"},
            rect=Rect(120, 110 + 40 * i, 320, 140 + 40 * i),
        )
    stage.uia.add(win, "button", "Next", actions={"invoke"}, rect=Rect(120, 700, 320, 730))
    steps = [*start(stage)]
    for i, name in enumerate(names):
        steps.append(
            stage.do("desktop.set_text", ref=lambda n=name: stage.ref(n), text=f"value {i}")
        )
    steps += [stage.do("desktop.act", ref=lambda: stage.ref("Next"), action="invoke"), FINISH]
    flow = stage.run(steps, goal="fill in the registration form and go to the next page")
    flow.row("e form with 14 fields")
    assert flow.result.outcome is Outcome.UNVERIFIED and len(flow.cards) == 1  # Next is a click
    values = [e.value for e in stage.uia.snapshot(win).elements if e.role == "edit"]
    assert values == [f"value {i}" for i in range(14)]
    assert flow.desktop_calls == 3 + 14 + 1


def test_flow_e_form_listings_between_fields_do_not_trip_no_visible_change(tmp_path: Path) -> None:
    stage = Stage(tmp_path, renew=True)
    win = stage.src.add("Registration", exe=APP, rect=Rect(100, 100, 900, 900))
    names = [f"Field {i}" for i in range(6)]
    for i, name in enumerate(names):
        stage.uia.add(
            win,
            "edit",
            name,
            actions={"set_text", "focus"},
            rect=Rect(120, 110 + 40 * i, 320, 140 + 40 * i),
        )
    steps = [*start(stage)]
    for i, name in enumerate(names):
        steps.append(stage.do("desktop.set_text", ref=lambda n=name: stage.ref(n), text=f"v{i}"))
        steps.append(stage.call("desktop.elements", window="w1"))
    flow = stage.run([*steps, FINISH], goal="fill in the form")
    flow.row("e2 form, listing after each field")
    assert (
        flow.result.outcome is Outcome.COMPLETED and flow.result.stop_reason != "no_visible_change"
    )


def test_no_visible_change_stops_three_no_op_actions_even_when_keys_are_renewed(
    tmp_path: Path,
) -> None:
    stage = Stage(tmp_path, renew=True)
    win = stage.src.add("Stuck", exe=APP)
    stage.uia.add(win, "button", "Does nothing", actions={"invoke"}, rect=box(0))
    for i in range(1, 4):
        stage.uia.add(win, "text", f"Label {i}", rect=box(i))
    act = stage.do("desktop.act", ref=lambda: stage.ref("Does nothing"), action="invoke")
    again = stage.call("desktop.elements", window="w1")
    flow = stage.run([*start(stage), act, again, act, again, act, again, FINISH])
    flow.row("g no-op actions with renewed keys")
    assert flow.result.stop_reason == "no_visible_change"


# (f) the person takes over -----------------------------------------------------------------------


def _takeover_stage(tmp_path: Path) -> tuple[Stage, Any]:
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    toggle = stage.uia.add(
        win, "checkbox", "Word wrap", actions={"toggle"}, rect=box(0), checked=False
    )
    for i in range(1, 4):
        stage.uia.add(win, "button", f"Tool {i}", actions={"invoke"}, rect=box(i))
    return stage, toggle


def _take_over(stage: Stage, step: Callable[[list[BaseMessage]], AIMessage]) -> Step:
    def act(messages: list[BaseMessage]) -> AIMessage:
        stage.input.simulate_takeover()  # the person touches the mouse before this action
        return step(messages)

    return act


def test_flow_f_takeover_then_continue(tmp_path: Path) -> None:
    stage, _toggle = _takeover_stage(tmp_path)
    user = ScriptedUser("Continue")
    toggle = stage.do("desktop.act", ref=lambda: stage.ref("Word wrap"), action="toggle")
    steps = [
        *start(stage),
        _take_over(stage, toggle),
        stage.call("desktop.elements", window="w1"),
        toggle,
        FINISH,
    ]
    flow = stage.run(steps, user=user)
    flow.row("f takeover -> Continue")
    assert flow.result.outcome is Outcome.COMPLETED
    assert len(user.questions) == 1 and len(flow.cards) == 1
    checked = [
        e.checked
        for e in stage.uia.snapshot(stage.src.windows()[0]).elements
        if e.name == "Word wrap"
    ]
    assert checked == [True]  # done once, after the person gave the computer back


def test_takeover_replacement_with_same_label_is_not_recovery(tmp_path: Path) -> None:
    stage, original = _takeover_stage(tmp_path)
    user = ScriptedUser("Continue")
    toggle = stage.do("desktop.act", ref=lambda: stage.ref("Word wrap"), action="toggle")
    elements = stage.call("desktop.elements", window="w1")

    def replace_then_list(messages: list[BaseMessage]) -> AIMessage:
        win = stage.src.windows()[0]
        stage.uia.remove(original.key)
        stage.uia.add(win, "checkbox", "Word wrap", actions={"toggle"}, rect=box(0), checked=False)
        return elements

    flow = stage.run(
        [*start(stage), _take_over(stage, toggle), replace_then_list, toggle, FINISH], user=user
    )
    assert flow.result.outcome is Outcome.PARTIAL
    actions = [s for s in flow.result.steps if s.tool == "desktop.act"]
    assert len(actions) == 2 and not actions[0].ok and actions[1].ok and actions[1].verified
    assert len(user.questions) == 1 and len(flow.cards) == 1
    assert stage.uia.snapshot(stage.src.windows()[0]).elements[-1].checked is True


def test_takeover_without_runtime_identity_stays_partial(tmp_path: Path) -> None:
    stage, _ = _takeover_stage(tmp_path)
    stage.uia.recovery_identity = lambda _win, _key: None
    user = ScriptedUser("Continue")
    toggle = stage.do("desktop.act", ref=lambda: stage.ref("Word wrap"), action="toggle")
    flow = stage.run(
        [
            *start(stage),
            _take_over(stage, toggle),
            stage.call("desktop.elements", window="w1"),
            toggle,
            FINISH,
        ],
        user=user,
    )
    assert flow.result.outcome is Outcome.PARTIAL
    actions = [s for s in flow.result.steps if s.tool == "desktop.act"]
    assert len(actions) == 2 and not actions[0].ok and actions[1].ok and actions[1].verified
    assert len(user.questions) == 1 and len(flow.cards) == 1


def test_flow_f_takeover_then_stop(tmp_path: Path) -> None:
    stage, _toggle = _takeover_stage(tmp_path)
    user = ScriptedUser("Stop")
    toggle = stage.do("desktop.act", ref=lambda: stage.ref("Word wrap"), action="toggle")
    flow = stage.run([*start(stage), _take_over(stage, toggle), GIVE_UP], user=user)
    flow.row("f takeover -> Stop")
    assert flow.result.stop_reason == "stopped_by_user"
    assert not [e for e in stage.input.events] and len(user.questions) == 1


def test_flow_f_takeover_then_timeout_halts_every_desktop_tool(tmp_path: Path) -> None:
    stage, _toggle = _takeover_stage(tmp_path)
    user = ScriptedUser(UserAnswer(reason="timeout"))
    toggle = stage.do("desktop.act", ref=lambda: stage.ref("Word wrap"), action="toggle")
    steps = [
        *start(stage),
        _take_over(stage, toggle),
        stage.call("desktop.elements", window="w1"),  # halted: no reading, no card
        stage.call("desktop.windows"),
        stage.call("desktop.use", window="w1"),
        GIVE_UP,
    ]
    flow = stage.run(steps, user=user)
    flow.row("f takeover -> timeout (halted, then 3 more calls)")
    assert flow.result.outcome is not Outcome.COMPLETED
    assert len(flow.cards) == 1 and len(user.questions) == 1  # no card after the halt
    last = flow.model.received[-1]
    refused = [m for m in last if isinstance(m, ToolMessage) and "took over" in str(m.content)]
    assert len(refused) >= 3 and not stage.input.events  # elements, windows and use all refused
