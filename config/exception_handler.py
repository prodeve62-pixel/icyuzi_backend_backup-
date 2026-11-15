import logging

from django.db import InterfaceError, OperationalError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


def custom_exception_handler(exc, context):
    """
    Return JSON for every error — including unhandled 500s — so the mobile
    app and web dashboard never receive an HTML error page.
    """
    response = exception_handler(exc, context)
    if response is not None:
        return response

    # Database unreachable (MySQL restarting, "Connection refused", "server
    # has gone away"). Log ONE short line instead of a ~60-line traceback.
    #
    # Why: when MySQL restarts, every in-flight request fails at once. Full
    # tracebacks for each of them flooded stdout faster than Railway's log
    # collector could drain it; the pipe filled, gunicorn workers blocked on
    # write(), and the API stopped answering while Railway still showed the
    # service as Online. Only a manual restart cleared it.
    if isinstance(exc, (OperationalError, InterfaceError)):
        view = context.get('view')
        logger.warning(
            'Database unavailable in %s: %s',
            view.__class__.__name__ if view else '?',
            str(exc)[:200],
        )
        return Response(
            {'detail': 'Service temporarily unavailable. Please retry.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={'Retry-After': '5'},
        )

    logger.exception('Unhandled exception in API view', exc_info=exc)
    return Response(
        {'detail': 'Internal server error.'},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
