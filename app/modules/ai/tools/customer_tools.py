"""Customer Ordering tools: find food, read menus and offers, plan a meal for a
budget, and add dishes to the cart once the customer confirms.

Everything comes from the same functions the app's screens use: discovery
search (delivery range only), the cached customer menu, the coupon list, the
quote that checkout uses, and the cart service with its stock and price
checks. Nothing here can place an order: checkout stays in the app.
"""

import uuid
from decimal import Decimal
from typing import Annotated

from agents import RunContextWrapper, function_tool
from pydantic import Field

from app.core.config import get_settings
from app.core.exceptions import DomainError, NotFound, Unprocessable
from app.modules.ai import combos
from app.modules.ai.context import AIContext, Confirmation
from app.modules.ai.tools.runner import parse_uuid, run_tool
from app.modules.cart import service as cart
from app.modules.cart.schema import CartItemAdd
from app.modules.coupons import service as coupons
from app.modules.discovery import service as discovery
from app.modules.discovery.ranking import eta_text
from app.modules.discovery.schema import SortBy
from app.modules.menu import service as menu
from app.modules.menu.model import MenuItem
from app.modules.menu.repository import db_now
from app.modules.orders import service as orders
from app.modules.orders.schema import GeoPoint, OrderCreate, OrderLineIn
from app.modules.restaurants.model import Restaurant
from app.modules.users.model import Role, User

CUSTOMER = {Role.CUSTOMER}
NEARBY_FOR_COMBOS = 8  # restaurants considered for a meal plan, nearest/fastest first


def _place(wrapper: RunContextWrapper[AIContext]):
    place = wrapper.context.place
    if place is None:
        raise Unprocessable("The customer hasn't set a delivery location. Ask them to choose one with 'Deliver to'.")
    return place


@function_tool
async def search_food(
    wrapper: RunContextWrapper[AIContext],
    query: Annotated[str, Field(min_length=2, max_length=60)],
    veg_only: bool = False,
) -> str:
    """Search dishes and restaurants that deliver to the customer's location.
    Typos are fine. Only returns what can actually be delivered there.

    Args:
        query: A dish, cuisine or restaurant ("paneer", "south indian", "biryani").
        veg_only: Only vegetarian dishes.
    """

    def work(db, user: User):
        place = _place(wrapper)  # inside the runner, so a missing location is logged and explained
        r = discovery.search(db, query, place.lat, place.lng, limit=12)
        dishes = [d for d in r.dishes if d.is_veg or not veg_only]
        return {
            "matched": r.matched,
            "dishes": [
                {
                    "menu_item_id": str(d.id),
                    "name": d.name,
                    "price_rupees": str(d.price),
                    "veg": d.is_veg,
                    "restaurant_id": str(d.restaurant.id),
                    "restaurant": d.restaurant.name,
                    "delivery_time": d.restaurant.eta_text,
                }
                for d in dishes
            ],
            "restaurants": [
                {"restaurant_id": str(x.id), "name": x.name, "cuisines": x.cuisines, "delivery_time": x.eta_text}
                for x in r.restaurants
            ],
            "other_cities_with_it": [h.city for h in r.elsewhere],
        }

    return await run_tool(wrapper, "search_food", "Searched nearby restaurants", CUSTOMER, work, {"query": query[:60]})


def shown_range_ends_by(eta: int, minutes: int) -> bool:
    """Does the range the app shows ("25-30 min" for 27) end within `minutes`?
    A customer who asks for "under 30 minutes" reads the range, not our
    internal estimate: 30 shows as "30-35 min", which isn't under 30."""
    return eta // 5 * 5 + 5 <= minutes


