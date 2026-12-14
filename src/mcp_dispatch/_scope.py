"""Project a shared registry into a single request's visible namespace."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import cache

from mcp_dispatch._guide import Skill, _SkillSearch
from mcp_dispatch._tags import SEARCH
from mcp_dispatch.docs import Doc
from mcp_dispatch.errors import UNAVAILABLE, DispatchError
from mcp_dispatch.registry import Action, Package, Registry

type Visible = Callable[[str, str], bool]

_PATH = re.compile(r"(?<![\w/])([a-z][a-z0-9_-]*)/([a-z][a-z0-9_-]*)")


class _Guides(_SkillSearch):
    """Reuse the host's vectors while ranking and limiting only permitted hits."""

    def __init__(self, source: Registry) -> None:
        super().__init__(source.index)
        self._source = source

    def keep(self, guides: Iterable[Skill]) -> dict[tuple[str, str], Skill]:
        self._source._skill_search.keep(self._source.skills.values())
        return {(s.package, s.name): s for s in guides}


class Scope(Registry):
    """Reuse the host's lazy loader and cached embeddings in a private view."""

    _source: Registry

    def __init__(self, source: Registry, visible: Visible) -> None:
        super().__init__(builtin_skills=False, skill_search=source.index.by)
        self._source = source
        self._visible = cache(lambda tool, path: visible(tool, path) is True)
        self._skill_search = _Guides(source)
        self._seen: set[str] = set()
        self._complete = False
        self.read_tool = source.read_tool
        self.builtin_skills = source.builtin_skills
        self.doc_limit = source.doc_limit
        self.tools = {k: v for k, v in source.tools.items() if self._visible(k, "")}
        for key, tool in self.tools.items():
            description = self._text(tool.description)
            if not description:
                self.tools[key] = replace(
                    tool, description=f"Use {key} for visible operations."
                )

    def _permitted(self, action: Action) -> bool:
        path = f"{action.package}/{SEARCH}" if action.search else action.path
        return action.tool in self.tools and self._visible(action.tool, path)

    def _reference(self, package: str, name: str) -> bool:
        if package not in self._source.names():
            return True
        try:
            owner = self._source.package(package)
        except DispatchError:
            return False
        target = owner.search if name == SEARCH else owner.actions.get(name)
        return target is not None and self._permitted(target)

    def _text(self, text: str) -> str:
        # A partial example can suggest a different operation. Omit the field.
        return (
            text
            if all(self._reference(*m.groups()) for m in _PATH.finditer(text))
            else ""
        )

    def _doc(self, doc: Doc) -> Doc:
        return replace(
            doc,
            summary=self._text(doc.summary),
            body=self._text(doc.body),
            returns=self._text(doc.returns),
            example=self._text(doc.example),
        )

    def _project(self, package: Package) -> Package:
        def operation(action: Action) -> Action:
            params = tuple(replace(p, text=self._text(p.text)) for p in action.params)
            return replace(action, doc=self._doc(action.doc), params=params)

        actions = {
            k: operation(a) for k, a in package.actions.items() if self._permitted(a)
        }
        search = package.search
        selected = operation(search) if search and self._permitted(search) else None
        return replace(
            package,
            doc=self._doc(package.doc),
            actions=actions,
            search=selected,
        )

    def _include(self, package: Package) -> None:
        if package.name in self._seen:
            return
        view = self._project(package)
        self._seen.add(package.name)
        if view.actions or view.search:
            self._packages[package.name] = view

    def _show_guide(self, skill: Skill) -> bool:
        if self.read_tool not in self.tools:
            return False
        if not self._visible(self.read_tool, f"{skill.package}/{skill.name}"):
            return False
        if not self._visible(self.read_tool, "skill/get"):
            return False
        for path in skill.uses:
            if path == SEARCH:
                if SEARCH not in self.tools:
                    return False
            elif not self._reference(*path.split("/", 1)):
                return False
        return all(
            self._text(s) == s for s in (skill.title, skill.summary, *skill.answers)
        )

    def _load_all(self) -> None:
        if self._complete:
            return
        for package in self._source.packages.values():
            self._include(package)
        self._skills = {
            k: s for k, s in self._source.skills.items() if self._show_guide(s)
        }
        self._complete = True

    def package(self, name: str) -> Package:
        if name not in self._seen and name in self._source.names():
            try:
                package = self._source.package(name)
            except DispatchError as exc:
                if exc.code == UNAVAILABLE and self._visible(
                    self.read_tool, name + "/"
                ):
                    raise
            else:
                self._include(package)
        return super().package(name)

    def names(self) -> list[str]:
        """A plugin may ask for names before the first full listing."""
        self._load_all()
        return super().names()


scoped = Scope
