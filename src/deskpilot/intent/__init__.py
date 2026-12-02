"""Learned fallback for near-miss app commands (open, focus, close)."""

from deskpilot.intent.classifier import CLASSES, IntentClassifier, IntentResult, load_default
from deskpilot.intent.rules import APP_FORMS, PLACEHOLDER, AppMention, find_app, guard_reason

__all__ = [
    "APP_FORMS",
    "CLASSES",
    "PLACEHOLDER",
    "AppMention",
    "IntentClassifier",
    "IntentResult",
    "find_app",
    "guard_reason",
    "load_default",
]
