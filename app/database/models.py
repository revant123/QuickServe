"""Import every model so Base.metadata knows about all tables.

Alembic's autogenerate and the test fixtures import this module. If a model is
not imported anywhere, SQLAlchemy never sees it, and autogenerate silently
produces a migration without that table.
"""

from app.modules.ai.model import AIApproval, AIConversation, AIMessage, AIRun, AIToolCall  # noqa: F401
from app.modules.cart.model import Cart, CartItem  # noqa: F401
from app.modules.coupons.model import Coupon, CouponRedemption  # noqa: F401
from app.modules.delivery.model import (  # noqa: F401
    DeliveryBatch,
    DeliveryBatchOrder,
    DispatchConfig,
    RestaurantSlotCapacity,
    RiderAssignment,
    RiderProfile,
)
from app.modules.locations.model import Pincode  # noqa: F401
from app.modules.menu.model import InventoryCycle, MenuItem  # noqa: F401
from app.modules.notifications.model import Notification  # noqa: F401
from app.modules.orders.model import Order, OrderItem, OrderStatusEvent  # noqa: F401
from app.modules.outbox.model import OutboxEvent  # noqa: F401
from app.modules.payments.model import Payment  # noqa: F401
from app.modules.pricing.model import SurgeFlag  # noqa: F401
from app.modules.restaurants.model import Restaurant  # noqa: F401
from app.modules.reviews.model import Review, ReviewIssueNotice, ReviewLabel  # noqa: F401
from app.modules.stores.model import (  # noqa: F401
    OwnerStatusChange,
    StoreAssignmentEvent,
    StoreManagerAssignment,
    StoreOwnerProfile,
)
from app.modules.support.model import SupportTicket, SupportTicketEvent  # noqa: F401
from app.modules.users.model import User  # noqa: F401
