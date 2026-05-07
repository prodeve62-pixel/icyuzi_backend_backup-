from django.urls import path
from .views import ai_assistant, generate_description

urlpatterns = [
    path('chat/', ai_assistant),
    path('ai/generate-description/', generate_description),
]
