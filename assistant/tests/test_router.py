"""
Router failover tests.

The behaviour that matters: when one credential hits a rate limit, the shopper
must not see it. These tests force 429s and assert the request is served by the
next credential, that a bad key is taken out of rotation permanently, and that
an exhausted pool degrades to a friendly response rather than an error.

    python manage.py test --settings=config.test_settings assistant
"""
from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from assistant import router
from assistant.models import AIProviderCredential, AIRequestLog


# ─── Fakes ─────────────────────────────────────────────────────────────── #

class FakeRateLimitError(Exception):
    """Stands in for openai.RateLimitError (status 429)."""
    status_code = 429


class FakeAuthError(Exception):
    status_code = 401


class FakeNotFoundError(Exception):
    """Model retired or not entitled to this key."""
    status_code = 404


class FakeTimeout(Exception):
    pass


def _completion(text='Hello from the assistant.', tool_calls=None):
    """Minimal object graph matching what the OpenAI SDK returns."""
    message = mock.Mock()
    message.content = text
    message.tool_calls = tool_calls or []
    choice = mock.Mock()
    choice.message = message
    completion = mock.Mock()
    completion.choices = [choice]
    completion.usage = mock.Mock(prompt_tokens=10, completion_tokens=20)
    return completion


class ScriptedClients:
    """Builds fake clients whose behaviour is scripted per model name.

    Patched over `router.build_client`, so the router's real selection,
    cooldown and logging logic runs unchanged — only the network call is faked.
    """

    def __init__(self, behaviour: dict):
        self.behaviour = behaviour
        self.calls: list[str] = []

    def __call__(self, credential, **kwargs):
        model = credential.model_name
        outcome = self.behaviour.get(model, _completion())

        def create(**_kwargs):
            self.calls.append(model)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        client = mock.Mock()
        client.chat.completions.create = create
        return client


MESSAGES = [{'role': 'user', 'content': 'find me a phone'}]


