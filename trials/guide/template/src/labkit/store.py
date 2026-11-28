"""Where the lab's data is kept: one JSON file, a table per name.

store.table("freezers")            a dict, kept between calls
store.save()                       write it to the file
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, file: Path) -> None:
        self.file = file
        self.lock = threading.Lock()
        self.data: dict[str, dict[str, Any]] = (
            json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
        )

    def table(self, name: str) -> dict[str, Any]:
        return self.data.setdefault(name, {})

    def save(self) -> None:
        with self.lock:
            self.file.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
