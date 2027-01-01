"""Which status changes are allowed, and what each one does to stock.

Keeping this as data (a dict) instead of scattered if-statements means the
whole lifecycle can be read, tested and drawn from one place.
"""

from app.modules.orders.model import OrderStatus as S

ALLOWED = {
    S.PLACED: {S.PAID, S.PAYMENT_FAILED, S.CANCELLED},
    S.PAID: {S.ACCEPTED, S.REJECTED, S.CANCELLED},
    S.ACCEPTED: {S.PREPARING, S.CANCELLED},
    S.PREPARING: {S.READY, S.CANCELLED},
    S.READY: {S.OUT_FOR_DELIVERY},
    S.OUT_FOR_DELIVERY: {S.DELIVERED},
    S.DELIVERED: set(),
    S.CANCELLED: set(),
    S.REJECTED: set(),
    # Only when the payment lands late and everything could be reserved again
    # (orders.service.revive_for_late_payment).
    S.PAYMENT_FAILED: {S.PAID},
}

FAILED_ENDINGS = {S.CANCELLED, S.REJECTED, S.PAYMENT_FAILED}
# Over, as far as anyone looking at the order is concerned.
TERMINAL = FAILED_ENDINGS | {S.DELIVERED}

# Before cooking starts, a failed order gives its units back to stock.
# After cooking starts, the food exists: it can't be resold, so it is counted as waste.
RELEASE_STOCK_FROM = {S.PLACED, S.PAID, S.ACCEPTED}
WASTE_STOCK_FROM = {S.PREPARING}
# Phase 18: the same line for the kitchen's slot capacity. Until cooking starts
# the kitchen hasn't spent its time on the order, so a cancellation, rejection
# or failed payment gives the place back. Once it's cooking, the time is spent.
RELEASE_CAPACITY_FROM = RELEASE_STOCK_FROM

# Who may perform which change. Auth comes later; for now the caller passes an actor.
ACTORS = {
    S.PAID: {"system"},
    S.PAYMENT_FAILED: {"system"},
    S.ACCEPTED: {"restaurant"},
    S.REJECTED: {"restaurant", "system"},
    S.PREPARING: {"restaurant"},
    S.READY: {"restaurant"},
    S.OUT_FOR_DELIVERY: {"rider"},
    S.DELIVERED: {"rider"},
    S.CANCELLED: {"customer", "support"},
}
# Customers can cancel only before the restaurant accepts. After that, only support can.
CUSTOMER_CANCELLABLE = {S.PLACED, S.PAID}

# The note on an order the timeout job rejected. The sales report counts these
# as "missed" orders, which real platforms track closely.
AUTO_REJECT_REASON = "Restaurant did not accept in time"


def can_transition(current: S, target: S) -> bool:
    return target in ALLOWED[current]
