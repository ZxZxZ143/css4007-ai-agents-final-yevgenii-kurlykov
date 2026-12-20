from pathlib import Path

from test_desktop_flows import FINISH, Stage, start
from test_desktop_tools import APP, box


def test_duplicate_use_stops_after_second_refusal_despite_listing(tmp_path: Path) -> None:
    stage = Stage(tmp_path, language="ru")
    win = stage.src.add("Paint", exe=APP)
    stage.uia.add(win, "button", "Brush", actions={"invoke"}, rect=box(0))
    use = stage.call("desktop.use", window="w1")
    flow = stage.run([*start(stage), use, stage.call("desktop.windows"), use, FINISH])
    assert flow.result.stop_reason == "repeated_failure"
    assert "отклонено" in flow.result.summary


def test_duplicate_use_allows_different_action(tmp_path: Path) -> None:
    stage = Stage(tmp_path)
    win = stage.src.add("Paint", exe=APP)
    stage.uia.add(win, "button", "Brush", actions={"invoke"}, rect=box(0))
    flow = stage.run([*start(stage), stage.call("desktop.use", window="w1"), FINISH])
    assert flow.result.stop_reason == "finished"


def test_picture_refusal_survives_refresh_and_changed_explanation(
    tmp_path: Path, monkeypatch: object
) -> None:
    from deskpilot.adapters.base import ToolError
    from deskpilot.adapters.desktop_tools import DesktopTools

    def refuse(*_args: object) -> str:
        raise ToolError("permission", "Pictures are unavailable for this window.")

    monkeypatch.setattr(DesktopTools, "look_summary", refuse)  # type: ignore[attr-defined]
    stage = Stage(tmp_path)
    win = stage.src.add("Paint", exe=APP)
    stage.uia.add(win, "button", "Brush", actions={"invoke"}, rect=box(0))
    flow = stage.run(
        [
            *start(stage),
            stage.call("desktop.look", window="w1", why_not_elements="first reason"),
            stage.call("desktop.elements", window="w1"),
            stage.call("desktop.look", window="w1", why_not_elements="another reason"),
            FINISH,
        ]
    )
    assert flow.result.stop_reason == "repeated_failure"


def test_fresh_refs_same_element_stops_but_different_target_does_not(
    tmp_path: Path, monkeypatch: object
) -> None:
    from deskpilot.adapters.base import ToolError
    from deskpilot.adapters.desktop_tools import DesktopTools

    def refuse(*_args: object) -> str:
        raise ToolError("unsupported", "Action unavailable.")

    monkeypatch.setattr(DesktopTools, "act_summary", refuse)  # type: ignore[attr-defined]
    stage = Stage(tmp_path, renew=True)
    win = stage.src.add("Paint", exe=APP)
    stage.uia.add(win, "button", "Brush", actions={"invoke"}, rect=box(0))
    stage.uia.add(win, "button", "Eraser", actions={"invoke"}, rect=box(1))
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref("Brush"), action="invoke"),
            stage.do("desktop.act", ref=lambda: stage.ref("Eraser"), action="invoke"),
            stage.call("desktop.elements", window="w1"),
            stage.do("desktop.act", ref=lambda: stage.ref("Brush"), action="invoke"),
            FINISH,
        ]
    )
    assert flow.result.stop_reason == "repeated_failure"
    assert flow.model.cursor >= 8


def test_successful_use_resets_refusals(tmp_path: Path, monkeypatch: object) -> None:
    from test_desktop_flows import PLAN

    from deskpilot.adapters.base import ToolError
    from deskpilot.adapters.desktop_tools import DesktopTools

    def refuse(*_args: object) -> str:
        raise ToolError("permission", "Pictures are unavailable for this window.")

    monkeypatch.setattr(DesktopTools, "look_summary", refuse)  # type: ignore[attr-defined]
    stage = Stage(tmp_path)
    stage.src.add("Paint", exe=APP)
    look = stage.call("desktop.look", window="w1", why_not_elements="first reason")
    flow = stage.run(
        [
            PLAN,
            stage.call("desktop.windows"),
            look,
            stage.call("desktop.use", window="w1"),
            look,
            FINISH,
        ]
    )
    assert flow.result.stop_reason == "finished"


def test_malformed_ref_does_not_crash(tmp_path: Path, monkeypatch: object) -> None:
    from deskpilot.adapters.base import ToolError
    from deskpilot.adapters.registry import ToolRegistry

    original = ToolRegistry.build_action

    def refuse(self: object, run_id: str, tool: str, raw_args: object, *args: object) -> object:
        if tool == "desktop.act":
            raise ToolError("unsupported", "Action unavailable.")
        return original(self, run_id, tool, raw_args, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(ToolRegistry, "build_action", refuse)  # type: ignore[attr-defined]
    stage = Stage(tmp_path)
    stage.src.add("Paint", exe=APP)
    bad = stage.call("desktop.act", ref=["bad"], action="invoke")
    flow = stage.run([*start(stage), bad, bad, FINISH])
    assert flow.result.stop_reason == "repeated_failure"
