"""What the lab has in stock."""

from typing import Any

from mcp_dispatch import CREATE, GET, DispatchError, Plugin, action, searches


class Stock(Plugin):
    """Consumables in stock: how many of each item the lab has."""

    @action(CREATE)
    def set(self, call: Any, *, item: str, count: int, unit: str = "pieces") -> str:
        """Set how many of an item the lab has.

        Args:
            item: The item's name, e.g. "nitrile gloves M".
            count: How many there are now, e.g. 12.
            unit: What is counted, e.g. "boxes".

        Returns:
            The item with its new count.

        Example:
            create {"path": "stock/set", "item": "nitrile gloves M", "count": 12, "unit": "boxes"}
        """
        if count < 0:
            raise DispatchError("BadInput", "a count cannot be below zero")
        call.table("stock")[item] = {"count": count, "unit": unit}
        call.save()
        return f"{item}: {count} {unit}"

    @action(GET)
    def show(self, call: Any, *, item: str) -> str:
        """Show how many of an item the lab has.

        Args:
            item: The item's name, e.g. "nitrile gloves M".

        Returns:
            The item with its count.

        Example:
            get {"path": "stock/show", "item": "nitrile gloves M"}
        """
        found = call.table("stock").get(item)
        if found is None:
            raise DispatchError(
                "NotFound",
                f"nothing called {item!r} is in stock",
                hint='search {"q": "gloves", "t": "item"} finds items by a word',
            )
        return f"{item}: {found['count']} {found['unit']}"

    @searches(kinds=["item"])
    def find(self, call: Any, *, q: str) -> str:
        """Find items in stock by a word of their name.

        Args:
            q: A word of the name, e.g. "gloves".

        Returns:
            One line per item with its count.

        Example:
            search {"q": "gloves", "t": "item"}
        """
        rows = [
            f"- {name}: {row['count']} {row['unit']}"
            for name, row in sorted(call.table("stock").items())
            if q.lower() in name.lower()
        ]
        return "\n".join(rows) or "Nothing in stock matches."
