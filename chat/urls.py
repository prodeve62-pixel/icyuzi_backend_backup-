from django.urls import path
from .views import (
    ai_assistant,
    generate_description,
    generate_specifications,
    generate_service_listing,
)

urlpatterns = [
    path('chat/',                          ai_assistant),
    path('ai/generate-description/',       generate_description),
    path('ai/generate-specifications/',    generate_specifications),
    path('ai/generate-service-listing/',   generate_service_listing),
]
