from django.urls import path
from .views import ai_assistant

urlpatterns = [
    path('chat/', ai_assistant),
]
