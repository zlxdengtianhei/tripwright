"""Handing one email to a mail server. Nothing here logs an address or what an email says."""
from __future__ import annotations

import contextlib
import logging
import smtplib
import socket
import ssl
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

log = logging.getLogger("tripwright.mail")
TLS_FROM_THE_START = frozenset({465, 2465})  # RFC 8314 gives 465; 2465 is the usual second door where a host blocks it


class MailError(RuntimeError):
    """The server did not confirm that it took the email. It may still have it."""


class NotMailed(MailError):
    """The server surely does not have the email: it was not reached, or it said no."""


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    html: str


class SmtpMailer:
    """Always over TLS: from the first byte on the ports made for that, by STARTTLS on every other port."""

    def __init__(self, host: str, port: int, username: str, password: str, sender: str, *, timeout: float = 10) -> None:
        self.host, self._port, self._username, self._password = host, port, username, password
        self._sender, self._timeout = sender, timeout
        self._domain = parseaddr(sender)[1].partition("@")[2]
        if not self._domain:
            raise ValueError("The sender of the emails is not an email address")

    def send(self, email: Email) -> None:
        """Blocks on the network. Raises MailError when the server did not say that it took the email."""
        message = EmailMessage(policy=policy.default.clone(cte_type="7bit"))  # not every server on the way passes Chinese on as it is
        message["From"], message["To"], message["Subject"] = self._sender, email.to, email.subject
        message["Date"], message["Message-ID"] = formatdate(), make_msgid(domain=self._domain)
        message["Auto-Submitted"] = "auto-generated"  # RFC 3834: an out-of-office program does not answer this
        message.set_content(email.text)
        message.add_alternative(email.html, subtype="html")
        try:
            smtp = self._signed_in()
        except (OSError, smtplib.SMTPException) as error:
            raise self._failed(NotMailed, error) from None
        try:
            smtp.send_message(message)
        except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused) as error:
            raise self._failed(NotMailed, error) from None
        except (OSError, smtplib.SMTPException) as error:
            raise self._failed(MailError, error) from None
        finally:
            with contextlib.suppress(OSError, smtplib.SMTPException):
                smtp.quit()

    def _signed_in(self) -> smtplib.SMTP:
        tls = ssl.create_default_context()
        if self._port in TLS_FROM_THE_START:
            smtp = smtplib.SMTP_SSL(self.host, self._port, timeout=self._timeout, context=tls)
        else:
            smtp = smtplib.SMTP(self.host, self._port, timeout=self._timeout)
        try:
            if self._port not in TLS_FROM_THE_START:
                smtp.starttls(context=tls)
            smtp.login(self._username, self._password)
        except BaseException:
            smtp.close()
            raise
        return smtp

    @staticmethod
    def _failed(kind: type[MailError], error: Exception) -> MailError:
        """What the server says can repeat the address, so only its number is passed on."""
        refused = next(iter(error.recipients.values())) if isinstance(error, smtplib.SMTPRecipientsRefused) else [getattr(error, "smtp_code", "")]
        log.error("an email was not sent: %s %s", type(error).__name__, refused[0])
        return kind(type(error).__name__)


def domain_exists(domain: str) -> bool:
    """False only when the DNS says there is no such name. No answer, or a name without an address, may still take mail."""
    try:
        socket.getaddrinfo(domain, 25, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        return error.errno != socket.EAI_NONAME
    return True
