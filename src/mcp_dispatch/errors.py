"""The exception the dispatcher raises for a call it refuses, and how it reads
to the caller; and the one for a plugin that cannot be installed."""

from __future__ import annotations

BAD_INPUT = "BadInput"
NOT_FOUND = "NotFound"
#: a package that is installed and cannot be used on this server
UNAVAILABLE = "Unavailable"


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
        """Format the refusal and its optional hint for the caller."""
        text = f"[error:{self.code}] {self.message}"
        if self.hint:
            text += f"\nhint: {self.hint}"
        return text


class PluginError(RuntimeError):
    """A plugin whose entry point cannot be taken: its name is no package's
    name, or two plugins have one name. That is known without loading it and
    stops the host from starting; the message names the plugin and what is
    wrong. A plugin that cannot be loaded does not raise this: it is found
    when it is first used, and by the check (``Registry.unavailable``)."""