@function_tool
async def restaurants_near_me(
    wrapper: RunContextWrapper[AIContext],
    within_minutes: Annotated[int | None, Field(ge=10, le=120)] = None,
    cuisine: Annotated[str | None, Field(max_length=40)] = None,
) -> str:
    """Restaurants that deliver to the customer, fastest first, with the delivery time
    the app shows ("25-30 min"). Use it for "what can I get quickly?", "under 30
    minutes", or "what's open near me?".

    Args:
        within_minutes: Only restaurants whose shown delivery time ends within this many
            minutes ("under 30 minutes" is 30). Leave out to list the fastest anyway.
        cuisine: Only this cuisine ("North Indian", "South Indian", "Chinese").
    """

    def work(db, user: User):
        place = _place(wrapper)
        page = discovery.list_nearby(db, place.lat, place.lng, sort=SortBy.eta, cuisine=cuisine, limit=50)
        fits = [
            r for r in page.restaurants if within_minutes is None or shown_range_ends_by(r.eta_minutes, within_minutes)
        ]
        return {
            "within_minutes": within_minutes,
            "delivering_here": page.total,
            "restaurants": [
                {
                    "restaurant_id": str(r.id),
                    "name": r.name,
                    "cuisines": r.cuisines,
                    "delivery_time": r.eta_text,
                    "rating": str(r.rating) if r.rating is not None else None,
                }
                for r in fits[:6]
            ],
            "more_that_fit": max(len(fits) - 6, 0),
            # Nothing fits? Say what the fastest really is instead of nothing.
            "fastest_overall": (
                {"name": page.restaurants[0].name, "delivery_time": page.restaurants[0].eta_text}
                if page.restaurants and not fits
                else None
            ),
            "note": "Delivery times are estimates; the app shows the same range.",
        }

    return await run_tool(
        wrapper,
        "restaurants_near_me",
        "Found restaurants by delivery time",
        CUSTOMER,
        work,
        {"within_minutes": within_minutes, "cuisine": cuisine},
    )


@function_tool
async def get_menu(wrapper: RunContextWrapper[AIContext], restaurant_id: str) -> str:
    """A restaurant's menu: dishes, prices, veg or not, and whether each can be ordered now.

    Args:
        restaurant_id: From search_food or find_combos.
    """

    def work(db, user: User):
        rid = parse_uuid(restaurant_id, "restaurant id")
        restaurant = db.get(Restaurant, rid)
        if restaurant is None:
            raise NotFound("No such restaurant")
        items, _ = menu.customer_menu_cached(db, rid)
        return {
            "restaurant": restaurant.name,
            "open": restaurant.is_open,
            "dishes": [
                {
                    "menu_item_id": str(i.id),
                    "name": i.name,
                    "price_rupees": str(i.price),
                    "veg": i.is_veg,
                    "category": i.category,
                    "orderable": i.orderable,
                    "badge": i.badge,
                }
                for i in items
            ],
        }

    return await run_tool(wrapper, "get_menu", "Read the menu", CUSTOMER, work, {"restaurant_id": restaurant_id[:40]})


@function_tool
async def list_offers(wrapper: RunContextWrapper[AIContext], restaurant_id: str | None = None) -> str:
    """Coupons a customer can use now: platform-wide, plus a restaurant's own if given.
    Never mention an offer that isn't in this list.

    Args:
        restaurant_id: Include this restaurant's own coupons.
    """

    def work(db, user: User):
        rid = parse_uuid(restaurant_id, "restaurant id") if restaurant_id else None
        return [
            {
                "code": c.code,
                "description": c.description,
                "min_order_rupees": str(c.min_order_value),
                "max_discount_rupees": str(c.max_discount) if c.max_discount is not None else None,
                "first_order_only": c.first_order_only,
                "restaurant_only": c.restaurant_id is not None,
            }
            for c in coupons.list_available(db, rid, db_now(db))
        ]

    return await run_tool(
        wrapper, "list_offers", "Checked offers", CUSTOMER, work, {"restaurant_id": (restaurant_id or "")[:40]}
    )


def _per_person(combo: dict, people: int) -> dict:
    """Share per person, worked out here: for a group, "₹200 each" is the first thing a
    model wants to say, and the number guardrail blocks any sum it does itself."""
    if people > 1:
        each = lambda total: str((Decimal(total) / people).quantize(Decimal("1")))  # noqa: E731
        combo["food_per_person_rupees"] = each(combo["food_total_rupees"])
        if combo.get("bill"):
            combo["bill"]["total_per_person_rupees"] = each(combo["bill"]["total_rupees"])
    return combo


