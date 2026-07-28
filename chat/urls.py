from django.urls import path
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
    path('ai/generate-description/',       generate_description),
    path('ai/generate-specifications/',    generate_specifications),
    path('ai/generate-service-listing/',   generate_service_listing),
]
