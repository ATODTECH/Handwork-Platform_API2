"""
Email through Resend's HTTP API (https://resend.com/docs/api-reference/emails/send-email).

`ResendEmailBackend` is the Django email backend, so `send_mail` and `EmailMessage` go through
Resend. Views send with `send_email`, which doesn't hold up the response: it sends on a
background thread unless `EMAIL_IN_BACKGROUND` is off (tests).
"""
import base64
import logging
import re
import threading
from email.utils import formataddr, parseaddr
from html import escape

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger('main')

API_URL = "https://api.resend.com/emails"
TIMEOUT_SECONDS = 10


SENDER_NAME = "HandWorkExpert"


def sender():
    """Who emails come from, e.g. "HandWorkExpert <support@handworkexpert.com>", so inboxes show the brand
    rather than "support". A name already in DEFAULT_FROM_EMAIL is kept."""
    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    return settings.DEFAULT_FROM_EMAIL if name else formataddr((SENDER_NAME, address))


class ResendError(Exception):
    """Resend refused the email or couldn't be reached"""


def _payload(message):
    payload = {
        "from": message.from_email or sender(),
        "to": message.to,
        "subject": message.subject,
        "text": message.body,
    }
    html = next((content for content, mimetype in getattr(message, "alternatives", []) if mimetype == "text/html"), None)
    if html:
        payload["html"] = html
    if message.cc:
        payload["cc"] = message.cc
    if message.bcc:
        payload["bcc"] = message.bcc
    if message.reply_to:
        payload["reply_to"] = message.reply_to
    if message.attachments:
        payload["attachments"] = [
            {"filename": filename, "content": base64.b64encode(content).decode("ascii"), "content_type": content_type}
            for filename, content, content_type in message.attachments
        ]
    return payload


class ResendEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            try:
                self._send(message)
                sent += 1
            except ResendError:
                if not self.fail_silently:
                    raise
        return sent

    def _send(self, message):
        if not settings.RESEND_API_KEY:
            raise ResendError("RESEND_API_KEY isn't set")
        try:
            resp = requests.post(
                API_URL,
                json=_payload(message),
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
                timeout=TIMEOUT_SECONDS,
            )
        except requests.RequestException as error:
            logger.error(f"Resend couldn't be reached for '{message.subject}': {error}")
            raise ResendError(str(error)) from error
        if resp.status_code >= 400:
            logger.error(f"Resend refused '{message.subject}' ({resp.status_code}): {resp.text[:500]}")
            raise ResendError(resp.text)
        logger.info(f"Email '{message.subject}' sent to {', '.join(message.to)} (Resend id {resp.json().get('id')})")


def _deliver(message):
    try:
        message.send()
    except Exception as error:
        logger.error(f"Failed to send '{message.subject}' to {', '.join(message.to)}: {error}")


def greeting(user):
    """How an email opens: not every account has a first name"""
    name = (user.first_name or "").strip()
    return f"Hi {name}," if name else "Hi,"


LOGO_URL = "https://res.cloudinary.com/dkoi9zeli/image/upload/v1797611734/email-logo_tzlbcb.png"
SITE_URL = "https://www.handworkexpert.com"
SUPPORT_EMAIL = "support@handworkexpert.com"
WHATSAPP_URL = "https://wa.me/2349167869172"
WHATSAPP_DISPLAY = "0916 786 9172"

NAVY = "#172153"
ORANGE = "#F56F46"
INK = "#292626"
MUTED = "#667185"

_URL = re.compile(r"https?://[^\s<>\"']+[^\s<>\"'.,;:!?)]")
_PARAGRAPH = "margin:0 0 18px;"
_CODE_BOX = (
    f"background:#FEF1EC;border:1px solid #F9C3B2;border-radius:12px;padding:16px 28px;font-size:32px;"
    f"font-weight:700;letter-spacing:8px;color:{ORANGE};font-family:Consolas,Menlo,monospace;"
)


