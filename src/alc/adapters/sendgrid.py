"""Mail adapter: Agent Replies through SendGrid v3 `mail/send` (plain httpx, no SDK).

This is one of the two Real writes ADR-0004 allows, and its guard lives here, where no
caller can go around it:

- The intended recipient (the Sender) is never a recipient. Every reply goes to the first
  address of MAIL_ALLOWLIST, and the body starts with a banner naming the intended one.
- With an empty or invalid allowlist, without MAIL_FROM or without an API key the adapter
  refuses: nothing is sent, the reply is `refused`, and SendGrid is shown degraded.
- The final payload is checked before it leaves: exactly one `to` address, from the
  allowlist, no `cc`, `bcc` or custom headers. CR/LF in the subject or the intended
  address cannot add header lines.
- Reply-To is the mailbox, so answers come back to it; click and open tracking are off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from alc.adapters import may_have_left
from alc.domain.replies import banner
from alc.logging import get_logger
from alc.ports import StatusStore
from alc.status import components as c

log = get_logger(__name__)

SENDGRID_URL = "https://api.sendgrid.com/v3/mail/send"
TIMEOUT_SECONDS = 20.0
MAX_SUBJECT = 200
_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


def is_address(value: str) -> bool:
    """A plain mail address, as the whole string (a trailing newline does not pass)."""
    return _ADDRESS.fullmatch(value) is not None


_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class GuardViolation(Exception):
    """The payload would reach a non-allowlisted address. Never sent."""


@dataclass(frozen=True, slots=True)
class OutgoingReply:
    intended_recipient: str | None
    subject: str
    body: str


@dataclass(frozen=True, slots=True)
class SendResult:
    state: str  # sent | refused | failed | unconfirmed (may have left: never resent)
    intended_recipient: str | None
    actual_recipient: str | None
    subject: str
    body_text: str
    provider_message_id: str | None = None
    status_code: int | None = None
    reason: str = ""


def parse_allowlist(value: str) -> list[str]:
    return [a.strip() for a in re.split(r"[,;\s]+", value or "") if a.strip()]


def single_line(value: str | None, limit: int) -> str:
    return " ".join(_CONTROL.sub(" ", value or "").split())[:limit]


def _assert_allowlisted(payload: dict, allowlist: list[str]) -> None:
    allowed = {a.lower() for a in allowlist}
    recipients = []
    for p in payload.get("personalizations", []):
        if set(p) - {"to"}:
            raise GuardViolation("only `to` recipients are allowed")
        recipients.extend(r.get("email", "") for r in p.get("to", []))
    if len(recipients) != 1 or recipients[0].lower() not in allowed:
        raise GuardViolation("recipient not allowlisted")
    if "headers" in payload or set(payload) - {
        "personalizations",
        "from",
        "reply_to",
        "subject",
        "content",
        "tracking_settings",
    }:
        raise GuardViolation("unexpected payload field")


class SendGridMailSender:
    def __init__(
        self,
        *,
        api_key: str,
        mail_from: str,
        allowlist: str,
        reply_to: str,
        status: StatusStore,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._mail_from = (mail_from or "").strip()
        self._allowlist = parse_allowlist(allowlist)
        self._reply_to = (reply_to or "").strip()
        self._status = status
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_SECONDS))

    async def aclose(self) -> None:
        await self._http.aclose()

    def refusal(self) -> str | None:
        """Why every reply would be refused right now, or None."""
        if not self._api_key:
            return "not configured"
        if not self._allowlist:
            return "Allowlist empty"
        if not is_address(self._allowlist[0]):
            return "Allowlist invalid"
        if not self._mail_from or not is_address(self._mail_from):
            return "Sender address missing"
        return None

    async def report_readiness(self) -> None:
        reason = self.refusal()
        if reason:
            await self._status.report(
                c.SENDGRID, c.SINGLETON, "degraded", f"Reply refused ({reason})", ok=False
            )

    async def send(self, reply: OutgoingReply) -> SendResult:
        intended = single_line(reply.intended_recipient, 254) or None
        subject = single_line(reply.subject, MAX_SUBJECT)
        body = f"{banner(intended or 'unknown')}\n\n{reply.body}"
        reason = self.refusal()
        if reason:
            await self._status.report(
                c.SENDGRID, c.SINGLETON, "degraded", f"Reply refused ({reason})", ok=False
            )
            log.warning("agent_reply_refused", reason=reason)
            return SendResult("refused", intended, None, subject, body, reason=reason)

        actual = self._allowlist[0]
        payload: dict = {
            "personalizations": [{"to": [{"email": actual}]}],
            "from": {"email": self._mail_from},
            "subject": subject,
            "content": [{"type": "text/plain", "value": body}],
            "tracking_settings": {
                "click_tracking": {"enable": False, "enable_text": False},
                "open_tracking": {"enable": False},
            },
        }
        if self._reply_to and is_address(self._reply_to):
            payload["reply_to"] = {"email": self._reply_to}
        _assert_allowlisted(payload, self._allowlist)

        try:
            response = await self._http.post(
                SENDGRID_URL, headers={"Authorization": f"Bearer {self._api_key}"}, json=payload
            )
        except httpx.HTTPError as exc:
            why = type(exc).__name__
            if may_have_left(exc):
                # The request may have reached SendGrid: never sent again (review O8).
                await self._status.report(
                    c.SENDGRID, c.SINGLETON, "offline", f"Last reply unconfirmed ({why})", ok=False
                )
                log.warning("agent_reply_unconfirmed", error=why)
                return SendResult("unconfirmed", intended, actual, subject, body, reason=why)
            await self._status.report(
                c.SENDGRID, c.SINGLETON, "offline", f"Last reply failed ({why})", ok=False
            )
            log.warning("agent_reply_failed", error=why)
            return SendResult("failed", intended, actual, subject, body, reason=why)
        if response.status_code not in (200, 202):
            why = f"HTTP {response.status_code}"
            await self._status.report(
                c.SENDGRID, c.SINGLETON, "offline", f"Last reply failed ({why})", ok=False
            )
            log.warning("agent_reply_failed", status_code=response.status_code)
            return SendResult(
                "failed",
                intended,
                actual,
                subject,
                body,
                status_code=response.status_code,
                reason=why,
            )
        await self._status.report(c.SENDGRID, c.SINGLETON, "online", "Last reply sent")
        message_id = response.headers.get("X-Message-Id")
        log.info("agent_reply_sent", status_code=response.status_code)
        return SendResult(
            "sent",
            intended,
            actual,
            subject,
            body,
            provider_message_id=single_line(message_id, 200) or None,
            status_code=response.status_code,
        )
