---
title: Keep the stock up to date
summary: record what was used up or delivered so that the count is right
answers:
  - how do I record that we used the last box of gloves?
  - a delivery arrived, how do I add it to the stock?
  - how many of an item are left?
---

# Keep the stock up to date

1. Find the item as it is named: search {"q": "gloves", "t": "item"}
2. Read its count: get {"path": "stock/show", "item": "<the item's name>"}
3. Set the new count, not the difference: create {"path": "stock/set", "item": "<the item's name>", "count": 11}
