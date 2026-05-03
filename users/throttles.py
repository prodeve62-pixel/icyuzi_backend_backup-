from rest_framework.throttling import AnonRateThrottle


class AuthRateThrottle(AnonRateThrottle):
    """
    5 requests per minute per IP for authentication endpoints
    (login, register, 2FA login).  Scoped separately from the global
    'anon' throttle so tightening auth limits never affects public
    read-only API calls.
    """
    scope = 'auth'


class ProductFeedAnonThrottle(AnonRateThrottle):
    """
    60 requests per minute per IP for the public infinite-scroll feed endpoint.
    Tighter than the global anon limit (100/min) to prevent DDoS scrolling.
    """
    scope = 'product_feed'
