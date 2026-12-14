"""What a plugin author imports: the tag, the parent class, the tools' names.

A plugin is a class deriving from :class:`Plugin`. A method is published, as an
action, only if it carries :func:`action`; every other method is internal. An
action is ``def name(self, call, *, <typed parameters>) -> str``, where
``call`` is whatever the host hands to every call (its connection, who is
calling). One method may carry :func:`searches` instead: the package's part of
the search.

The tools are the host's: it hands the registry a list of :class:`Tool` and a
tag names one of them. :func:`standard_tools` is the set to use unless there
is a reason not to. The ``search`` tool is the dispatcher's own and is always
there.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from mcp_dispatch._guide import Registry

# The names of the standard tools, for a tag: @action(GET).
GET = "get"
CREATE = "create"
DESTROY = "destroy"
SHARE = "share"
#: the one tool the dispatcher brings itself; a method takes part in it
#: through @searches, never through @action
SEARCH = "search"

TAG_ATTR = "__dispatch_tag__"

F = TypeVar("F", bound=Callable[..., Any])


@dataclass(frozen=True)
class Tool:
    """One tool of a host: the name a tag uses, and what a client is told.

    ``description`` is read by an assistant before it acts. ``writes`` says
    whether the tool's actions change anything (the host opens its transaction
    accordingly, and a client is told the tool is read-only when it is not
    set). ``destructive`` marks what cannot be undone: a client may ask the
    person before it calls such a tool.
    """

    name: str
    description: str
    writes: bool = True
    destructive: bool = False


_FORM = (
    ' The call is one JSON object: "path" is "<package>/<action>" and every other'
    " key is an argument of that action. End the path with `?` for help, which"
    ' runs nothing: "?" lists what is installed, "<package>/?" the actions of a'
    ' package, "<package>/<action>?" the arguments of one. Several calls at once:'
    ' {"calls": [{...}, {...}]}; each runs on its own and all are answered'
    " together."
)

#: what a client is told about each standard tool unless the host says it
#: in its own words
STANDARD_DESCRIPTIONS = {
    GET: "Read: look something up, list, ask for help. Changes nothing." + _FORM,
    CREATE: "Write something new, or a new version of something." + _FORM,
    DESTROY: "Remove something for good. This cannot be undone: do it only when"
    " the person asked for it." + _FORM,
    SHARE: "Give a person access to something, change that access or take it away."
    " What they have read cannot be taken back: do it only when the person asked"
    " for it." + _FORM,
}

SEARCH_DESCRIPTION = (
    "Search everything installed here. Changes nothing. The call is one JSON"
    " object: `q` is what to look for, in plain words, and `t` narrows it to one"
    ' kind, e.g. {"q": "share a hub", "t": "skill"} for the how-to guides. Without'
    ' `t` every package answers. {"path": "search?"} shows every argument and'
    ' runs nothing. Several searches at once: {"calls": [{...}, {...}]}; each'
    " runs on its own and all are answered together."
)


def standard_tools(descriptions: Mapping[str, str] | None = None) -> tuple[Tool, ...]:
    """The standard set: ``get`` reads, ``create`` writes, ``destroy`` removes,
    ``share`` gives access. One tool per kind of change, so that a client's
    permission per tool is a switch per risk. ``descriptions`` replaces what a
    client is told about a tool, by its name."""
    texts = {**STANDARD_DESCRIPTIONS, **(descriptions or {})}
    unknown = sorted(set(texts) - set(STANDARD_DESCRIPTIONS))
    if unknown:
        raise ValueError(f"not a standard tool: {', '.join(unknown)}")
    return (
        Tool(GET, texts[GET], writes=False),
        Tool(CREATE, texts[CREATE]),
        Tool(DESTROY, texts[DESTROY], destructive=True),
        # a share loses nothing, but it cannot be undone either
        Tool(SHARE, texts[SHARE], destructive=True),
    )


@dataclass(frozen=True)
class Tag:
    tool: str
    kinds: tuple[str, ...]
    search: bool = False  # the package's part of the one search, not a path


def action(tool: str, kinds: Sequence[str] = ()) -> Callable[[F], F]:
    """Publish a method as an action of its plugin.

    ``tool`` names the tool the action is called through, one of the host's
    (GET, CREATE, DESTROY or SHARE in the standard set). A host that has no
    tool of that name refuses the plugin when it starts. ``kinds`` names the
    kinds of thing the action works on, as strings; empty means any.
    """
    if not isinstance(tool, str) or not tool:
        raise TypeError("@action takes the name of a tool, e.g. @action(GET)")
    if tool == SEARCH:
        raise ValueError(
            "the search tool takes no action: tag the method @searches(kinds=[...])"
        )
    if isinstance(kinds, str):
        raise TypeError("kinds is a list of kind names, not one string")

    def tag(fn: F) -> F:
        setattr(fn, TAG_ATTR, Tag(tool, tuple(kinds)))
        return fn

    return tag


def searches(kinds: Sequence[str] = ()) -> Callable[[F], F]:
    """Make a method its package's part of the one search (the ``search`` tool).

    ``kinds`` names the kinds it finds: a search with ``t`` set to one of them
    comes here. Empty means every kind no other package names. The method is
    not an action of its own: there is one way to search. It takes ``q`` and
    whatever else it offers; ``t`` reaches it only if it has that argument.
    """
    if isinstance(kinds, str):
        raise TypeError("kinds is a list of kind names, not one string")

    def tag(fn: F) -> F:
        setattr(fn, TAG_ATTR, Tag(SEARCH, tuple(kinds), search=True))
        return fn

    return tag


class Plugin:
    """Parent of every plugin: a namespace for a package's actions.

    One instance is made when the host starts and serves every caller, so it
    holds nothing about any call. ``registry`` is the registry it was
    registered with. Skills are markdown files in ``skills/`` beside the
    module that defines the class.

    An action is a tagged method of the class, ``def name(self, call, *,
    ...)``, or a tagged function of a module the class names in ``modules``,
    ``def name(call, *, ...)``. The tag marks a function and changes nothing
    else: a test calls it as the dispatcher does. Only functions a module
    defines itself are taken, not those it imports.
    """

    registry: Registry
    #: the modules whose tagged functions are this package's actions
    modules: Sequence[ModuleType] = ()

    @classmethod
    def skills_dir(cls) -> Path | None:
        """Return the directory of skill files beside the plugin, if present."""
        try:
            found = Path(inspect.getfile(cls)).parent / "skills"
        except (TypeError, OSError):
            return None  # a class that no file defines has no skills beside it
        return found if found.is_dir() else None
