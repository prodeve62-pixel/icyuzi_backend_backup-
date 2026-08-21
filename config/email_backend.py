"""
Resend HTTP email backend for Django.

Resend uses a REST API (port 443) instead of SMTP, which is required on
Railway where outbound port 587 is blocked (Errno 101).

Drop-in replacement for django.core.mail.backends.smtp.EmailBackend —
send_mail() / EmailMessage.send() call sites need no changes.
"""

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend


_RESEND_ENDPOINT = 'https://api.resend.com/emails'


class ResendEmailBackend(BaseEmailBackend):
    """Send email via the Resend HTTP API."""

    def open(self):
        pass

    def close(self):
        pass

    def send_messages(self, email_messages):
        api_key = getattr(settings, 'RESEND_API_KEY', None)
        if not api_key:
            if self.fail_silently:
                return 0
            raise RuntimeError('RESEND_API_KEY is not set — cannot send email via Resend.')

        sent = 0
        for message in email_messages:
            try:
                self._send_one(message, api_key)
                sent += 1
            except Exception as exc:
                if not self.fail_silently:
                    raise
                import logging
                logging.getLogger('django.core.mail').warning(
                    'Resend send failed for %s: %s', message.to, exc
                )
        return sent

    def _send_one(self, message, api_key):
        # Build the "to" list — EmailMessage.to is already a list
        to = list(message.to)
        if not to:
            return

        payload = {
            'from': message.from_email,
            'to': to,
            'subject': message.subject,
        }

        # Determine content type.
        #
        # EmailMultiAlternatives keeps the plain-text body on `.body` and the
        # HTML in `.alternatives`. Sending only `.body` is why every templated
        # email — order confirmations, shop links, performance reports, the
        # new-arrivals digest — arrived as plain text with no images: the HTML
        # part was built, attached, and then dropped here.
        #
        # Send both when both exist. Resend picks the right part per client,
        # and the text part is what plain-text readers and spam scoring want.
        if hasattr(message, 'content_subtype') and message.content_subtype == 'html':
            payload['html'] = message.body
        else:
            payload['text'] = message.body

        for content, mimetype in getattr(message, 'alternatives', None) or []:
            if mimetype == 'text/html':
                payload['html'] = content
                break

        # CC / BCC
        if message.cc:
            payload['cc'] = list(message.cc)
        if message.bcc:
            payload['bcc'] = list(message.bcc)

        # Reply-To
        if message.reply_to:
            payload['reply_to'] = list(message.reply_to)

        response = requests.post(
            _RESEND_ENDPOINT,
            json=payload,
            headers={
                'Authorization': f'Bearer {api_key}',
                'Content-Type': 'application/json',
            },
            timeout=10,
        )

        if not response.ok:
            raise RuntimeError(
                f'Resend API error {response.status_code}: {response.text}'
            )
