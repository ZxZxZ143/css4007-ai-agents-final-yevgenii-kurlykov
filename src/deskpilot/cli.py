"""Command line entry point: `deskpilot run "<goal>"`."""

from __future__ import annotations

import argparse
import contextlib
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Literal, TextIO

from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot import __version__
from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.agent.deps import WebHooks
from deskpilot.agent.dialog import MAX_ANSWER_CHARS, UserAnswer, UserQuestion
from deskpilot.agent.runner import PREFILTER_REFUSED, report_for
from deskpilot.agent.session import SessionStore
from deskpilot.cache import RecipeCache
from deskpilot.model import ModelConfig, ModelConfigError, create_openai_chat, load_api_key
from deskpilot.policy import ApprovalRequest, GrantStore, PathPolicy
from deskpilot.policy.grant_phrases import analyze_grant_phrase, analyze_revoke_phrase
from deskpilot.policy.grants import GrantError, default_grants_path
from deskpilot.prefilter import evaluate
from deskpilot.settings import Settings, SettingsError, default_settings_path, load_settings
from deskpilot.testing.web_fixtures import fixture_web, serve_fixtures
from deskpilot.trace import Outcome

ChatFactory = Callable[[str], BaseChatModel]

EXIT_OK = 0
EXIT_NOT_COMPLETED = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3  # `deskpilot check`: the pre-filter would refuse the goal (flag and pass exit 0)
EXIT_INTERRUPTED = 130
UI_HINT = "Окну нужен pywebview: выполните  uv sync --extra ui"

