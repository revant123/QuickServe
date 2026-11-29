"""Domain errors.

The service layer raises these. It never raises HTTPException, because the
service layer must not know that HTTP exists: the same service could be called
from a background job, a CLI script or a message consumer. main.py converts
them into HTTP responses in one place.
"""


class DomainError(Exception):
    status_code = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class Unauthorized(DomainError):
    """401: we don't know who you are (no token, bad token, expired token, wrong password)."""

    status_code = 401


class Forbidden(DomainError):
    """403: we know who you are, and you're not allowed to do this."""

    status_code = 403


class TooManyRequests(DomainError):
    """429: slow down. retry_after tells the client how many seconds to wait."""

    status_code = 429

    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        self.retry_after = retry_after


class ServiceUnavailable(DomainError):
    """503: a dependency we need for this specific action is down."""

    status_code = 503


class NotFound(DomainError):
    status_code = 404


class Conflict(DomainError):
    status_code = 409


class OutOfStock(Conflict):
    """Raised when an item cannot cover the requested quantity."""


class CartRestaurantConflict(Conflict):
    """409: the cart holds another restaurant's dishes. Adding this one would start
    a new cart, so the customer must agree first (replace_restaurant=true)."""

    def __init__(self, message: str, restaurant_id, restaurant_name: str):
        super().__init__(message)
        self.extra = {"cart_restaurant_id": str(restaurant_id), "cart_restaurant_name": restaurant_name}


class InvalidTransition(Conflict):
    """Raised when an order is moved to a status its current status does not allow."""


class Unprocessable(DomainError):
    """422: the request is well-formed, but we can't do what it asks."""

    status_code = 422


class NotServiceable(Unprocessable):
    """The delivery address is outside the restaurant's delivery area."""


class CouponRejected(Unprocessable):
    """The coupon exists (or not) but can't be used on this order. The message says why."""


class PriceChanged(Conflict):
    """The price moved between the quote the customer saw and the order (surge started,
    a coupon ran out). The customer must see the new price before paying it."""

    def __init__(self, message: str, new_total):
        super().__init__(message)
        self.extra = {"new_grand_total": str(new_total)}


SLOT_UNAVAILABLE_MESSAGE = "This delivery slot is currently unavailable. Please select another delivery slot."


class SlotUnavailable(Conflict):
    """409: the chosen delivery slot can't take this order (Phase 18).

    Deliberately ONE message for every reason: no rider can make it, the
    kitchen is full, the slot was closed, or it's now too soon. Telling the
    customer which would leak how many riders or how much kitchen room there is.
    """

    def __init__(self):
        super().__init__(SLOT_UNAVAILABLE_MESSAGE)
        self.extra = {"slot_unavailable": True}


class WrongDeliveryCode(Unprocessable):
    """422: the rider typed a delivery code that doesn't match (Phase 14)."""
