from rest_framework.throttling import AnonRateThrottle


class AuthRateThrottle(AnonRateThrottle):
    """
    5 requests per minute per IP for authentication endpoints
    (login, register, 2FA login).  Scoped separately from the global
    'anon' throttle so tightening auth limits never affects public
    read-only API calls.
    """
    scope = 'auth'