class RouterFailoverTests(TestCase):
    def setUp(self):
        self.primary = AIProviderCredential.objects.create(
            provider='nvidia', model_name='model-a', api_key='key-a', priority=10,
        )
        self.secondary = AIProviderCredential.objects.create(
            provider='nvidia', model_name='model-b', api_key='key-b', priority=20,
        )
        self.tertiary = AIProviderCredential.objects.create(
            provider='nvidia', model_name='model-c', api_key='key-c', priority=30,
        )

    def test_rate_limited_credential_fails_over_to_the_next(self):
        """A 429 on the first credential must be invisible to the caller."""
        clients = ScriptedClients({'model-a': FakeRateLimitError('429 Too Many Requests')})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        # The caller got a normal answer from the second credential.
        self.assertEqual(result.text, 'Hello from the assistant.')
        self.assertEqual(result.credential.pk, self.secondary.pk)
        self.assertEqual(result.attempt, 2)
        self.assertEqual(clients.calls, ['model-a', 'model-b'])

        # The rate-limited one is parked and counted.
        self.primary.refresh_from_db()
        self.assertIsNotNone(self.primary.cooldown_until)
        self.assertTrue(self.primary.is_cooling_down())
        self.assertEqual(self.primary.rate_limit_hits, 1)
        self.assertTrue(self.primary.is_active, 'a 429 must not deactivate a good key')

        # The successful one is credited.
        self.secondary.refresh_from_db()
        self.assertEqual(self.secondary.request_count, 1)
        self.assertIsNotNone(self.secondary.last_used_at)

    def test_failover_walks_the_whole_pool(self):
        """Consecutive 429s keep walking until something answers."""
        clients = ScriptedClients({
            'model-a': FakeRateLimitError('429'),
            'model-b': FakeRateLimitError('429'),
        })

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.assertEqual(result.credential.pk, self.tertiary.pk)
        self.assertEqual(result.attempt, 3)
        self.assertEqual(clients.calls, ['model-a', 'model-b', 'model-c'])

    def test_cooling_down_credentials_are_skipped(self):
        """A credential still inside its cooldown is not tried at all."""
        AIProviderCredential.objects.filter(pk=self.primary.pk).update(
            cooldown_until=timezone.now() + timedelta(seconds=60),
        )
        clients = ScriptedClients({})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.assertNotIn('model-a', clients.calls)
        self.assertEqual(result.credential.pk, self.secondary.pk)

    def test_expired_cooldown_returns_to_rotation(self):
        """Once the cooldown passes, the credential is usable again."""
        AIProviderCredential.objects.filter(pk=self.primary.pk).update(
            cooldown_until=timezone.now() - timedelta(seconds=1),
        )
        clients = ScriptedClients({})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.assertEqual(result.credential.pk, self.primary.pk)

    def test_all_credentials_busy_raises_for_the_caller_to_degrade(self):
        """Every credential rate limited → AllCredentialsBusy, not a leaked error."""
        clients = ScriptedClients({
            'model-a': FakeRateLimitError('429'),
            'model-b': FakeRateLimitError('429'),
            'model-c': FakeRateLimitError('429'),
        })

        with mock.patch.object(router, 'build_client', clients):
            with self.assertRaises(router.AllCredentialsBusy):
                router.run_completion(MESSAGES)

        self.assertEqual(len(clients.calls), 3, 'every credential should be tried once')
        for cred in AIProviderCredential.objects.all():
            self.assertTrue(cred.is_cooling_down())
            self.assertTrue(cred.is_active, 'rate limits are temporary, not fatal')

        # A second request while everything is parked must not call out at all.
        clients2 = ScriptedClients({})
        with mock.patch.object(router, 'build_client', clients2):
            with self.assertRaises(router.AllCredentialsBusy):
                router.run_completion(MESSAGES)
        self.assertEqual(clients2.calls, [])

    def test_empty_pool_raises_busy(self):
        AIProviderCredential.objects.all().delete()
        with self.assertRaises(router.AllCredentialsBusy):
            router.run_completion(MESSAGES)

    def test_auth_error_deactivates_the_credential(self):
        """A bad key can't recover on its own — take it out of rotation."""
        clients = ScriptedClients({'model-a': FakeAuthError('401 Unauthorized')})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.primary.refresh_from_db()
        self.assertFalse(self.primary.is_active)
        self.assertEqual(result.credential.pk, self.secondary.pk)

    def test_retired_model_deactivates_the_credential(self):
        """404/410 is permanent for that model — don't retry it forever."""
        clients = ScriptedClients({'model-a': FakeNotFoundError('404 model not found')})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.primary.refresh_from_db()
        self.assertFalse(self.primary.is_active)
        self.assertEqual(result.credential.pk, self.secondary.pk)

    def test_transient_error_gets_a_short_cooldown_not_deactivation(self):
        clients = ScriptedClients({'model-a': FakeTimeout('Request timed out.')})

        with mock.patch.object(router, 'build_client', clients):
            router.run_completion(MESSAGES)

        self.primary.refresh_from_db()
        self.assertTrue(self.primary.is_active)
        self.assertTrue(self.primary.is_cooling_down())
        self.assertEqual(self.primary.consecutive_failures, 1)

    def test_empty_response_fails_over(self):
        """A reply with no text and no tool calls is useless — try the next one."""
        clients = ScriptedClients({'model-a': _completion(text='')})

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES)

        self.assertEqual(result.credential.pk, self.secondary.pk)

    def test_round_robin_spreads_load_within_a_priority_tier(self):
        """Equal-priority credentials rotate, so no single rate bucket is hammered."""
        AIProviderCredential.objects.all().update(priority=10)
        clients = ScriptedClients({})

        with mock.patch.object(router, 'build_client', clients):
            for _ in range(3):
                router.run_completion(MESSAGES)

        self.assertEqual(sorted(clients.calls), ['model-a', 'model-b', 'model-c'],
                         'each credential should serve once before any serves twice')

    def test_prefer_pins_a_credential_for_later_rounds_of_one_turn(self):
        """Within a turn we stay on the credential that already answered."""
        clients = ScriptedClients({})

        with mock.patch.object(router, 'build_client', clients):
            first = router.run_completion(MESSAGES)
            second = router.run_completion(MESSAGES, prefer=first.credential)

        self.assertEqual(second.credential.pk, first.credential.pk)

    def test_tool_capable_filter_skips_models_that_cannot_call_tools(self):
        AIProviderCredential.objects.filter(pk=self.primary.pk).update(supports_tools=False)
        clients = ScriptedClients({})
        tools = [{'type': 'function', 'function': {'name': 'search_products',
                                                   'description': '', 'parameters': {}}}]

        with mock.patch.object(router, 'build_client', clients):
            result = router.run_completion(MESSAGES, tools=tools)

        self.assertNotIn('model-a', clients.calls)
        self.assertEqual(result.credential.pk, self.secondary.pk)

        # ...but it is still available for a plain, tool-free reply.
        clients2 = ScriptedClients({})
        with mock.patch.object(router, 'build_client', clients2):
            plain = router.run_completion(MESSAGES)
        self.assertEqual(plain.credential.pk, self.primary.pk)

    def test_every_attempt_is_logged_for_the_operator(self):
        """The failover path must be reconstructable after the fact."""
        clients = ScriptedClients({'model-a': FakeRateLimitError('429')})

        with mock.patch.object(router, 'build_client', clients):
            router.run_completion(MESSAGES)

        logs = list(AIRequestLog.objects.order_by('attempt'))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].outcome, AIRequestLog.OUTCOME_RATE_LIMITED)
        self.assertEqual(logs[0].credential_id, self.primary.pk)
        self.assertEqual(logs[1].outcome, AIRequestLog.OUTCOME_OK)
        self.assertEqual(logs[1].credential_id, self.secondary.pk)


