"""Developer tool: generates an adapter skeleton and its tests (`deskpilot adapter new`).

Never exposed to the model. A generated adapter stays inactive until a person registers it.
"""

from deskpilot.scaffold.generator import ScaffoldError, ScaffoldResult, create

__all__ = ["ScaffoldError", "ScaffoldResult", "create"]
