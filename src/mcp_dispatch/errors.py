"""The exception the dispatcher raises for a call it refuses, and how it reads
to the caller; and the one for a plugin that cannot be loaded."""

from __future__ import annotations

BAD_INPUT = "BadInput"
NOT_FOUND = "NotFound"


class DispatchError(Exception):
    """A refusal the caller (an assistant) should see as text.

    Rendered as ``[error:<code>] <message>`` plus an optional ``hint:`` line.
    An action may raise it, or an error of its host's that reads the same.
    """

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.hint = hint

    def render(self) -> str:
        text = f"[error:{self.code}] {self.message}"
        if self.hint:
            text += f"\nhint: {self.hint}"
        return text


class PluginError(RuntimeError):
    """A plugin that cannot be loaded. It stops the host from starting; the
    message names the plugin and what is wrong with it."""
