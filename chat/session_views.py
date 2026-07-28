"""
Chat session history — list past conversations, reopen one, delete one.

    GET    /api/chat/sessions/          list the signed-in user's conversations
    GET    /api/chat/sessions/<uuid>/   full transcript of one conversation
    DELETE /api/chat/sessions/<uuid>/   delete it

Access rules
------------
A session that belongs to a user is readable only by that user. A session with
no user is anonymous, and its UUID4 is the capability to read it — the same
contract `POST /api/chat/` already has, since passing a `session_id` there
continues that conversation. The id is unguessable (122 bits) and never
appears in a URL the browser would leak via `Referer`, because the widget
sends it in a JSON body.

The consequence worth knowing: anyone holding an anonymous session id can read
that transcript. Shoppers are told not to put sensitive details in chat, and
signing in binds the session to the account, after which the id alone is not
enough.
"""
from __future__ import annotations

import logging

from django.core.exceptions import ValidationError
from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from users.throttles import AssistantSustainedThrottle

from .models import ChatSession

logger = logging.getLogger(__name__)

# Sessions per page in the list view, and messages returned per transcript.
MAX_SESSIONS = 20
MAX_MESSAGES = 100
# Characters of the first user message used as a conversation title.
TITLE_LENGTH = 60


def _title(session) -> str:
    """Human label for a conversation: its opening question."""
    first = session.messages.filter(role='user').order_by('created_at').first()
    if not first or not first.content:
        return 'New conversation'
    text = ' '.join(first.content.split())
    return text[:TITLE_LENGTH] + ('…' if len(text) > TITLE_LENGTH else '')


def _summary(session) -> dict:
    return {
        'session_id': str(session.id),
        'title': _title(session),
        'language': session.language,
        'message_count': session.messages.count(),
        'started_at': session.started_at.isoformat(),
        'last_activity_at': session.last_activity_at.isoformat(),
    }


def _may_access(request, session) -> bool:
    """Owned sessions require their owner; anonymous ones go by UUID."""
    if session.user_id is None:
        return True
    return bool(request.user.is_authenticated and request.user.id == session.user_id)


def _lookup(session_id):
    """Fetch a session by id, tolerating a malformed UUID.

    Django raises ValidationError (not ValueError) for an unparseable UUID, so
    a junk id in the URL must not surface as a 500.
    """
    try:
        return ChatSession.objects.filter(id=session_id).first()
    except (ValueError, TypeError, ValidationError):
        return None


@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([AssistantSustainedThrottle])
def list_sessions(request):
    """Past conversations for the signed-in user, most recent first.

    Anonymous callers get an empty list rather than a 401: the widget is
    available to everyone, and an anonymous browser tracks its own history
    locally (it holds the session ids; the server has no way to group them).
    """
    if not request.user.is_authenticated:
        return Response({'sessions': [], 'anonymous': True})

    sessions = (
        ChatSession.objects.filter(user=request.user)
        .prefetch_related('messages')
        .order_by('-last_activity_at')[:MAX_SESSIONS]
    )
    # Skip empty shells — a session is created on the first POST, so an
    # abandoned one would otherwise show as a blank entry.
    return Response({
        'sessions': [_summary(s) for s in sessions if s.messages.exists()],
        'anonymous': False,
    })


@api_view(['GET', 'DELETE'])
@permission_classes([AllowAny])
@throttle_classes([AssistantSustainedThrottle])
def session_detail(request, session_id):
    """GET the transcript of one conversation, or DELETE it.

    The transcript is returned in the same message shape the chat endpoint
    uses, so the widget can render a reopened conversation with the existing
    components — including product cards, which are replayed from the stored
    `intent` payload where available.
    """
    session = _lookup(session_id)
    if session is None:
        return Response({'detail': 'Conversation not found.'},
                        status=http_status.HTTP_404_NOT_FOUND)

    if not _may_access(request, session):
        # 404 rather than 403: a wrong answer here would confirm the session
        # exists, which is exactly what an id-guessing attempt wants to learn.
        return Response({'detail': 'Conversation not found.'},
                        status=http_status.HTTP_404_NOT_FOUND)

    if request.method == 'DELETE':
        session.delete()
        return Response(status=http_status.HTTP_204_NO_CONTENT)

    messages = session.messages.order_by('created_at')[:MAX_MESSAGES]
    return Response({
        'session_id': str(session.id),
        'title': _title(session),
        'language': session.language,
        'messages': [
            {
                'role': 'ai' if m.role == 'assistant' else 'user',
                'content': m.content,
                'created_at': m.created_at.isoformat(),
            }
            for m in messages
        ],
    })
