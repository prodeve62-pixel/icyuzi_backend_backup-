from django.urls import path
from .session_views import list_sessions, session_detail
from .views import (
    ai_assistant,
    generate_description,
    generate_specifications,
    generate_service_listing,
)

urlpatterns = [
    path('chat/',                          ai_assistant),
    # Alias. Same view, same contract — the live frontend and mobile clients
    # keep using /api/chat/ with no redeploy.
    path('assistant/chat/',                ai_assistant),
    # Conversation history — list, reopen, delete.
    path('chat/sessions/',                 list_sessions),
    path('chat/sessions/<str:session_id>/', session_detail),
    path('ai/generate-description/',       generate_description),
    path('ai/generate-specifications/',    generate_specifications),
    path('ai/generate-service-listing/',   generate_service_listing),
]
