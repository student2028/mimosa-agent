"""Product integrations: auth middleware and notification channels."""

from cortex.integrations.auth import BearerTokenMiddleware, load_or_create_auth_token
from cortex.integrations.notify import Notification, NotificationManager

__all__ = [
    "BearerTokenMiddleware",
    "Notification",
    "NotificationManager",
    "load_or_create_auth_token",
]
