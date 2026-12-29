"""Project a shared registry into a single request's visible namespace."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import cache
from typing import Any

from mcp_dispatch import calltext
from mcp_dispatch._guide import PATH, References, Skill, _SkillSearch
from mcp_dispatch._package_files import GET_PATH
from mcp_dispatch._skill_files import references
from mcp_dispatch._tags import SEARCH
from mcp_dispatch.docs import Doc
from mcp_dispatch.errors import UNAVAILABLE, DispatchError
from mcp_dispatch.registry import Action, Bound, Package, Param, Registry

type Visible = Callable[[str, str], bool]


class _Guides(_SkillSearch):
    """Reuse the host's vectors while ranking and limiting only permitted hits."""

    def __init__(self, source: Registry) -> None:
        super().__init__(source.index)
        self._source = source

    def keep(self, guides: Iterable[Skill]) -> dict[tuple[str, str], Skill]:
        self._source._skill_search.keep(self._source.skills.values())
        return {(s.package, s.name): s for s in guides}


@dataclass(frozen=True, kw_only=True)
class _Parameter(Param):
    """Keep the original validator, including any restricted literal choices."""

    show: Callable[[str], str]

    def type_text(self) -> str:
        return self.show(super().type_text()) or "value"


class Scope(Registry):
    """Reuse the host's lazy loader and cached embeddings in a private view."""

    _source: Registry

    def __init__(self, source: Registry, visible: Visible) -> None:
        super().__init__(builtin_skills=False, skill_search=source.index.by)
        self._source = source
        self._visible = cache(lambda tool, path: visible(tool, path) is True)
        self._skill_search = _Guides(source)
        self._guide_allowed = self._body
        self._seen: set[str] = set()
        self._complete = False
        self.read_tool = source.read_tool
        self.builtin_skills = source.builtin_skills
        self.doc_limit = source.doc_limit
        self.resolve_alias = source.resolve_alias
        self.availability = source.availability
        self.help_limit = source.help_limit
        self.tools = {k: v for k, v in source.tools.items() if self._visible(k, "")}
        self.files = source.files._scope(self._file_allowed)
        self.suggest_skills = (
            self.builtin_skills is not None
            and SEARCH in self.tools
            and self.read_tool in self.tools
            and self._visible(SEARCH, "skill/search")
            and self._visible(self.read_tool, "skill/get")
        )
        for key, tool in self.tools.items():
            description = self._text(tool.description)
            if not description or (
                key == SEARCH and not self.suggest_skills and '"skill"' in description
            ):
                self.tools[key] = replace(
                    tool, description=f"Use {key} for visible operations."
                )

    def _file_allowed(self, name: str) -> bool:
        owner, _, relative = name.partition("/")
        return (
            self.read_tool in self.tools
            and self._visible(self.read_tool, GET_PATH)
            and self._visible(self.read_tool, f"{owner}/files/{relative}")
        )

    def _permitted(self, action: Action) -> bool:
        if action.search and getattr(action.owner, "_file_tool", None) is not None:
            if self.read_tool not in self.tools or not self._visible(
                self.read_tool, GET_PATH
            ):
                return False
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
        return target is None or self._permitted(target)

    def _text(self, text: str) -> str:
        # A partial example can suggest a different operation. Omit the field.
        return (
            text
            if all(self._reference(*m.groups()) for m in PATH.finditer(text))
            else ""
        )

    def _doc(self, doc: Doc) -> Doc:
        return replace(
            doc,
            summary=self._text(doc.summary),
            body=self._text(doc.body),
            args={name: self._text(text) for name, text in doc.args.items()},
            returns=self._text(doc.returns),
            example=self._text(doc.example),
        )

    def _parameter(self, param: Param) -> Param:
        default = param.default
        if not param.required and not self._text(json.dumps(default)):
            default = "<hidden>"
        return _Parameter(
            param.name,
            param.adapter,
            default,
            self._text(param.text),
            param.typed,
            show=self._text,
        )

    def bind(self, action: Action, args: Mapping[str, Any]) -> Bound:
        """Pydantic validation messages may repeat a hidden literal."""
        try:
            return super().bind(action, args)
        except DispatchError as exc:
            if self._text(exc.message):
                raise
            raise DispatchError(
                exc.code, f"Check the arguments to {action.path}.", hint=exc.hint
            ) from None

    def _project(self, package: Package) -> Package:
        def operation(action: Action) -> Action:
            params = tuple(self._parameter(p) for p in action.params)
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
            get_action = view.actions.get("get")
            if get_action is not None and get_action.tool == self.read_tool:
                routes = self._source._routes
                self._routes.add(
                    package.name,
                    [k for k, v in routes.codes.items() if v == package.name],
                    [k for k, v in routes.schemes.items() if v == package.name],
                )

    def _guide_visible(self, skill: Skill) -> bool:
        if not self._visible(self.read_tool, f"{skill.package}/{skill.name}"):
            return False
        owner = self._source._packages.get(skill.package)
        if owner is not None and skill.name in owner.actions:
            return self._visible(self.read_tool, f"{skill.package}/skills/{skill.name}")
        return True

    def _show_guide(self, skill: Skill) -> bool:
        if self.read_tool not in self.tools or not self._guide_visible(skill):
            return False
        if not self._visible(self.read_tool, "skill/get"):
            return False
        if not self._usable(skill.uses, skill._references):
            return False
        return all(
            self._text(s) == s for s in (skill.title, skill.summary, *skill.answers)
        )

    def _body(self, text: str) -> bool:
        """Check the exact text served in case a file changed after registration."""
        try:
            uses, links = references(text, tuple(self._source.tools))
            calls = list(calltext.find(text, tuple(self._source.tools)))
        except ValueError:
            return False
        for c in calls:
            t = c.arguments.get("id") if c.arguments.get("path") == GET_PATH else None
            if isinstance(t, str) and "/" in t and not self._file_allowed(t):
                return False
        return self._usable(uses, links)

    def _usable(self, uses: tuple[str, ...], links: References) -> bool:
        if SEARCH in uses and SEARCH not in self.tools:
            return False
        if not all(self._text(p) == p for p in uses) or not all(
            self._reference(*p) for p in links.paths
        ):
            return False
        if not all(self._searchable(k) for k in links.kinds):
            return False
        return all(
            self._guide_visible(g)
            for n in links.guides
            if (g := self._source.skills.get(n))
        )

    def _searchable(self, kind: str) -> bool:
        all_s = [p.search for p in self._source.packages.values() if p.search]
        cands = [a for a in all_s if kind in a.kinds] or [
            a for a in all_s if not a.kinds
        ]
        return not cands or any(self._permitted(a) for a in cands)

    def route_get(
        self,
        item: Mapping[str, Any],
        *,
        resolve: Callable[[str], str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Route unqualified ids only to packages whose get action is visible."""
        fb = resolve or self.resolve_alias

        def scoped_resolve(handle: str) -> str | None:
            k = fb(handle) if fb is not None else None
            p = self._packages.get(k) if k is not None else None
            return k if p is not None and "get" in p.actions else None

        if "path" not in item and "id" in item:
            self._load_all()
        return self._routes.route(item, scoped_resolve, read_tool=self.read_tool)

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
