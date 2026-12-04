"""Meal combinations for a group and a budget: "veg food for two under ₹250".

Plain code, so every price and total is exact (the model never adds up a
bill). The tool then asks the real pricing code for the full bill of the
best combinations (delivery, packaging, platform fee, GST), so the
assistant can say both "food ₹230" and "₹287 with fees".

The budget applies to the food (the dishes' prices), because that's what the
customer chooses; the fees depend on distance and time and are shown
separately, from the real quote.

The search is small on purpose: per restaurant, the cheapest few "meal"
dishes, every way of choosing one portion per person (repeats allowed), then
optionally one side. A handful of restaurants x a few hundred combinations
runs in milliseconds.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from itertools import combinations_with_replacement

# A portion that feeds one person as a meal...
MEAL = {
    "Main Course",
    "Thalis & Combos",
    "Rice & Biryani",
    "Pizza & Pasta",
    "Burgers & Sandwiches",
    "Healthy Bowls",
    "Chinese & Asian",
    "Breakfast",
    "Street Food & Snacks",
}
# ...and things that go with it.
SIDE = {"Breads", "Starters", "Soups & Salads", "Beverages", "Desserts & Sweets", "Bakery & Cakes"}

MEALS_PER_RESTAURANT = 8  # the cheapest few, to keep the search small
SIDES_PER_RESTAURANT = 5
PER_RESTAURANT = 2
OVERALL = 5


@dataclass(frozen=True)
class Dish:
    id: str
    name: str
    price: Decimal
    is_veg: bool
    category: str


@dataclass(frozen=True)
class Shop:
    id: str
    name: str
    eta_text: str
    dishes: tuple[Dish, ...]


@dataclass
class Combo:
    restaurant_id: str
    restaurant: str
    eta_text: str
    lines: list[tuple[Dish, int]]
    food_total: Decimal
    budget: Decimal
    has_side: bool
    bill: dict | None = field(default=None)

    def as_dict(self) -> dict:
        return {
            "restaurant_id": self.restaurant_id,
            "restaurant": self.restaurant,
            "delivery_time": self.eta_text,
            "items": [
                {
                    "menu_item_id": d.id,
                    "name": d.name,
                    "quantity": q,
                    "unit_price_rupees": str(d.price),
                    "line_total_rupees": str(d.price * q),
                    "veg": d.is_veg,
                }
                for d, q in self.lines
            ],
            "food_total_rupees": str(self.food_total),
            "left_in_budget_rupees": str(self.budget - self.food_total),
            "bill": self.bill,
        }


def _matches(d: Dish, craving: str | None) -> bool:
    if not craving:
        return True
    c = craving.lower().strip()
    return c in d.name.lower() or c in d.category.lower()


def _score(c: Combo) -> tuple:
    variety = len(c.lines)
    # More different dishes first, then with a side, then the fullest use of the budget.
    return (-variety, -int(c.has_side), -c.food_total)


def find(shops: list[Shop], people: int, budget: Decimal, veg_only: bool, craving: str | None = None) -> list[Combo]:
    found: list[Combo] = []
    for shop in shops:
        dishes = [d for d in shop.dishes if (d.is_veg or not veg_only)]
        meals = sorted((d for d in dishes if d.category in MEAL), key=lambda d: d.price)[:MEALS_PER_RESTAURANT]
        sides = sorted((d for d in dishes if d.category in SIDE), key=lambda d: d.price)[:SIDES_PER_RESTAURANT]
        best: dict[tuple, Combo] = {}
        for pick in combinations_with_replacement(meals, people):
            total = sum((d.price for d in pick), Decimal("0"))
            if total > budget:
                continue
            if craving and not any(_matches(d, craving) for d in pick):
                continue
            counts: dict[Dish, int] = {}
            for d in pick:
                counts[d] = counts.get(d, 0) + 1
            variants = [(list(counts.items()), total, False)]
            for side in sides:
                if total + side.price <= budget:
                    variants.append((list(counts.items()) + [(side, 1)], total + side.price, True))
            for lines, t, has_side in variants:
                key = tuple(sorted((d.id, q) for d, q in lines))
                best[key] = Combo(shop.id, shop.name, shop.eta_text, lines, t, budget, has_side)
        found.extend(sorted(best.values(), key=_score)[:PER_RESTAURANT])
    return sorted(found, key=_score)[:OVERALL]