@function_tool
async def find_combos(
    wrapper: RunContextWrapper[AIContext],
    people: Annotated[int, Field(ge=1, le=6)],
    budget_rupees: Annotated[int, Field(ge=50, le=10000)],
    veg_only: bool = False,
    craving: Annotated[str | None, Field(max_length=40)] = None,
    restaurant_id: str | None = None,
) -> str:
    """Plan a meal for a group within a food budget, from restaurants that deliver
    to the customer: one main portion per person, plus a side if it fits.
    Totals are exact. `bill` is the full price with delivery, fees and taxes,
    from the same quote checkout uses; say both numbers.

    Args:
        people: How many people are eating.
        budget_rupees: The most they want to spend on the food itself.
        veg_only: Only vegetarian dishes.
        craving: A dish or cuisine to include ("biryani", "pizza"), if they said one.
        restaurant_id: Only this restaurant, if they chose one.
    """

    def work(db, user: User):
        place = _place(wrapper)
        settings = get_settings()
        if restaurant_id:
            rid = parse_uuid(restaurant_id, "restaurant id")
            near = [n for n in discovery.nearby(db, place.lat, place.lng, settings) if n.restaurant.id == rid]
            if not near:
                raise NotFound("That restaurant doesn't deliver to this location")
        else:
            near = sorted(discovery.nearby(db, place.lat, place.lng, settings), key=lambda n: n.eta_minutes)[
                :NEARBY_FOR_COMBOS
            ]
        shops = []
        for n in near:
            items, _ = menu.customer_menu_cached(db, n.restaurant.id)
            dishes = tuple(combos.Dish(str(i.id), i.name, i.price, i.is_veg, i.category) for i in items if i.orderable)
            shops.append(combos.Shop(str(n.restaurant.id), n.restaurant.name, eta_text(n.eta_minutes), dishes))
        found = combos.find(shops, people, Decimal(budget_rupees), veg_only, craving)
        for c in found[:3]:  # the full bill for the best few, from the real quote
            c.bill = _quote(db, user, c, place)
        return {
            "people": people,
            "food_budget_rupees": str(budget_rupees),
            "combos": [_per_person(c.as_dict(), people) for c in found],
            "note": "Budget is for food. 'bill' adds delivery, packaging, platform fee and GST.",
        }

    return await run_tool(
        wrapper,
        "find_combos",
        "Put together meal options",
        CUSTOMER,
        work,
        {"people": people, "budget": budget_rupees, "veg_only": veg_only},
    )


def _quote(db, user: User, c: combos.Combo, place) -> dict | None:
    try:
        bill, _ = orders.quote(
            db,
            OrderCreate(
                restaurant_id=uuid.UUID(c.restaurant_id),
                delivery_address=f"Estimate for {place.label}"[:500],
                delivery_location=GeoPoint(lat=place.lat, lng=place.lng),
                items=[OrderLineIn(menu_item_id=uuid.UUID(d.id), quantity=q) for d, q in c.lines],
            ),
            user,
        )
    except DomainError:
        return None  # sold out or closed since the menu was read: shown without a bill
    return {
        "total_rupees": str(bill.grand_total),
        "delivery_fee_rupees": str(bill.delivery_fee),
        "packaging_rupees": str(bill.packaging_charge),
        "platform_fee_rupees": str(bill.platform_fee),
        "taxes_rupees": str(bill.gst_food + bill.gst_fees),
        "other_fees_rupees": str(bill.small_order_fee + bill.surge_fee),
    }


def describe(db, user: User, tool: str, args: dict) -> Confirmation:
    item = db.get(MenuItem, uuid.UUID(args["menu_item_id"]))
    if item is None:
        raise NotFound("No such dish")
    place = db.get(Restaurant, item.restaurant_id).name
    qty = int(args.get("quantity", 1))
    return Confirmation(
        action="add_to_cart",
        entity_type="menu_item",
        entity_id=item.id,
        summary=f"Add {qty} × {item.name} from {place} (₹{item.price} each) to your cart?",
    )


@function_tool(needs_approval=True)
async def add_to_cart(
    wrapper: RunContextWrapper[AIContext], menu_item_id: str, quantity: Annotated[int, Field(ge=1, le=5)] = 1
) -> str:
    """Add a dish to the customer's cart. The customer confirms in the app first.
    Stock and prices are checked as in the app; checkout itself stays in the app.

    Args:
        menu_item_id: From search_food, get_menu or find_combos.
        quantity: How many (1-5).
    """

    def work(db, user: User):
        out = cart.add_item(db, user, CartItemAdd(menu_item_id=parse_uuid(menu_item_id, "dish id"), quantity=quantity))
        return {
            "restaurant": out.restaurant.name if out.restaurant else None,
            "items": [{"name": line.name, "quantity": line.quantity} for line in out.items],
            "food_total_rupees": str(out.subtotal),
            "can_checkout": out.can_checkout,
            "problems": out.problems,
        }

    return await run_tool(
        wrapper, "add_to_cart", "Added to your cart", CUSTOMER, work, {"menu_item_id": menu_item_id[:40]}
    )


ORDERING_TOOLS = [search_food, restaurants_near_me, get_menu, list_offers, find_combos, add_to_cart]
CONFIRMABLE = {"add_to_cart": describe}
