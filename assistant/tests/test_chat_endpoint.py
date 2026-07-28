"""
End-to-end tests for POST /api/chat/.

Two guarantees this file exists to protect:

  1. **The shopper never sees a raw error.** Whatever fails — the credential
     pool exhausted, MCP down, the agent throwing — the endpoint returns 200
     with a usable answer from the rule-based fallback.

  2. **The response never reveals which model, provider or key was used.**
     Every assertion here checks the serialised body, because that's what
     actually reaches the browser.

    python manage.py test --settings=config.test_settings assistant
"""
from __future__ import annotations

import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from assistant.models import AIProviderCredential
from assistant.router import AllCredentialsBusy
from chat import agent
from chat.models import ChatMessage, ChatSession

CHAT_URL = '/api/chat/'
ALIAS_URL = '/api/assistant/chat/'

# Every string that must never appear in a response body.
LEAK_MARKERS = [
    'nvidia', 'nvapi', 'groq', 'deepseek', 'gemini', 'openai',
    'glm-5.2', 'llama', 'mistral', 'credential', 'api_key', 'model_name',
]


def _post(client, url=CHAT_URL, **body):
    body.setdefault('message', 'find me a phone')
    return client.post(url, data=json.dumps(body), content_type='application/json')


class ResponseContractTests(TestCase):
    """The response shape the live frontend already depends on."""

    def test_returns_the_expected_keys(self):
        response = _post(self.client)
        self.assertEqual(response.status_code, 200)
        for key in ('text', 'products', 'shops', 'suggestions', 'corrected_query',
                    'session_id', 'language', 'intent', 'assistant_busy'):
            self.assertIn(key, response.json(), f'missing response key: {key}')

    def test_empty_message_is_rejected(self):
        response = _post(self.client, message='   ')
        self.assertEqual(response.status_code, 400)

    def test_alias_route_behaves_identically(self):
        response = _post(self.client, url=ALIAS_URL)
        self.assertEqual(response.status_code, 200)
        self.assertIn('text', response.json())

    def test_session_is_created_and_reused(self):
        first = _post(self.client).json()
        session_id = first['session_id']
        self.assertTrue(ChatSession.objects.filter(pk=session_id).exists())

        second = _post(self.client, session_id=session_id, message='what about cheaper?').json()
        self.assertEqual(second['session_id'], session_id)
        self.assertEqual(ChatMessage.objects.filter(session_id=session_id).count(), 4)

    def test_anonymous_users_are_supported(self):
        """The widget is on every page — login is not required."""
        response = _post(self.client)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(ChatSession.objects.get(pk=response.json()['session_id']).user_id)


class NoModelLeakTests(TestCase):
    """Requirement 1 of the brief: the user never learns which model ran."""

    def setUp(self):
        AIProviderCredential.objects.create(
            provider='nvidia', model_name='z-ai/glm-5.2',
            api_key='nvapi-secret-key-value-abcdefg', priority=10,
        )

    def _assert_clean(self, response):
        body = response.content.decode().lower()
        for marker in LEAK_MARKERS:
            self.assertNotIn(marker, body, f'response leaked {marker!r}')

    def test_normal_reply_reveals_nothing(self):
        self._assert_clean(_post(self.client))

    def test_busy_reply_reveals_nothing(self):
        with mock.patch.object(agent, 'run_turn', side_effect=AllCredentialsBusy('pool empty')):
            self._assert_clean(_post(self.client))

    def test_crash_reply_reveals_nothing(self):
        with mock.patch.object(agent, 'run_turn', side_effect=RuntimeError('boom')):
            self._assert_clean(_post(self.client))


class DegradationTests(TestCase):
    """Requirement 2: it keeps working when the pool is exhausted."""

    def test_all_credentials_busy_still_answers(self):
        """AllCredentialsBusy must become a friendly 200, never a 5xx."""
        with mock.patch.object(agent, 'run_turn', side_effect=AllCredentialsBusy('all cooling down')):
            response = _post(self.client)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['assistant_busy'])
        self.assertTrue(data['text'].strip(), 'a busy response still needs readable text')

    def test_mcp_unavailable_falls_back_without_flagging_busy(self):
        """No MCP is a capability gap, not a rate-limit — the shopper is not 'busy'."""
        with mock.patch.object(agent, 'run_turn',
                               side_effect=agent.AgentUnavailable('no MCP tools')):
            response = _post(self.client)

        data = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(data['assistant_busy'])
        self.assertTrue(data['text'].strip())

    def test_unexpected_agent_error_never_500s(self):
        with mock.patch.object(agent, 'run_turn', side_effect=RuntimeError('kaboom')):
            response = _post(self.client)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['text'].strip())

    def test_agent_cards_without_prose_get_a_busy_message(self):
        """If the pool dies mid-turn we keep the cards and say so honestly."""
        turn = agent.AgentTurn(
            text='',
            products=[{'id': 1, 'name': 'Tecno Spark', 'price_formatted': '145,000 RWF'}],
        )
        with mock.patch.object(agent, 'run_turn', return_value=turn):
            response = _post(self.client)

        data = response.json()
        self.assertTrue(data['assistant_busy'])
        self.assertTrue(data['text'].strip())
        self.assertEqual(len(data['products']), 1, 'retrieved cards must not be discarded')

    def test_kinyarwanda_busy_message_is_translated(self):
        with mock.patch.object(agent, 'run_turn', side_effect=AllCredentialsBusy('busy')):
            response = _post(self.client, message='Nshaka telefoni', language='rw')

        data = response.json()
        self.assertEqual(data['language'], 'rw')
        self.assertTrue(data['text'].strip())


class AgentPathTests(TestCase):
    """When the agent succeeds, its output is what the shopper gets."""

    def test_agent_result_is_surfaced(self):
        turn = agent.AgentTurn(
            text='Here are two phones under your budget.',
            products=[{'id': 7, 'name': 'Tecno Spark 20', 'price_formatted': '145,000 RWF'}],
            shops=[{'id': 3, 'shop_name': 'Elie Tech Rwanda'}],
            tool_calls=[{'tool': 'search_products', 'arguments': {}, 'found': 2, 'error': False}],
            rounds=2,
        )
        with mock.patch.object(agent, 'run_turn', return_value=turn):
            data = _post(self.client).json()

        self.assertEqual(data['text'], 'Here are two phones under your budget.')
        self.assertEqual(data['products'][0]['id'], 7)
        self.assertEqual(data['shops'][0]['id'], 3)
        self.assertFalse(data['assistant_busy'])
        # The legacy `intent` envelope stays populated for existing consumers.
        self.assertEqual(data['intent']['intent'], 'product_search')

    def test_compare_tool_maps_to_the_compare_intent(self):
        turn = agent.AgentTurn(
            text='Comparison done.',
            tool_calls=[{'tool': 'compare_products', 'arguments': {}, 'found': 2, 'error': False}],
        )
        with mock.patch.object(agent, 'run_turn', return_value=turn):
            data = _post(self.client).json()

        self.assertEqual(data['intent']['intent'], 'product_compare')

    def test_assistant_turn_is_persisted(self):
        turn = agent.AgentTurn(text='Saved reply.')
        with mock.patch.object(agent, 'run_turn', return_value=turn):
            session_id = _post(self.client).json()['session_id']

        messages = ChatMessage.objects.filter(session_id=session_id).order_by('created_at')
        self.assertEqual([m.role for m in messages], ['user', 'assistant'])
        self.assertEqual(messages[1].content, 'Saved reply.')
