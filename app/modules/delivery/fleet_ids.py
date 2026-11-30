"""Which riders are the simulated demo fleet. Kept apart from demo_fleet.py so
the dispatcher can ask "is this a person?" without importing the simulator
(which itself imports the dispatcher)."""

from sqlalchemy import select

from app.modules.users.model import Role, User

FLEET_DOMAIN = "fleet.quickserve.dev"


def is_fleet(email: str) -> bool:
    return email.endswith("@" + FLEET_DOMAIN)


def fleet_users():
    """A subquery of the fleet's user ids."""
    return select(User.id).where(User.role == Role.RIDER, User.email.like(f"%@{FLEET_DOMAIN}"))
