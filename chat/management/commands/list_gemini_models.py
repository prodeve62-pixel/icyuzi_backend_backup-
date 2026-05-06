"""
Diagnostic helper: print every Gemini model your GEMINI_API_KEY can use,
grouped by which generation method they support (generateContent vs.
embedContent).

Useful when Google retires a model name and chat starts returning the
offline fallback:

    railway run python manage.py list_gemini_models

Pick a name from the list, then either:
  * set GEMINI_MODEL / GEMINI_EMBED_MODEL on Railway to override, or
  * patch the default in chat/views.py (chat) and chat/search.py (embed).
"""
import os

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "List Gemini models the configured API key can call."

    def handle(self, *args, **options):
        api_key = os.environ.get('GEMINI_API_KEY')
        if not api_key:
            self.stderr.write(self.style.ERROR(
                'GEMINI_API_KEY is not set.'
            ))
            return

        try:
            import google.generativeai as genai
        except ImportError:
            self.stderr.write(self.style.ERROR(
                'google-generativeai is not installed.'
            ))
            return

        genai.configure(api_key=api_key)
        try:
            models = list(genai.list_models())
        except Exception as exc:
            self.stderr.write(self.style.ERROR(f'list_models failed: {exc}'))
            return

        chat_models = []
        embed_models = []
        for m in models:
            methods = set(getattr(m, 'supported_generation_methods', []) or [])
            if 'generateContent' in methods:
                chat_models.append(m.name)
            if 'embedContent' in methods:
                embed_models.append(m.name)

        self.stdout.write(self.style.SUCCESS('Chat / generateContent models:'))
        for name in sorted(chat_models):
            self.stdout.write(f'  {name}')

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS('Embedding / embedContent models:'))
        for name in sorted(embed_models):
            self.stdout.write(f'  {name}')
