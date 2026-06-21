import logging
from rest_framework.views import exception_handler
from rest_framework.response import Response
from rest_framework import status

logger = logging.getLogger(__name__)


def custom_exception_handler(exc, context):
    """
    Return JSON for every error — including unhandled 500s — so the mobile
    app and web dashboard never receive an HTML error page.
    """
    response = exception_handler(exc, context)

    if response is None:
        logger.exception('Unhandled exception in API view', exc_info=exc)
        return Response(
            {'detail': 'Internal server error.'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return response