def _inline(text):
    """Escape one paragraph, keep its line breaks and turn web addresses into orange links"""
    parts, last = [], 0
    for match in _URL.finditer(text):
        url = match.group(0)
        parts.append(escape(text[last:match.start()]))
        parts.append(f'<a href="{escape(url)}" style="color:{ORANGE};text-decoration:underline;">{escape(url)}</a>')
        last = match.end()
    parts.append(escape(text[last:]))
    return "".join(parts).replace("\n", "<br>")


def _code_box(code):
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 18px;"><tr>'
            f'<td style="{_CODE_BOX}">{escape(code)}</td></tr></table>')


def _body(text, code):
    """Paragraphs from the plain text; the paragraph holding `code` shows it in the orange box"""
    blocks = []
    for paragraph in (p.strip() for p in text.split("\n\n")):
        if not paragraph:
            continue
        if code and code in paragraph:
            before, _, after = paragraph.partition(code)
            if before.strip():
                blocks.append(f'<p style="{_PARAGRAPH}">{_inline(before.strip())}</p>')
            blocks.append(_code_box(code))
            if after.strip(" .\n"):
                blocks.append(f'<p style="{_PARAGRAPH}">{_inline(after.strip())}</p>')
        else:
            blocks.append(f'<p style="{_PARAGRAPH}">{_inline(paragraph)}</p>')
    return "".join(blocks)


def branded_html(subject, text, code=None):
    """
    The HandWorkExpert email layout around a plain-text message: a navy header with the logo, the message on a
    white card (blank lines split paragraphs) and a footer with how to reach us. Inline styles and tables only,
    so it holds up in Gmail and Outlook. `code` (e.g. a reset code) is shown large in an orange box.
    """
    link = f"color:{ORANGE};text-decoration:none;"
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(subject)}</title></head>
<body style="margin:0;padding:0;background:#F4F5F9;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F4F5F9;"><tr><td align="center" style="padding:32px 16px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#FFFFFF;border-radius:16px;overflow:hidden;font-family:Inter,Segoe UI,Arial,Helvetica,sans-serif;">
<tr><td style="background:{NAVY};padding:28px 32px;border-bottom:4px solid {ORANGE};">
<a href="{SITE_URL}" style="text-decoration:none;"><img src="{LOGO_URL}" width="153" height="48" alt="HandWorkExpert" style="display:block;border:0;width:153px;height:48px;"></a>
</td></tr>
<tr><td style="padding:36px 32px 18px;color:{INK};font-size:16px;line-height:1.65;">{_body(text, code)}</td></tr>
<tr><td style="background:#F8F9FC;border-top:1px solid #EAECF0;padding:24px 32px;color:{MUTED};font-size:13px;line-height:1.6;">
<p style="margin:0 0 6px;font-weight:600;color:{NAVY};">HandWorkExpert &middot; Lagos, Nigeria</p>
<p style="margin:0;"><a href="mailto:{SUPPORT_EMAIL}" style="{link}">{SUPPORT_EMAIL}</a> &nbsp;&middot;&nbsp;
<a href="{WHATSAPP_URL}" style="{link}">WhatsApp {WHATSAPP_DISPLAY}</a> &nbsp;&middot;&nbsp;
<a href="{SITE_URL}" style="{link}">handworkexpert.com</a></p>
</td></tr>
</table>
</td></tr></table>
</body>
</html>"""


def send_email(to, subject, text, html=None, reply_to=None, attachments=(), code=None):
    """
    Send one email without waiting for it; failures are logged, never raised. `reply_to`: where a reply goes.
    `attachments`: (filename, bytes, content type) for each file. Unless `html` is given, the HTML part is
    `text` in the branded layout, with `code` (e.g. a reset code) highlighted; `text` still goes as plain text.
    """
    message = EmailMultiAlternatives(subject=subject, body=text, from_email=sender(), to=[to],
                                     reply_to=[reply_to] if reply_to else None)
    message.attach_alternative(html or branded_html(subject, text, code), "text/html")
    for filename, content, content_type in attachments:
        message.attach(filename, content, content_type)
    if settings.EMAIL_IN_BACKGROUND:
        threading.Thread(target=_deliver, args=(message,), daemon=True).start()
    else:
        _deliver(message)