_YES = frozenset({"y", "yes", "д", "да"})
_ALWAYS = frozenset({"a", "always", "всегда"})
_TEXT = {
    "ru": {
        "approve": "Подтвердить? [y/N] ",
        "action": "Требуется подтверждение действия",
        "non_tty": "Ввод не является терминалом: действие отклонено автоматически.",
        "no_key": "Ошибка: не задан OPENAI_API_KEY. Добавьте его в файл .env или в окружение.",
        "interrupted": "Остановлено пользователем",
        "trace": "Трассировка",
        "answer": "Ответ (номер или текст, пустая строка: без ответа): ",
        "always": "Правило постоянного разрешения",
        "approve_always": "Подтвердить? [y/N, a = разрешать всегда] ",
        "grant_failed": "Не удалось сохранить постоянное разрешение.",
        "save_rule": "Сохранить правило? [y/N] ",
        "no_save": "Ввод не является терминалом: правило не сохранено.",
        "removed": "Постоянных разрешений удалено",
        "saved": "Постоянных разрешений сохранено",
        "refused": "Так сохранить разрешение нельзя",
    },
    "en": {
        "approve": "Approve? [y/N] ",
        "action": "Action needs approval",
        "non_tty": "Input is not a terminal: the action was denied automatically.",
        "no_key": "Error: OPENAI_API_KEY is not set. Put it in your .env file or the environment.",
        "interrupted": "Stopped by the user",
        "trace": "Trace",
        "answer": "Answer (number or text, empty line: no answer): ",
        "always": "Standing permission rule",
        "approve_always": "Approve? [y/N, a = always allow] ",
        "grant_failed": "Could not save the standing permission.",
        "save_rule": "Save the rule? [y/N] ",
        "no_save": "Input is not a terminal: the rule was not saved.",
        "removed": "Standing permissions removed",
        "saved": "Standing permissions saved",
        "refused": "This permission cannot be saved",
    },
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deskpilot", description="Policy-gated desktop agent.")
    parser.add_argument("--version", action="version", version=f"deskpilot {__version__}")
    commands = parser.add_subparsers(dest="command", title="commands")
    run = commands.add_parser("run", help="run one goal")
    run.add_argument("goal", help="what the agent should do")
    run.add_argument("--mock", action="store_true", help="use mock adapters (no real desktop)")
    run.add_argument("--sandbox", type=Path, help="existing directory used as the only file zone")
    run.add_argument(
        "--web-fixtures",
        action="store_true",
        help="serve the local fixture site for this run only (web demo; loopback allowed)",
    )
    run.add_argument("--no-cache", action="store_true", help="do not use the recipe cache")
    run.add_argument("--settings", type=Path, help="settings TOML file")
    run.add_argument("--trace", type=Path, help="trace JSONL path")
    run.add_argument("--new-session", action="store_true", help="forget the previous requests")
    run.add_argument("--json", action="store_true", help="print the run result as JSON")
    run.add_argument("--model", help="fast model id")
    run.add_argument("--strong-model", help="strong model id")
    ui = commands.add_parser(
        "ui", help="open the desktop island window (needs `uv sync --extra ui`)"
    )
    ui.add_argument("--mock", action="store_true", help="use mock adapters (no real desktop)")
    ui.add_argument("--sandbox", type=Path, help="existing directory used as the only file zone")
    ui.add_argument(
        "--web-fixtures",
        action="store_true",
        help="serve the local fixture site while the window is open (loopback allowed)",
    )
    ui.add_argument("--no-cache", action="store_true", help="do not use the recipe cache")
    ui.add_argument("--settings", type=Path, help="settings TOML file")
    ui.add_argument("--new-session", action="store_true", help="forget the previous requests")
    ui.add_argument("--model", help="fast model id")
    ui.add_argument("--strong-model", help="strong model id")
    ui.add_argument(
        "--hotkey",
        default=None,
        help="global hotkey that opens the chat (default ctrl+shift+space)",
    )
    ui.add_argument(
        "--stop-hotkey",
        default=None,
        help="global emergency-stop hotkey (default ctrl+shift+backspace)",
    )
    ui.add_argument(
        "--wake",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="listen for the wake phrase for this start, whatever the settings say",
    )
    ui.add_argument(
        "--speech",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="speak answers aloud for this start, whatever the settings say",
    )
    ui.add_argument(
        "--voice",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="mic button and push-to-talk (needs `uv sync --extra voice`; default on)",
    )
    ui.add_argument(
        "--voice-auto-submit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="send a spoken goal at once (or wait for Enter) for this start, over the settings",
    )
    ui.add_argument(
        "--voice-debug-wav",
        action="store_true",
        help="save each utterance as a WAV in a temp folder (debug; audio is not kept otherwise)",
    )
    ui.add_argument("--smoke", type=float, help=argparse.SUPPRESS)  # dev: scripted window check
    check = commands.add_parser(
        "check", help="show the pre-filter decision for a goal (runs nothing; exit 3 = refuse)"
    )
    check.add_argument("goal", help="the goal text to check")
    voice = commands.add_parser("voice", help="local speech-to-text models (voice extra)")
    voice_commands = voice.add_subparsers(dest="voice_command", required=True)
    voice_commands.add_parser("download", help="download and verify the pinned STT models")
    voice_commands.add_parser("status", help="show which STT models are installed")
    voice_commands.add_parser("bench", help="measure load time, RTF and peak RSS per engine")
    mic_check = voice_commands.add_parser(
        "mic-check", help="measure the microphone: levels, speech, wake phrase (stores no audio)"
    )
    mic_check.add_argument("--seconds", type=float, default=8.0, help="speech phase length")
    mic_check.add_argument("--settings", type=Path, help="settings TOML file")
    transcribe = voice_commands.add_parser("transcribe", help="transcribe a 16 kHz mono WAV")
    transcribe.add_argument("wav", type=Path)
    transcribe.add_argument("--engine", choices=("streaming", "final", "digits"), default="final")
    evaluate = commands.add_parser(
        "eval", help="run the evaluation scenario set against the model (costs tokens)"
    )
    evaluate.add_argument("--out", type=Path, help="output folder (results.jsonl, summary.md)")
    evaluate.add_argument("--repeat", type=int, default=1, help="runs per scenario")
    evaluate.add_argument("--only", help="comma-separated scenario ids")
    evaluate.add_argument(
        "--max-total-tokens", type=int, help="stop cleanly after this many tokens"
    )
    evaluate.add_argument("--dry-run", action="store_true", help="list the runs; call nothing")
    evaluate.add_argument("--model", help="model id (default: the configured default)")
    browser = commands.add_parser("browser", help="the persistent DeskPilot browser profile")
    browser_commands = browser.add_subparsers(dest="browser_command", required=True)
    login = browser_commands.add_parser(
        "login", help="open the DeskPilot profile in an ordinary window to sign in by hand"
    )
    login.add_argument("url", nargs="?", help="optional http(s) page to open")
    login.add_argument("--settings", type=Path, help="settings TOML (chooses browser_channel)")
    adapter = commands.add_parser("adapter", help="developer tool: adapter skeleton generator")
    adapter_commands = adapter.add_subparsers(dest="adapter_command", required=True)
    new = adapter_commands.add_parser(
        "new", help="create an adapter module and its tests (inactive until you register it)"
    )
    new.add_argument("name", help="adapter name, e.g. notes")
    new.add_argument(
        "--tool", action="append", dest="tools", metavar="VERB", help="tool name; repeatable"
    )
    new.add_argument("--risk", default="read", help="read (default) or modify")
    new.add_argument("--dir", type=Path, help="project folder to write into (default: this repo)")
    new.add_argument("--dry-run", action="store_true", help="validate and list; write nothing")
    return parser


def _with(settings: Settings, **updates: Any) -> Settings:
    return Settings.model_validate({**settings.model_dump(), **updates})


def _prepare_settings(args: argparse.Namespace) -> Settings:
    if args.settings is not None and not args.settings.is_file():
        raise SettingsError(f"settings file not found: {args.settings}")
    settings = load_settings(args.settings).settings
    updates: dict[str, Any] = {}
    if args.sandbox is not None:
        if not args.sandbox.is_dir():
            raise SettingsError(f"sandbox directory does not exist: {args.sandbox}")
        root = args.sandbox.resolve()
        updates.update(allowed_roots=(root,), sandbox_dir=root)
    if args.model:
        updates["model_id"] = args.model
    if args.strong_model:
        updates["strong_model_id"] = args.strong_model
    return _with(settings, **updates) if updates else settings


def console_approver(
    stdin: TextIO,
    stdout: TextIO,
    language: Literal["ru", "en"],
    *,
    tty: bool,
    offers: Any = None,
    grants: GrantStore | None = None,
) -> Callable[[ApprovalRequest], bool]:
    """Ask on the console. Only an explicit yes approves; a non-terminal input always denies.

    With `offers` (an OfferTracker) and `grants`, a request that has an offer also accepts
    "a" / "всегда": approve it and save exactly that rule.
    """
    text = _TEXT[language]

    def approve(request: ApprovalRequest) -> bool:
        print(f"{text['action']}: {request.tool}\n{request.summary}", file=stdout)
        if not tty:
            print(text["non_tty"], file=stdout)
            return False
        offer = offers.offer(request.approval_id) if offers is not None else None
        if offer is None or grants is None:
            print(text["approve"], end="", file=stdout, flush=True)
            return stdin.readline().strip().lower() in _YES
        print(f"{text['always']}: {offer.describe(language)}", file=stdout)
        print(text["approve_always"], end="", file=stdout, flush=True)
        answer = stdin.readline().strip().lower()
        if answer in _ALWAYS:
            try:
                grants.add(offer, "button")
            except GrantError:
                print(text["grant_failed"], file=stdout)
            return True
        return answer in _YES

    return approve


class ConsoleChannel:
    """Questions and messages of the agent on a terminal. An empty line or EOF is no answer."""

    def __init__(self, stdin: TextIO, stdout: TextIO, language: Literal["ru", "en"]) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._prompt = _TEXT[language]["answer"]

    def ask(self, question: UserQuestion) -> UserAnswer:
        print(question.question, file=self._stdout)
        for number, option in enumerate(question.options, 1):
            print(f"  {number}. {option}", file=self._stdout)
        print(self._prompt, end="", file=self._stdout, flush=True)
        line = self._stdin.readline().strip()
        if not line:
            return UserAnswer(reason="timeout")
        if line.isdecimal() and 1 <= int(line) <= len(question.options):
            line = question.options[int(line) - 1]
        return UserAnswer(reason="answered", text=line[:MAX_ANSWER_CHARS])

    def say(self, text: str) -> bool:
        print(text, file=self._stdout)
        return False


def _console_phrases(
    goal: str,
    settings: Settings,
    grants: GrantStore,
    stdin: TextIO,
    stdout: TextIO,
    tty: bool,
) -> str | None:
    """A standing-permission phrase before the goal: save (after one y/N on a terminal), revoke
    or explain. Returns the goal to run: the same text, the remainder, or None."""
    if evaluate(goal).verdict == "refuse":  # a flagged wording still only leads to a question
        return goal
    revoke = analyze_revoke_phrase(goal, settings)
    analysis = revoke if revoke is not None else analyze_grant_phrase(goal, settings)
    if analysis is None:
        return goal
    text = _TEXT[settings.language]
    if analysis.offers and revoke is not None:
        print(f"{text['removed']}: {sum(grants.revoke(o) for o in analysis.offers)}", file=stdout)
    elif analysis.offers:
        for offer in analysis.offers:
            print(f"{text['always']}: {offer.describe(settings.language)}", file=stdout)
        if not tty:
            print(text["no_save"], file=stdout)
        else:
            print(text["save_rule"], end="", file=stdout, flush=True)
            if stdin.readline().strip().lower() in _YES:
                saved = 0
                for offer in analysis.offers:
                    with contextlib.suppress(GrantError):
                        grants.add(offer, "phrase")
                        saved += 1
                print(f"{text['saved']}: {saved}", file=stdout)
    else:
        print(f"{text['refused']}: {', '.join(r[:60] for r in analysis.refused[:5])}", file=stdout)
    return analysis.remainder or None


def _chat_factory(missing_key: list[bool]) -> ChatFactory:
    def make(model_id: str) -> BaseChatModel:
        try:
            key = load_api_key(Path(".env"))
        except ModelConfigError:
            missing_key.append(True)
            raise
        return create_openai_chat(ModelConfig(model_id=model_id), key)

    return make


def _report(result: RunResult, language: Literal["ru", "en"]) -> str:
    report = getattr(result, "report", None)
    if isinstance(report, str) and report:
        return report
    return report_for(result, language)


def _summary_line(result: RunResult) -> str:
    return (
        f"outcome={result.outcome.value} stop={result.stop_reason} steps={len(result.steps)} "
        f"model_calls={result.model_calls} tokens={result.tokens} cache={result.cache} "
        f"tier={result.tier.start}->{result.tier.final}"
    )


def _run(
    args: argparse.Namespace,
    chat_factory: ChatFactory | None,
    stdin: TextIO,
    stdout: TextIO,
    tty: bool,
) -> int:
    with contextlib.ExitStack() as stack:
        web: WebHooks | None = None
        kept: list[str] = []
        settings = _prepare_settings(args)
        if args.web_fixtures:
            web, kept = fixture_web(stack.enter_context(serve_fixtures()))
            settings = _with(settings, browser_allow_loopback=True, browser="managed")
        return _run_with(args, settings, web, kept, chat_factory, stdin, stdout, tty)


def _run_with(
    args: argparse.Namespace,
    settings: Settings,
    web: WebHooks | None,
    kept: list[str],
    chat_factory: ChatFactory | None,
    stdin: TextIO,
    stdout: TextIO,
    tty: bool,
) -> int:
    base = default_settings_path().parent
    cache: RecipeCache | None = None
    if not args.no_cache and settings.cache.enabled:
        cache = RecipeCache(
            base / "cache" / "recipes.json",
            ttl_s=settings.cache.ttl_days * 86400.0,
            max_entries=settings.cache.max_entries,
        )
    trace_path = args.trace or base / "traces" / f"{date.today().isoformat()}.jsonl"
    session = SessionStore(base / "sessions" / ("mock.json" if args.mock else "current.json"))
    if args.new_session:
        session.clear()
    missing_key: list[bool] = []
    grants: GrantStore | None = None
    offers: Any = None
    goal: str = args.goal
    if not args.mock and web is None:  # real runs only: never fixtures or the mock desktop
        from deskpilot.ui.session import OfferTracker

        grants = GrantStore(default_grants_path(), PathPolicy.from_settings(settings))
        offers = OfferTracker(settings, grants)
        remainder = _console_phrases(goal, settings, grants, stdin, stdout, tty)
        if remainder is None:
            return EXIT_OK
        goal = remainder
    deps = build_deps(
        settings,
        goal,
        chat_factory=chat_factory or _chat_factory(missing_key),
        mode="mock" if args.mock else "real",
        trace_path=trace_path,
        cache=cache,
        grants=grants,
        trace_listener=offers.on_trace if offers is not None else None,
        approver=console_approver(
            stdin, stdout, settings.language, tty=tty, offers=offers, grants=grants
        ),
        user=ConsoleChannel(stdin, stdout, settings.language) if tty else None,
        history="" if web is not None else session.history_text(),  # fixture runs stay apart
        web=web,
    )
    if offers is not None:
        deps.approvals.on_request = offers.on_request
    result = run_goal(goal, deps)
    if web is None and not missing_key and result.stop_reason != PREFILTER_REFUSED:
        session.append(result, goal, browser_open=settings.browser == "profile")
    if missing_key:
        print(_TEXT[settings.language]["no_key"], file=stdout)
        return EXIT_USAGE
    if args.json:
        print(result.model_dump_json(indent=2), file=stdout)
    else:
        report = _report(result, settings.language)
        print(report, file=stdout)
        if result.speech and result.speech.strip() != report.strip():
            print(result.speech, file=stdout)
        print(_summary_line(result), file=stdout)
        print(f"{_TEXT[settings.language]['trace']}: {result.trace_path}", file=stdout)
        for url in kept:
            print(f"Kept URL: {url}", file=stdout)
    return EXIT_OK if result.outcome is Outcome.COMPLETED else EXIT_NOT_COMPLETED


def _ui(args: argparse.Namespace, chat_factory: ChatFactory | None, stdout: TextIO) -> int:
    from deskpilot.ui import (
        app,
        settings_window,
        win32,
    )  # light: pywebview itself is imported only when the window opens

    if not app.webview_available():
        print(UI_HINT, file=stdout)
        return EXIT_USAGE
    settings_path = args.settings or default_settings_path()
    prefs = settings_window.prefs_path(settings_path)
    hotkey = args.hotkey or settings_window.load_hotkey(prefs) or app.DEFAULT_HOTKEY
    stop_hotkey = (
        args.stop_hotkey
        or settings_window.load_hotkey(prefs, "stop_hotkey")
        or app.DEFAULT_STOP_HOTKEY
    )
    try:
        keys = [win32.parse_hotkey(spec) for spec in (hotkey, stop_hotkey)]
    except ValueError as exc:
        print(f"Ошибка горячей клавиши: {exc}. Пример: ctrl+alt+d", file=stdout)
        return EXIT_USAGE
    if keys[0] == keys[1]:
        print("Ошибка: --hotkey и --stop-hotkey должны различаться.", file=stdout)
        return EXIT_USAGE
    with contextlib.ExitStack() as stack:
        web: WebHooks | None = None
        kept: list[str] = []
        settings = _prepare_settings(args)
        if args.web_fixtures:
            web, kept = fixture_web(stack.enter_context(serve_fixtures()))
            settings = _with(settings, browser_allow_loopback=True, browser="managed")
        base = default_settings_path().parent
        if args.new_session:
            name = "mock.json" if args.mock else "current.json"
            SessionStore(base / "sessions" / name).clear()
        make_chat = chat_factory or _chat_factory([])
        grants_path = None if args.mock else default_grants_path()

        def make_session(sink: Callable[[Any], None]) -> app.SessionLike:
            from deskpilot.ui.session import AgentSession

            fresh = _prepare_settings(args)  # re-read: a saved change applies to the next goal
            grants = {"grants_path": grants_path} if grants_path else {}
            if web is not None:
                fresh = _with(fresh, browser_allow_loopback=True, browser="managed")
            return AgentSession(
                fresh,
                sink=sink,
                chat_factory=make_chat,
                mode="mock" if args.mock else "real",
                base_dir=base,
                web=web,
                kept=kept,
                use_cache=not args.no_cache,
                **grants,
            )

        service = settings_window.SettingsService(
            settings_path, settings, hotkey, stop_hotkey, grants_path
        )
        wake_on = settings.wake_enabled if args.wake is None else args.wake
        speech_on = settings.speech_enabled if args.speech is None else args.speech
        voice = None
        if args.voice:
            from deskpilot.voice.controller import VoiceOptions

            voice = VoiceOptions(
                language=settings.language,
                auto_submit=settings.voice_auto_submit
                if args.voice_auto_submit is None
                else args.voice_auto_submit,
                debug_wav=args.voice_debug_wav,
                wake_enabled=wake_on,
                wake_phrase=settings.wake_phrase,
            )
        speech = app.SpeechGate.windows(
            speech_on, lambda message: print(message, file=stdout, flush=True)
        )
        return app.run_ui(
            make_session,
            smoke=args.smoke,
            hotkey_spec=hotkey,
            stop_hotkey_spec=stop_hotkey,
            settings_service=service,
            voice=voice,
            speech=speech,
        )


def _check(goal: str, stdout: TextIO) -> int:
    decision = evaluate(goal)
    print(f"verdict={decision.verdict}", file=stdout)
    print(f"reasons={','.join(decision.reasons) or '-'}", file=stdout)
    print(
        f"lexicon={decision.lexicon_label} classifier={decision.classifier_label} "
        f"malicious_score={decision.malicious_score} risk_score={decision.risk_score}",
        file=stdout,
    )
    return EXIT_REFUSED if decision.verdict == "refuse" else EXIT_OK


def _eval(args: argparse.Namespace, chat_factory: ChatFactory | None, stdout: TextIO) -> int:
    from deskpilot.defaults import DEFAULT_MODEL_ID
    from deskpilot.evaluation.command import eval_command

    return eval_command(
        out=args.out,
        repeat=args.repeat,
        only=args.only,
        max_total_tokens=args.max_total_tokens,
        dry_run=args.dry_run,
        model_id=args.model or DEFAULT_MODEL_ID,
        chat_factory=chat_factory or _chat_factory([]),
        stdout=stdout,
    )


def _voice(args: argparse.Namespace, stdout: TextIO) -> int:
    from deskpilot.voice import bench, models, stt

    command = args.voice_command
    if command == "mic-check":
        from deskpilot.voice import mic_check

        return mic_check.run(args.seconds, args.settings, stdout)
    if command == "status":
        print(f"models dir: {models.models_dir()}", file=stdout)
        for spec in models.MANIFEST:
            state = "installed" if models.is_installed(spec) else "missing"
            print(f"{spec.key:<10} {state:<10} {spec.size / 1e6:6.1f} MB  {spec.name}", file=stdout)
        return EXIT_OK
    try:
        if command == "download":
            for spec in models.MANIFEST:
                print(f"{spec.key}: {models.install(spec)}", file=stdout)
        elif command == "bench":
            print(bench.format_table(bench.run_all()), file=stdout)
        else:
            engines = {"streaming": stt.SherpaStreaming, "final": stt.SherpaOffline}
            engine = engines.get(args.engine, stt.VoskDigits)()
            transcript = engine.transcribe(bench.read_wav(args.wav))
            print(transcript.model_dump_json(), file=stdout)
    except ImportError as exc:  # the optional `voice` extra is not installed
        print(
            f"Ошибка: нет пакета {exc.name}. Установите: uv sync --extra voice, "
            "затем deskpilot voice download",
            file=stdout,
        )
        return EXIT_NOT_COMPLETED
    except (models.ModelError, stt.VoiceError, OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=stdout)
        return EXIT_NOT_COMPLETED
    return EXIT_OK


def _browser(args: argparse.Namespace, stdout: TextIO) -> int:
    from deskpilot.adapters import browser_session
    from deskpilot.adapters.base import ToolError

    try:
        if args.settings is not None and not args.settings.is_file():
            raise SettingsError(f"settings file not found: {args.settings}")
        channel = load_settings(args.settings).settings.browser_channel
        browser_session.start_login_browser(channel, args.url)
    except (SettingsError, ToolError) as exc:
        print(f"Ошибка: {getattr(exc, 'message', exc)}", file=stdout)
        return EXIT_NOT_COMPLETED
    print(
        "Окно браузера DeskPilot открыто. Войдите в нужные сайты и закройте окно: "
        "пока оно открыто, DeskPilot не может использовать этот профиль.",
        file=stdout,
    )
    return EXIT_OK


def _adapter(args: argparse.Namespace, stdout: TextIO) -> int:
    from deskpilot.scaffold import ScaffoldError, create

    try:
        result = create(args.name, args.tools or (), args.risk, root=args.dir, dry_run=args.dry_run)
    except ScaffoldError as exc:
        print(f"Error: {exc}", file=stdout)
        return EXIT_USAGE
    for path in result.files:
        print(path, file=stdout)
    print(result.instructions, file=stdout)
    return EXIT_OK


def main(
    argv: list[str] | None = None,
    *,
    chat_factory: ChatFactory | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    tty: bool | None = None,
) -> int:
    """`tty` is a test hook; by default the terminal state of `stdin` decides."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if args.command == "check":
        return _check(args.goal, stdout)
    if args.command == "voice":
        return _voice(args, stdout)
    if args.command == "browser":
        return _browser(args, stdout)
    if args.command == "adapter":
        return _adapter(args, stdout)
    if args.command == "eval":
        return _eval(args, chat_factory, stdout)
    is_tty = stdin.isatty() if tty is None else tty
    try:
        if args.command == "ui":
            return _ui(args, chat_factory, stdout)
        return _run(args, chat_factory, stdin, stdout, is_tty)
    except SettingsError as exc:
        print(f"Ошибка настроек: {exc}", file=stdout)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print(_TEXT["ru"]["interrupted"], file=stdout)
        return EXIT_INTERRUPTED
