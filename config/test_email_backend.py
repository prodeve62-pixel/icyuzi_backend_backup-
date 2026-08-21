"""Tests for ResendEmailBackend's payload construction.

The backend only ever sent `message.body`, so every EmailMultiAlternatives —
order confirmations, shop links, performance reports, the new-arrivals digest —
was delivered as plain text and the HTML part was silently discarded. These
tests pin the fix: when an HTML alternative exists it must reach Resend.
"""

from unittest.mock import patch

from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.test import SimpleTestCase, override_settings


class _Response:
    ok = True
    status_code = 200
    text = ''


def _captured_payload(message):
    """Send one message through the backend and return the Resend payload."""
    from config.email_backend import ResendEmailBackend

    with patch('config.email_backend.requests.post', return_value=_Response()) as post:
        ResendEmailBackend()._send_one(message, 'test-key')
    return post.call_args.kwargs['json']


@override_settings(RESEND_API_KEY='test-key', DEFAULT_FROM_EMAIL='Icyuzi <info@icyuzi.rw>')
class ResendPayloadTests(SimpleTestCase):

    def _multipart(self):
        message = EmailMultiAlternatives(
            subject='New arrivals', body='Plain text version',
            from_email='Icyuzi <info@icyuzi.rw>', to=['shopper@test.rw'],
        )
        message.attach_alternative('<h1>Rich version</h1>', 'text/html')
        return message

    def test_html_alternative_is_sent(self):
        payload = _captured_payload(self._multipart())
        self.assertEqual(payload['html'], '<h1>Rich version</h1>')

    def test_plain_text_is_kept_alongside_the_html(self):
        """Text-only readers and spam scoring both want the text part."""
        payload = _captured_payload(self._multipart())
        self.assertEqual(payload['text'], 'Plain text version')

    def test_a_plain_message_sends_only_text(self):
        message = EmailMessage(subject='Hi', body='Just text',
                               from_email='a@b.rw', to=['c@d.rw'])
        payload = _captured_payload(message)
        self.assertEqual(payload['text'], 'Just text')
        self.assertNotIn('html', payload)

    def test_an_html_content_subtype_message_still_works(self):
        """The pre-existing path for `content_subtype = 'html'` is untouched."""
        message = EmailMessage(subject='Hi', body='<p>Body</p>',
                               from_email='a@b.rw', to=['c@d.rw'])
        message.content_subtype = 'html'
        payload = _captured_payload(message)
        self.assertEqual(payload['html'], '<p>Body</p>')
        self.assertNotIn('text', payload)

    def test_a_non_html_alternative_is_ignored(self):
        message = EmailMultiAlternatives(subject='Hi', body='Text',
                                         from_email='a@b.rw', to=['c@d.rw'])
        message.attach_alternative('{"a": 1}', 'application/json')
        payload = _captured_payload(message)
        self.assertNotIn('html', payload)

    def test_recipients_and_subject_are_forwarded(self):
        payload = _captured_payload(self._multipart())
        self.assertEqual(payload['to'], ['shopper@test.rw'])
        self.assertEqual(payload['subject'], 'New arrivals')
