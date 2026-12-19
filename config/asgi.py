import os
import logging
from django.core.asgi import get_asgi_application
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.auth import AuthMiddlewareStack

logger = logging.getLogger(__name__)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")

# Import routing after Django setup
django_asgi_app = get_asgi_application()

# Import all WebSocket routing modules
from apps.messaging import routing as chat_routing
from apps.notifications import routing as notif_routing
from apps.payments import routing as contract_routing
from apps.bidding import routing as bidding_routing

# Combine all WS URL patterns — single Daphne process handles everything
all_websocket_urlpatterns = (
    chat_routing.websocket_urlpatterns
    + notif_routing.websocket_urlpatterns
    + contract_routing.websocket_urlpatterns
    + bidding_routing.websocket_urlpatterns
)

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": AuthMiddlewareStack(
        URLRouter(all_websocket_urlpatterns)
    ),
})


# Graceful shutdown handler for ASGI/Daphne
async def cleanup_on_shutdown():
    """
    Cleanup function called during graceful shutdown.
    Closes database and cache connections cleanly.
    """
    logger.info("ASGI application shutting down, cleaning up resources...")
    
    try:
        # Close database connections
        from django.db import connections
        for conn in connections.all():
            conn.close()
        logger.info("Closed database connections")
        
        # Close cache connections
        from django.core.cache import cache
        if hasattr(cache, 'close'):
            cache.close()
        logger.info("Closed cache connections")
        
    except Exception as e:
        logger.error(f"Error during ASGI cleanup: {e}", exc_info=True)