class ErrorClassificationTests(TestCase):
    """Providers report rate limits inconsistently; all forms must be caught."""

    def test_status_code_429(self):
        self.assertEqual(
            router.classify_error(FakeRateLimitError('boom')),
            AIRequestLog.OUTCOME_RATE_LIMITED,
        )

    def test_rate_limit_in_message_without_a_status_code(self):
        self.assertEqual(
            router.classify_error(Exception('Error: rate limit exceeded for this model')),
            AIRequestLog.OUTCOME_RATE_LIMITED,
        )

    def test_quota_wording_counts_as_rate_limited(self):
        self.assertEqual(
            router.classify_error(Exception('You exceeded your current quota')),
            AIRequestLog.OUTCOME_RATE_LIMITED,
        )

    def test_end_of_life_wording_is_permanent(self):
        self.assertEqual(
            router.classify_error(Exception("The model has reached its end of life")),
            router.PERMANENT_MODEL_FAILURE,
        )

    def test_unknown_error_is_a_plain_error(self):
        self.assertEqual(
            router.classify_error(Exception('socket hang up')),
            AIRequestLog.OUTCOME_ERROR,
        )


class MaskedKeyTests(TestCase):
    """The raw key must never be reproducible from anything we display."""

    def test_key_is_masked(self):
        cred = AIProviderCredential.objects.create(
            provider='nvidia', model_name='m', api_key='nvapi-abcdefghijklmnopqrstuvwxyz',
        )
        self.assertNotIn('defghijklmnopqrstuv', cred.masked_key)
        self.assertTrue(cred.masked_key.startswith('nvapi-'))
        self.assertTrue(cred.masked_key.endswith('wxyz'))

    def test_short_key_is_fully_hidden(self):
        cred = AIProviderCredential.objects.create(
            provider='nvidia', model_name='m', api_key='short',
        )
        self.assertEqual(cred.masked_key, '••••')

    def test_str_does_not_leak_the_key(self):
        cred = AIProviderCredential.objects.create(
            provider='nvidia', model_name='m', api_key='nvapi-abcdefghijklmnopqrstuvwxyz',
        )
        self.assertNotIn('nvapi-abcdefghijklmnopqrstuvwxyz', str(cred))
