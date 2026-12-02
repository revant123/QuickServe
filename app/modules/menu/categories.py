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
