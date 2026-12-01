"""Rider Management phase 2: customers rate riders; admins look into reports
(delivery/rider_reviews.py)."""

import pytest
from sqlalchemy import select, text, update

from app.core.exceptions import Conflict, NotFound, Unprocessable
from app.database.session import SessionLocal
from app.modules.delivery import rider_accounts, rider_reviews, riders
from app.modules.delivery.model import ProblemCategory, ReportStatus, RiderAccountStatus, RiderProfile, RiderReview
from app.modules.delivery.rider_admin_schema import DirectorySort
from app.modules.delivery.rider_review_schema import ProblemIn, RiderReviewCreate
from app.modules.delivery.schema import RiderStatusIn
from app.modules.orders.model import OrderStatus as S
from app.modules.orders.service import change_status, place_order
from app.modules.payments.schema import SimulatedOutcome
from app.modules.payments.service import pay
from app.modules.reviews.service import recompute_ratings
from app.modules.users.model import Role, User
from tests.conftest import TEST_PASSWORD
from tests.helpers import go_online, order_payload, rider_steps
from tests.test_delivery import _run_concurrently


def login(client, user) -> dict:
    r = client.post("/api/v1/auth/login", data={"username": user.email, "password": TEST_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def stars(n: int, problem: ProblemCategory | None = None, comment: str = "") -> RiderReviewCreate:
    return RiderReviewCreate(
        rating=n, comment=comment, problem=ProblemIn(category=problem, details="Food arrived cold") if problem else None
    )


@pytest.fixture
def dish(make_item):
    return make_item("Dal Makhani", "240.00", stock=None, track_stock=False)


@pytest.fixture
def delivered(db, restaurant, dish, owner, rider):
    """An order the rider has delivered, and the customer who placed it."""
    go_online(db, rider)

    def _delivered(customer: User, by: User = rider):
        o = place_order(db, order_payload(restaurant, (dish, 1)), customer)
        pay(db, o.id, f"key-{o.id}", SimulatedOutcome.success, customer)
        for status in (S.ACCEPTED, S.PREPARING, S.READY):
            change_status(db, o.id, status, owner)
        rider_steps(db, o.id, by)
        return o

    return _delivered


def totals(db, rider) -> tuple[int, int]:
    db.expire_all()
    p = db.get(RiderProfile, rider.id)
    return p.rating_count, p.rating_sum


# ---------- customers rating riders ----------


def test_a_customer_rates_the_rider_after_delivery(client, db, rider, customer, delivered):
    order = delivered(customer)
    h = login(client, customer)
    assert client.get(f"/api/v1/orders/{order.id}/rider-review", headers=h).status_code == 404  # not yet

    r = client.post(
        f"/api/v1/orders/{order.id}/rider-review", json={"rating": 5, "comment": " Polite and quick "}, headers=h
    )
    assert r.status_code == 201 and r.json()["comment"] == "Polite and quick"
    assert client.get(f"/api/v1/orders/{order.id}/rider-review", headers=h).json()["rating"] == 5
    assert totals(db, rider) == (1, 5)

    again = client.post(f"/api/v1/orders/{order.id}/rider-review", json={"rating": 1}, headers=h)
    assert again.status_code == 409  # one rating per order
    assert totals(db, rider) == (1, 5)


def test_who_can_rate_and_when(db, rider, customer, make_user, delivered, restaurant, dish, owner):
    order = delivered(customer)
    for stranger in (make_user(), rider, owner):  # someone else's order: 404, not 403
        with pytest.raises(NotFound):
            rider_reviews.create(db, order.id, stars(5), stranger)

    pending = place_order(db, order_payload(restaurant, (dish, 1)), customer)
    with pytest.raises(Unprocessable, match="once the order has been delivered"):
        rider_reviews.create(db, pending.id, stars(5), customer)

    db.execute(
        text("UPDATE order_status_events SET created_at = now() - interval '8 days' WHERE order_id = :o"),
        {"o": order.id},
    )
    db.commit()
    with pytest.raises(Unprocessable, match="close 7 days after delivery"):
        rider_reviews.create(db, order.id, stars(5), customer)


def test_two_ratings_at_once_for_one_order_count_once(db, rider, customer, delivered):
    order = delivered(customer)

    def submit(i):
        session = SessionLocal()
        try:
            rider_reviews.create(session, order.id, stars(4), session.get(User, customer.id))
            return "rated"
        except Conflict:
            return "already"
        finally:
            session.close()

    assert sorted(_run_concurrently(4, submit)) == ["already"] * 3 + ["rated"]
    assert totals(db, rider) == (1, 4)


def test_the_average_appears_once_enough_customers_have_rated(db, rider, make_user, delivered):
    for n in (5, 4):
        who = make_user()
        rider_reviews.create(db, delivered(who).id, stars(n), who)
    row = rider_accounts.directory(db).items[0]
    assert row.rating_avg is None and row.rating_count == 2  # too few to show an average yet
    who = make_user()
    rider_reviews.create(db, delivered(who).id, stars(3), who)
    row = rider_accounts.directory(db).items[0]
    assert str(row.rating_avg) == "4.0" and row.rating_count == 3


# ---------- what admins see ----------


def test_admin_sees_summary_distribution_negatives_and_history(db, admin, rider, make_user, delivered):
    given = [5, 5, 4, 2, 1]
    for n in given:
        who = make_user()
        rider_reviews.create(db, delivered(who).id, stars(n, ProblemCategory.LATE if n == 1 else None), who)
    page = rider_reviews.rider_reviews(db, rider.id)
    s = page.summary
    assert str(s.rating) == "3.4" and s.rating_count == 5
    assert s.distribution == {5: 2, 4: 1, 3: 0, 2: 1, 1: 1}
    assert (s.complaints, s.open_reports) == (1, 1)
    assert [r.rating for r in page.recent_negative] == [1, 2]  # newest first
    assert page.total == 5 and page.items[0].customer_name.startswith("User")  # who wrote it, to follow up
    assert [r.rating for r in rider_reviews.rider_reviews(db, rider.id, stars=5).items] == [5, 5]
    [reported] = rider_reviews.rider_reviews(db, rider.id, reported=True).items
    assert reported.problem_details == "Food arrived cold" and reported.report_status is ReportStatus.OPEN


def test_a_reported_problem_is_investigated_step_by_step(db, admin, rider, customer, delivered):
    order = delivered(customer)
    review = rider_reviews.create(db, order.id, stars(1, ProblemCategory.FOOD_DAMAGED), customer)
    queue = rider_reviews.report_queue(db)
    assert (queue.total, queue.open, queue.investigating) == (1, 1, 0)
    assert queue.items[0].rider_name == rider.name

    r = rider_reviews.update_report(
        db, review.id, ReportStatus.INVESTIGATING, "Called the rider and the customer", admin
    )
    assert r.report_status is ReportStatus.INVESTIGATING
    r = rider_reviews.update_report(db, review.id, ReportStatus.RESOLVED, "Bag strap broken; replaced it", admin)
    with pytest.raises(Conflict, match="reopen it first"):
        rider_reviews.update_report(db, review.id, ReportStatus.DISMISSED, "Changed my mind", admin)
    r = rider_reviews.update_report(db, review.id, ReportStatus.INVESTIGATING, "Customer wrote again", admin)
    assert [(e.to_status, e.by) for e in r.events] == [
        (ReportStatus.OPEN, "Customer"),
        (ReportStatus.INVESTIGATING, admin.name),
        (ReportStatus.RESOLVED, admin.name),
        (ReportStatus.INVESTIGATING, admin.name),
    ]
    # A report, and a one-star rating, never change the rider's account by themselves.
    db.expire_all()
    assert db.get(RiderProfile, rider.id).account_status is RiderAccountStatus.ACTIVE
    assert rider_reviews.report_queue(db).investigating == 1


def test_rider_review_authorization(client, db, admin, rider, customer, owner, delivered):
    order = delivered(customer)
    review = rider_reviews.create(db, order.id, stars(2, ProblemCategory.RUDE_OR_UNSAFE), customer)
    admin_paths = [
        ("GET", f"/api/v1/admin/riders/{rider.id}/reviews", None),
        ("GET", "/api/v1/admin/rider-reports", None),
        ("PATCH", f"/api/v1/admin/rider-reports/{review.id}", {"status": "DISMISSED", "note": "Not allowed"}),
    ]
    for who in (customer, rider, owner):
        h = login(client, who)
        for method, path, body in admin_paths:
            assert client.request(method, path, json=body, headers=h).status_code == 403
    # The rider sees their own numbers only: no comments, no customer names.
    me = client.get("/api/v1/rider/me", headers=login(client, rider)).json()
    assert me["rating_count"] == 1 and me["rating"] is None
    assert "comment" not in str(me) and customer.name not in str(me)

    boss = login(client, admin)
    short = client.patch(
        f"/api/v1/admin/rider-reports/{review.id}", json={"status": "DISMISSED", "note": "no"}, headers=boss
    )
    assert short.status_code == 422  # a note is required


def test_the_recount_job_fixes_drifted_rider_totals(client, db, admin, rider, customer, delivered):
    rider_reviews.create(db, delivered(customer).id, stars(4), customer)
    db.execute(update(RiderProfile).where(RiderProfile.user_id == rider.id).values(rating_count=9, rating_sum=11))
    db.commit()
    report = recompute_ratings(db)
    assert report.riders_corrected == 1
    assert totals(db, rider) == (1, 4)
    assert recompute_ratings(db).riders_corrected == 0


def test_directory_sorts_by_rating_with_unrated_riders_last(db, rider, make_user, delivered, restaurant):
    riders.set_status(db, rider, RiderStatusIn(online=False))
    good, poor, new = (make_user(Role.RIDER) for _ in range(3))
    for rider_, n in ((good, 5), (poor, 2)):
        go_online(db, rider_)  # one at a time, so the offers go to this rider
        for _ in range(3):
            who = make_user()
            rider_reviews.create(db, delivered(who, by=rider_).id, stars(n), who)
        riders.set_status(db, rider_, RiderStatusIn(online=False))
    names = [r.user_id for r in rider_accounts.directory(db, sort=DirectorySort.RATING, demo_fleet=False).items]
    assert names[:2] == [good.id, poor.id] and new.id in names[2:]
    assert db.execute(select(RiderReview)).all()
