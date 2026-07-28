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


class AssistantRateThrottle(AnonRateThrottle):
    """
    Per-IP burst limit for the AI assistant chat endpoint.

    The global anon limit (100/min) is far too loose here: every accepted
    request can trigger several LLM calls against a rate-limited free tier, so
    one abusive IP at 100/min would drain the whole credential pool and take
    the assistant down for every real shopper. A person types a handful of
    messages a minute at most.

    Applies to signed-in users too — see `get_cache_key`. The cost of a chat
    turn is the same either way, and an authenticated attacker is still an
    attacker.
    """
    scope = 'assistant'

    def get_cache_key(self, request, view):
        # AnonRateThrottle skips authenticated requests entirely. Here we key
        # on the user when there is one and the IP otherwise, so nobody gets a
        # free pass by logging in.
        if request.user and request.user.is_authenticated:
            ident = f'user-{request.user.pk}'
        else:
            ident = self.get_ident(request)
        return self.cache_format % {'scope': self.scope, 'ident': ident}


class AssistantSustainedThrottle(AssistantRateThrottle):
    """
    Longer-window companion to `AssistantRateThrottle`.

    The per-minute limit alone still allows a steady grind that quietly burns
    the daily free-tier quota. This caps the hourly total without making normal
    back-and-forth feel restricted.
    """
    scope = 'assistant_sustained'
