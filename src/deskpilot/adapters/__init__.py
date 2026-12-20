"""Adapter SDK: tool specs, registry, and the system, files and sysinfo adapters."""

from typing import Any

from deskpilot.adapters.base import (
    ToolContext,
    ToolError,
    ToolOutcome,
    ToolSpec,
    VerifyResult,
)
from deskpilot.adapters.browser import register_browser_tools
from deskpilot.adapters.calculator import register_calculator_tools
from deskpilot.adapters.command import register_command_tools
from deskpilot.adapters.device import register_device_tools
from deskpilot.adapters.files import register_file_tools
from deskpilot.adapters.registry import ConformanceError, ToolRegistry
from deskpilot.adapters.search import register_search_tools
from deskpilot.adapters.sysinfo import register_sysinfo_tools
from deskpilot.adapters.system import register_system_tools
from deskpilot.adapters.user import register_user_tools
from deskpilot.adapters.window import register_window_tools


def register_desktop_tools(registry: ToolRegistry, runtime: Any) -> Any:
    """Register desktop.* (imported on use: the desktop policy imports this package)."""
    from deskpilot.adapters.desktop import register_desktop_tools as register

    return register(registry, runtime)


__all__ = [
    "ConformanceError",
    "ToolContext",
    "ToolError",
    "ToolOutcome",
    "ToolRegistry",
    "ToolSpec",
    "VerifyResult",
    "register_browser_tools",
    "register_calculator_tools",
    "register_command_tools",
    "register_desktop_tools",
    "register_device_tools",
    "register_file_tools",
    "register_search_tools",
    "register_sysinfo_tools",
    "register_system_tools",
    "register_user_tools",
    "register_window_tools",
]
