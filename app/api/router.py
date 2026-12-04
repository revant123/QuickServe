from fastapi import APIRouter

from app.modules.ai.router import router as ai_router
from app.modules.auth.router import router as auth_router
from app.modules.cart.router import router as cart_router
from app.modules.coupons.router import router as coupons_router
from app.modules.delivery.rider_admin_router import router as rider_admin_router
from app.modules.delivery.rider_reviews_router import router as rider_reviews_router
from app.modules.delivery.router import router as delivery_router
from app.modules.delivery.tracking_router import router as tracking_router
from app.modules.discovery.router import router as discovery_router
from app.modules.locations.router import router as locations_router
from app.modules.menu.router import router as menu_router
from app.modules.notifications.router import router as notifications_router
from app.modules.orders.router import router as orders_router
from app.modules.payments.router import router as payments_router
from app.modules.pricing.router import router as pricing_router
from app.modules.restaurants.router import router as restaurants_router
from app.modules.reviews.router import router as reviews_router
from app.modules.stores.router import router as stores_router
from app.modules.support.router import router as support_router
from app.modules.users.router import router as users_router

api_router = APIRouter(prefix="/api/v1")
for r in (
    auth_router,
    users_router,
    # Before restaurants_router: /restaurants/near must not be read as /restaurants/{restaurant_id}.
    discovery_router,
    restaurants_router,
    menu_router,
    cart_router,
    orders_router,
    # Before delivery_router: /admin/riders/summary must not be read as /admin/riders/{id}.
    rider_admin_router,
    rider_reviews_router,
    tracking_router,
    stores_router,
    locations_router,
    delivery_router,
    payments_router,
    notifications_router,
    pricing_router,
    coupons_router,
    reviews_router,
    ai_router,
    support_router,
):
    api_router.include_router(r)
