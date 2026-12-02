"""Developer command line for the scaling proof (off unless DEV_TOOLS_ENABLED).

    python -m alc.devtools burst --count 50   # insert and queue 50 synthetic burst mails
    python -m alc.devtools remove             # delete every burst mail
    python -m alc.devtools status             # queue depth and burst counts, as JSON

Burst mail is invented German text from templates (alc.domain.burst), marked simulated
and load_test; the worker categorises it with a stand-in and never starts a Conversation
for it, so a burst costs no language-model calls and sends nothing. Output is counts only.
In the cluster run it in the scheduler pod, which is always there and has database and
queue access: `kubectl exec deploy/alc-scheduler -- python -m alc.devtools burst --count 50`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from typing import TextIO

from alc.config import Settings
from alc.domain.burst import MAX_BURST, burst_mails
from alc.logging import get_logger
from alc.queue import MAX_DELIVER, dedup_id

log = get_logger(__name__)

CLI_ACTOR = "devtools-cli"
REFUSED = (
    "Developer tools are switched off here (DEV_TOOLS_ENABLED is not true); "
    "burst mail can only be sent or removed where they are on."
)


def _count(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("a whole number") from None
    if not 1 <= n <= MAX_BURST:
        raise argparse.ArgumentTypeError(f"between 1 and {MAX_BURST}")
    return n


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m alc.devtools")
    sub = parser.add_subparsers(dest="command", required=True)
    burst = sub.add_parser("burst", help="insert and queue synthetic burst mail")
    burst.add_argument("--count", type=_count, required=True)
    sub.add_parser("remove", help="delete every burst mail")
    sub.add_parser("status", help="queue depth and burst counts as JSON")
    return parser


async def publish_burst(ids, queue) -> int:
    """Queue each new burst mail; stop at the first failure (the sweep queues the rest)."""
    queued = 0
    if not queue:
        return queued
    for mail_id in ids:
        try:
            await queue.publish_mail(mail_id, dedup_id=dedup_id(mail_id, 0))
        except Exception as exc:
            log.warning("burst_publish_failed", error=type(exc).__name__, queued=queued)
            break
        queued += 1
    return queued


async def run(argv, *, settings: Settings, burst, queue, out: TextIO) -> int:
    args = _parser().parse_args(argv)
    queue = queue or None

    def emit(data: dict) -> None:
        out.write(json.dumps(data) + "\n")

    if args.command in ("burst", "remove") and not settings.dev_tools_enabled:
        out.write(REFUSED + "\n")
        return 2
    if args.command == "burst":
        mails = [m for m, _ in burst_mails(args.count, datetime.now(UTC))]
        ids = await burst.insert(mails, actor=CLI_ACTOR)
        queued = await publish_burst(ids, queue)
        log.info("burst_mail_sent", count=len(ids), queued=queued, actor=CLI_ACTOR)
        emit({"sent": len(ids), "queued": queued})
        return 0
    if args.command == "remove":
        deleted = await burst.remove(actor=CLI_ACTOR)
        log.info("burst_mail_removed", deleted=deleted, actor=CLI_ACTOR)
        emit({"deleted": deleted})
        return 0
    stats = await burst.stats(max_deliver=MAX_DELIVER)
    depth = redelivered = None
    if queue is not None:
        try:
            depth = await queue.depth()
            redelivered = await queue.redelivered()
        except Exception as exc:
            log.warning("queue_status_failed", error=type(exc).__name__)
    emit(
        {
            "pending": depth.pending if depth else None,
            "ack_pending": depth.ack_pending if depth else None,
            "redelivered": redelivered,
            "burst_total": stats.total,
            "burst_classified": stats.classified,
            "burst_unclassified": stats.unclassified,
            "burst_over_max_deliver": stats.over_limit,
            "burst_in_conversation": stats.in_conversation,
            "max_deliver": MAX_DELIVER,
        }
    )
    return 0


async def _main(argv) -> int:
    from alc.config import get_settings
    from alc.db.scaling import SqlBurstMail
    from alc.db.session import make_engine, make_sessionmaker
    from alc.queue import JetStreamQueue

    settings = get_settings()
    engine = make_engine(settings.database_url)
    queue = JetStreamQueue(settings.nats_url)
    try:
        try:
            await queue.connect()
        except Exception as exc:
            log.warning("queue_connect_failed", error=type(exc).__name__)
            queue = None
        return await run(
            argv,
            settings=settings,
            burst=SqlBurstMail(make_sessionmaker(engine)),
            queue=queue,
            out=sys.stdout,
        )
    finally:
        if queue is not None:
            await queue.close()
        await engine.dispose()


def main(argv=None) -> int:
    import logging

    import structlog

    from alc.logging import configure_logging

    # stdout carries the command's JSON result; logs go to stderr.
    configure_logging("devtools")
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler):
            handler.setStream(sys.stderr)
    return asyncio.run(_main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
