"""The exception the dispatcher raises for a call it refuses, and how it reads
to the caller; and the one for a plugin that cannot be installed."""

from __future__ import annotations

BAD_INPUT = "BadInput"
NOT_FOUND = "NotFound"
#: a package that is installed and cannot be used on this server
UNAVAILABLE = "Unavailable"


class DispatchError(Exception):
    """A refusal the caller (an assistant) should see as text.

    Rendered as ``[error:<code>] <message>`` plus an optional ``next:`` line.
    An action may raise it, or an error of its host's that reads the same.
    """

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.hint = hint

    def format(self, *, hint_label: str = "next") -> str:
        """Format the refusal and its optional follow-up line with ``hint_label``."""
        text = f"[error:{self.code}] {self.message}"
        if self.hint:
            text += f"\n{hint_label}: {self.hint}"
        return text

    def render(self) -> str:
        """Format the refusal and its optional follow-up line for the caller."""
        return self.format()


class PluginError(RuntimeError):
    """A plugin whose entry point cannot be taken: its name is no package's
    name, or two plugins have one name. That is known without loading it and
    stops the host from starting; the message names the plugin and what is
    wrong. A plugin that cannot be loaded does not raise this: it is found
    when it is first used, and by the check (``Registry.unavailable``)."""
