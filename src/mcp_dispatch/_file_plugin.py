"""Optional package-file reader and provider for the host's one search."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field, field_validator

from mcp_dispatch import calltext
from mcp_dispatch._package_files import GET_PATH, KIND, FileDirectory
from mcp_dispatch._tags import action, searches
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, UNAVAILABLE, DispatchError
from mcp_dispatch.registry import Plugin, Registry


@dataclass(frozen=True)
class PackageFileHit:
    """One current passage, with the SHA-256 of the entire source file."""

    name: str
    sha256: str
    excerpt: str


class _Find(Protocol):
    def __call__(
        self, call: Any, *, q: str, names: frozenset[str], limit: int
    ) -> Sequence[PackageFileHit]: ...


_GET_DOC = """List files supplied by installed packages. Read one file by its exact listed name.

Args:
    id: Omit to list all files. Use a package, e.g. "almanac", to list its
        files, or a full name from the list to read the original text.

Returns:
    Names marked directory or indexed, or the requested UTF-8 text.

Example:
    {read} {{"path": "package-file/get"}}
"""


class _Query(BaseModel):
    q: str = Field(description="A question or keywords.", examples=["solstice"])
    t: str | None = Field(
        None, description="Use package-file for files alone.", examples=[KIND]
    )
    package: str | None = Field(
        None, description="Restrict to one package.", examples=["almanac"]
    )
    limit: int = Field(5, gt=0, description="Maximum number of files.", examples=[5])

    @field_validator("limit", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Input should be a valid integer")
        return value


_SEARCH_DOC = """Find passages in indexed package files.

Returns:
    Matching passages and calls to read the originals.

Example:
    search {"q": "solstice", "t": "package-file"}
"""


def _get(files: FileDirectory, name: str | None, read: str) -> str:
    try:
        if name is not None and "/" in name:
            return files.read_text(name)
        names = files.names(name)
    except UnicodeDecodeError:
        raise DispatchError(BAD_INPUT, "Choose a UTF-8 text file.") from None
    except ValueError:
        msg = "Use a package or its exact listed package/filename."
        raise DispatchError(BAD_INPUT, msg) from None
    except FileNotFoundError:
        names = ()
    except OSError:
        msg = "Cannot read this package file. Check the installation."
        raise DispatchError(UNAVAILABLE, msg) from None
    if not names and name is not None:
        hint = calltext.render(read, {"path": GET_PATH})
        raise DispatchError(NOT_FOUND, "No such package file.", hint=hint)
    lines = [f"{k} [{'indexed' if files._indexed(k) else 'directory'}]" for k in names]
    return "\n".join(lines) or "No package files are available."


def _matches(
    files: FileDirectory,
    rows: Sequence[PackageFileHit],
    names: frozenset[str],
    limit: int,
    read: str,
) -> str:
    lines: dict[str, str] = {}
    for hit in rows:
        if hit.name not in names or hit.name in lines:
            continue
        try:
            data = files.read_bytes(hit.name)
        except FileNotFoundError:
            continue
        if hashlib.sha256(data).hexdigest() != hit.sha256:
            continue
        next_call = calltext.render(read, {"path": GET_PATH, "id": hit.name})
        lines[hit.name] = f"package-file {hit.name}\n{hit.excerpt}\nnext: {next_call}"
        if len(lines) == limit:
            break
    text = "\n\n".join(lines.values()) or "No matching package files."
    if getattr(rows, "degraded", False):
        text += "\nPackage file search used words only. Meaning search is incomplete."
    return text


def _provider(read: str, find: _Find) -> Callable[..., str]:
    @searches(kinds=[KIND])
    def search(self: Plugin, call: Any, request: _Query) -> str:
        q, limit = request.q, request.limit
        if not q.strip():
            raise DispatchError(BAD_INPUT, "Use a nonblank question.")
        files = self.registry.files
        try:
            names = frozenset(
                n for n in files.names(request.package) if files._indexed(n)
            )
        except ValueError:
            raise DispatchError(BAD_INPUT, "Use a registered package name.") from None
        try:
            rows = find(call, q=q, names=names, limit=limit) if names else ()
            return _matches(files, rows, names, limit, read)
        except Exception:
            if request.t is not None:
                msg = "Package file search is unavailable."
                raise DispatchError(UNAVAILABLE, msg) from None
            return "Package file search is unavailable. Results are incomplete."

    search.__doc__ = _SEARCH_DOC
    return search


def _steps(registry: Registry) -> str:
    read, names = registry.read_tool, registry.files.names()
    if not names:
        return calltext.render(read, {"path": GET_PATH})
    owner = names[0].partition("/")[0]
    steps = [calltext.render(read, {"path": GET_PATH, "id": owner})]
    for name in names:
        if name.startswith(owner + "/"):
            try:
                registry.files.read_text(name)
            except (UnicodeError, OSError):
                continue
            steps.append(calltext.render(read, {"path": GET_PATH, "id": name}))
            break
    if registry.package(KIND).search is not None:
        sel = next((n for n in names if registry.files._indexed(n)), None)
        if sel:
            pkg = sel.partition("/")[0]
            steps.extend(
                [
                    "Search by topic, or narrow it to one package.",
                    calltext.render("search", {"q": "<words>"}),
                    calltext.render(
                        "search", {"q": "<words>", "t": KIND, "package": pkg}
                    ),
                ]
            )
    return "\n".join(steps)


def package_file_plugin(read: str, *, find: _Find | None = None) -> type[Plugin]:
    """Register as package-file on the host's reading tool. Supply find only
    when the host can search its published records within the supplied names.
    """

    class Reader(Plugin):
        """Read original files supplied by installed packages."""

        _file_tool = read
        _guide_steps = staticmethod(_steps)

        @classmethod
        def skills_dir(cls) -> Path:
            return Path(__file__).with_name("file_guides")

        @action(read)
        def get(self, call: Any, *, id: str | None = None) -> str:
            return _get(self.registry.files, id, read)

        if find is not None:
            search = _provider(read, find)

    Reader.get.__doc__ = _GET_DOC.format(read=read)
    return Reader
