from deskpilot.ui import protocol
from deskpilot.voice.controller import VoiceController, VoiceOptions


class Host:
    busy = False
    awaiting_answer = False

    def __init__(self):
        self.commands = []
        self.answers = []

    def handle(self, command):
        self.commands.append(command)

    def answer_question(self, text):
        self.answers.append(text)

    def answer_voice(self, approval_id, transcript, confidence):
        self.answers.append(transcript)


def test_ambiguous_correction_requires_submission_in_both_modes():
    for hands_free in (False, True):
        host, events = Host(), []
        controller = VoiceController(host, events.append, VoiceOptions(auto_submit=True))
        if hands_free:
            controller._deliver_hands_free("сверни активный айфон", "джарвис")
        else:
            controller._deliver_goal("сверни активный айфон")
        assert not host.commands
        assert events[-1].text == "сверни активное окно"
        assert not events[-1].submitted


def test_explicit_window_name_and_unchanged_answers():
    host, events = Host(), []
    controller = VoiceController(host, events.append)
    controller._deliver_goal("сверни окно чат джипити")
    assert host.commands == []
    assert events[-1].text == "сверни окно ChatGPT"
    assert not events[-1].submitted
    host.awaiting_answer = True
    controller._deliver_goal("сверни активный айфон")
    controller._deliver_answer("a", "сверни активный айфон", 0.9)
    assert host.answers == ["сверни активный айфон"] * 2


def test_free_form_is_unchanged():
    host, events = Host(), []
    controller = VoiceController(host, events.append)
    text = "напиши сверни активный айфон в блокнот"
    controller._deliver_goal(text)
    assert host.commands == [protocol.SubmitGoal(text=text)]


def test_explicit_window_variant():
    host, events = Host(), []
    controller = VoiceController(host, events.append)
    controller._deliver_goal("сверни активное окошко")
    assert host.commands == [protocol.SubmitGoal(text="сверни активное окно")]


def test_recognizer_window_phrase_requires_review_in_both_modes():
    for hands_free in (False, True):
        host, events = Host(), []
        controller = VoiceController(host, events.append)
        if hands_free:
            controller._deliver_hands_free("раскрой окно чата джипити", "джарвис")
        else:
            controller._deliver_goal("раскрой окно чата джипити")
        assert not host.commands
        assert events[-1].text == "разверни окно ChatGPT"
        assert not events[-1].submitted
