"""Menu categories, in the order a customer's menu shows them.

A fixed list (checked by the database too) rather than free text, so "Desserts",
"desserts" and "Dessert" can't become three sections, and the customer menu and
filters stay tidy across hundreds of stores.
"""

CATEGORIES: tuple[str, ...] = (
    "Breakfast",
    "Starters",
    "Soups & Salads",
    "Main Course",
    "Breads",
    "Rice & Biryani",
    "Thalis & Combos",
    "Street Food & Snacks",
    "Chinese & Asian",
    "Pizza & Pasta",
    "Burgers & Sandwiches",
    "Healthy Bowls",
    "Desserts & Sweets",
    "Bakery & Cakes",
    "Beverages",
)
DEFAULT_CATEGORY = "Main Course"
ORDER = {c: i for i, c in enumerate(CATEGORIES)}


def categories_matching(q: str) -> list[str]:
    """Categories a search names: "dessert", "Desserts", "biryani" -> their sections.

    Worked out here, not with ILIKE in SQL, because the list is fixed and tiny; SQL
    then gets `category IN (...)`, which an index serves. Words under four letters
    are skipped so "ma" doesn't match "Main Course", i.e. everything."""
    word = q.strip().lower()
    if word.endswith("s"):
        word = word[:-1]  # singular: "desserts" -> "dessert", "burgers" -> "burger"
    if len(word) < 4:
        return []
    return [c for c in CATEGORIES if word in c.lower()]
