"""Project a shared registry into a single request's visible namespace."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import cache
from typing import Any, Literal

from mcp_dispatch._guide import PATH, References, Skill, _SkillSearch
from mcp_dispatch._package_files import GET_PATH
from mcp_dispatch._skill_files import example_calls, references
from mcp_dispatch._tags import SEARCH, SEARCH_DESCRIPTION, tool_description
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


_SKILL_REF = re.compile(r'["\']skill["\']|\bt\s*=\s*skill\b')


def _normalize_calls(text: str, tools: tuple[str, ...]) -> str:
    if not tools:
        return text
    names = "|".join(map(re.escape, tools))
    pat = re.compile(rf'"(?:\\.|[^"\\])*"|(?<![\w./-])({names})[ \t]+(?=\{{)')
    return pat.sub(lambda m: f"{m.group(1)} " if m.group(1) else m.group(0), text)


class Scope(Registry):
    """Reuse the host's lazy loader and cached embeddings in a private view."""

    _source: Registry

    def __init__(
        self,
        source: Registry,
        visible: Visible,
        *,
        write_batch: Literal["atomic", "independent"] | None = None,
    ) -> None:
        super().__init__(builtin_skills=False, skill_search=source.index.by)
        self._source = source
        self._visible = cache(lambda tool, path: visible(tool, path) is True)
        self._skill_search = _Guides(source)
        self._guide_allowed = self._body
        self._get_allowed = self._allowed_get
        self._seen: set[str] = set()
        self._complete = False
        self.read_tool, self.builtin_skills = source.read_tool, source.builtin_skills
        self.doc_limit, self.help_limit = source.doc_limit, source.help_limit
        self.resolve_alias = source.resolve_alias
        self.availability = self._availability if source.availability else None
        self.write_batch = source.write_batch if write_batch is None else write_batch
        self.tools = {k: v for k, v in source.tools.items() if self._visible(k, "")}
        self.files = source.files._scope(self._file_allowed)
        has_skills = self.builtin_skills is not None or "skill" in source.names()
        self.suggest_skills = self._can_search_skills()
        for key, tool in self.tools.items():
            raw = tool_description(tool, write_batch=self.write_batch)
            desc = self._text(raw)
            hide_skill = (
                key == SEARCH
                and not self.suggest_skills
                and (has_skills or tool.description == SEARCH_DESCRIPTION)
                and _SKILL_REF.search(desc) is not None
            )
            if not desc or hide_skill:
                desc = f"Use {key} for visible operations."
            if desc != tool.description:
                self.tools[key] = replace(tool, description=desc)

    def _can_search_skills(self) -> bool:
        if {SEARCH, self.read_tool} - self.tools.keys():
            return False
        if not (
            self._visible(SEARCH, "skill/search")
            and self._visible(self.read_tool, "skill/get")
        ):
            return False
        if self.builtin_skills is not None:
            return True
        if "skill" not in self._source.names():
            return False
        try:
            pkg = self._source.package("skill")
        except DispatchError:
            return False
        get_act = pkg.actions.get("get")
        if get_act is None or not self._permitted(get_act):
            return False
        if pkg.search is not None:
            return self._permitted(pkg.search)
        all_s = [p.search for p in self._source.packages.values() if p.search]
        cands = [a for a in all_s if "skill" in a.kinds] or [
            a for a in all_s if not a.kinds
        ]
        return bool(cands) and any(self._permitted(a) for a in cands)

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

    def _availability(self) -> Mapping[str, str]:
        if self._source.availability is None:
            return {}
        self._load_all()
        return {
            name: clean
            for name, reason in self._source.availability().items()
            if name in self._packages and (clean := self._text(reason))
        }

    def _reference(self, package: str, name: str) -> bool:
        if package not in self._source.names():
            return True
        try:
            owner = self._source.package(package)
        except DispatchError:
            return False
        targets = [
            t
            for t in ((owner.search,) if name == SEARCH else ())
            + (owner.actions.get(name),)
            if t is not None
        ]
        if targets:
            return all(self._permitted(t) for t in targets)
        return (
            any(self._permitted(a) for a in owner.actions.values())
            or (owner.search is not None and self._permitted(owner.search))
            or bool(self.files.names(package))
        )

    def _text(self, text: str) -> str:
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
        default = (
            param.default
            if param.required or self._text(json.dumps(param.default))
            else "<hidden>"
        )
        return _Parameter(
            param.name,
            param.adapter,
            default,
            self._text(param.text),
            param.typed,
            param.raw_default,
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
        def op(a: Action) -> Action:
            return replace(
                a,
                doc=self._doc(a.doc),
                params=tuple(self._parameter(p) for p in a.params),
            )

        actions = {k: op(a) for k, a in package.actions.items() if self._permitted(a)}
        search = package.search
        selected = op(search) if search and self._permitted(search) else None
        return replace(
            package, doc=self._doc(package.doc), actions=actions, search=selected
        )

    def _include(self, package: Package) -> None:
        if package.name in self._seen:
            return
        view = self._project(package)
        self._seen.add(package.name)
        if view.actions or view.search:
            self._packages[package.name] = view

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
        if not self._visible(self.read_tool, "skill/get") or not self._usable(
            skill.uses, skill._references
        ):
            return False
        return all(
            self._text(s) == s for s in (skill.title, skill.summary, *skill.answers)
        )

    def _body(self, text: str) -> bool:
        """Check the exact text served in case a file changed after registration."""
        tools = tuple(self._source.tools)
        normalized = _normalize_calls(text, tools)
        try:
            uses, links = references(normalized, tools)
            calls = list(example_calls(normalized, tools))
        except ValueError:
            return False
        for _, item in calls:
            path, target = item.get("path"), item.get("id")
            if (
                isinstance(path, str)
                and path.strip() == GET_PATH
                and isinstance(target, str)
                and "/" in target
            ):
                if not self._file_allowed(target):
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

    def _allowed_get(self, kind: str) -> bool:
        pkg = self._packages.get(kind)
        act = pkg.actions.get("get") if pkg is not None else None
        return act is not None and act.tool == self.read_tool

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
