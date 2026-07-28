"""
Conversation subject continuity.

The bug these guard against: ask about hotel rooms, say "a cheap option", and
the assistant answers about books. Left to itself the model re-derives the
subject from truncated prose every turn and drifts. The subject is now recorded
on the session and fed back as an instruction.

Two failure modes are equally bad, so both are tested:
  * drifting off subject on a refinement, and
  * sticking to the old subject when the shopper genuinely changes topic.

    python manage.py test --settings=config.test_settings assistant
"""
from __future__ import annotations

from django.test import TestCase

from chat import agent
from chat.models import ChatSession


class SubjectExtractionTests(TestCase):
    """A stored subject must be the product, not how it was narrowed."""

    def test_refinement_words_are_stripped(self):
        self.assertEqual(agent._subject_from_query('cheap hotel room'), 'hotel room')
        self.assertEqual(agent._subject_from_query('cheapest phone'), 'phone')
        self.assertEqual(agent._subject_from_query('a better blender'), 'blender')
        self.assertEqual(agent._subject_from_query('other options for shoes'), 'shoes')

    def test_prices_and_noise_are_dropped(self):
        self.assertEqual(agent._subject_from_query('hotel room under 50000'), 'hotel room')
        self.assertEqual(agent._subject_from_query('I need a laptop'), 'laptop')

    def test_meaningful_qualifiers_survive(self):
        """Only refinement words go — real descriptors are part of the subject."""
        self.assertEqual(
            agent._subject_from_query('hotel room in Kigali'), 'hotel room kigali',
        )
        self.assertEqual(agent._subject_from_query('Philips blender'), 'philips blender')

    def test_a_pure_refinement_yields_nothing(self):
        """"cheaper option" names no product, so it must not overwrite the subject."""
        self.assertEqual(agent._subject_from_query('a cheaper option'), '')
        self.assertEqual(agent._subject_from_query('anything else?'), '')


class SubjectMemoryTests(TestCase):
    def setUp(self):
        self.session = ChatSession.objects.create()

    def _record(self, query, tool='search_products'):
        return agent.record_subject(
            self.session, [{'tool': tool, 'arguments': {'query': query}}],
        )

    def test_subject_is_persisted_and_read_back(self):
        self._record('hotel room in Kigali')
        self.session.refresh_from_db()
        self.assertEqual(agent.remembered_subject(self.session), 'hotel room kigali')

    def test_a_refinement_does_not_overwrite_the_subject(self):
        """The reported bug: 'cheap option' must not become the new subject."""
        self._record('hotel room')
        self._record('cheap option')
        self.session.refresh_from_db()
        self.assertEqual(agent.remembered_subject(self.session), 'hotel room')

    def test_a_real_new_subject_does_overwrite(self):
        """Sticking too hard is its own bug — a genuine topic change must win."""
        self._record('hotel room')
        self._record('books')
        self.session.refresh_from_db()
        self.assertEqual(agent.remembered_subject(self.session), 'books')

    def test_non_search_tools_leave_the_subject_alone(self):
        """compare/list_categories refine what we already know."""
        self._record('hotel room')
        agent.record_subject(self.session, [{'tool': 'compare_products', 'arguments': {}}])
        agent.record_subject(self.session, [{'tool': 'list_categories', 'arguments': {}}])
        self.session.refresh_from_db()
        self.assertEqual(agent.remembered_subject(self.session), 'hotel room')

    def test_no_session_is_harmless(self):
        """The trace command runs sessionless."""
        self.assertEqual(agent.remembered_subject(None), '')
        self.assertEqual(agent.record_subject(None, [{'tool': 'search_products'}]), '')

    def test_existing_preferences_are_preserved(self):
        """preferences is shared with other extracted prefs — don't clobber it."""
        self.session.preferences = {'budget': 50000}
        self.session.save(update_fields=['preferences'])
        self._record('hotel room')
        self.session.refresh_from_db()
        self.assertEqual(self.session.preferences['budget'], 50000)
        self.assertEqual(self.session.preferences['subject'], 'hotel room')


class SubjectPromptTests(TestCase):
    """How the subject reaches the model matters as much as storing it."""

    def test_note_names_the_subject_and_forbids_switching(self):
        note = agent._subject_note('hotel room')
        self.assertIn('hotel room', note)
        self.assertIn('different', note.lower())

    def test_subject_goes_in_the_leading_system_prompt(self):
        """Not as a system turn after the history.

        Mistral rejects that with 400 "Unexpected role 'system' after role
        'assistant'", which would silently drop those models out of the pool.
        """
        from unittest import mock

        session = ChatSession.objects.create(preferences={'subject': 'hotel room'})
        captured = {}

        def fake_run_completion(messages, **kwargs):
            captured['messages'] = messages
            return mock.Mock(text='ok', tool_calls=[], credential=None,
                             attempt=1, latency_ms=1)

        specs = [{'type': 'function',
                  'function': {'name': 'search_products', 'description': '',
                               'parameters': {'type': 'object', 'properties': {}}}}]

        with mock.patch('chat.mcp_client.get_tool_specs', return_value=specs), \
             mock.patch('assistant.router.run_completion', side_effect=fake_run_completion):
            agent.run_turn(
                'a cheap option', session=session, language='en',
                history=[{'role': 'user', 'content': 'hotel rooms'},
                         {'role': 'assistant', 'content': 'Here are some rooms.'}],
            )

        messages = captured['messages']
        self.assertEqual(messages[0]['role'], 'system')
        self.assertIn('hotel room', messages[0]['content'])
        # Exactly one system message, and it is first.
        self.assertEqual([m['role'] for m in messages].count('system'), 1)
        self.assertEqual(messages[-1]['role'], 'user')
