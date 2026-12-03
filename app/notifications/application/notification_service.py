"""
Notification Application Service.

Coordinates:
1. Notification creation and persistence
2. Template rendering
3. Dispatching to the appropriate provider (SMS, WhatsApp, Email)
4. Recording send attempts and status changes
5. Retry handling with exponential backoff
"""
from __future__ import annotations

import time
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.events.handlers.base import HandlerContext
from app.notifications.domain.enums import (
    AttemptStatus,
    NotificationChannel,
    NotificationStatus,
)
from app.notifications.domain.models import Notification
from app.notifications.domain.value_objects import DeliveryResult, NotificationRequest, Recipient
from app.providers.factory import (
    get_email_provider,
    get_sms_provider,
    get_whatsapp_provider,
)

logger = get_logger(__name__)


_DEDUP_TTL_SECONDS = 24 * 60 * 60
# Templates whose notifications are scoped to a business object (voucher/gift id
# passed as ``booking_id``) rather than to a single event, so that the same gift
# republished under a new event_id still produces exactly one message per recipient.
_OBJECT_SCOPED_PREFIXES = ("voucher/", "gifts/")


class NotificationService:
    """Orchestrates notification dispatch, persistence, and delivery audit."""

    # In-memory deduplication claims (key -> monotonic expiry timestamp).
    # Survives DB session rollbacks when a handler partially fails after sending,
    # while PostgreSQL `notifications` table serves as the persistent check.
    _claims: dict[str, float] = {}

    def __init__(self, ctx: HandlerContext) -> None:
        self._ctx = ctx

    @classmethod
    def clear_dedup_claims(cls) -> None:
        """Clear in-memory deduplication claims (used by test fixtures)."""
        cls._claims.clear()

    @staticmethod
    def _dedup_key(req: NotificationRequest) -> str:
        template = req.template_name or ""
        scope = (
            req.booking_id
            if req.booking_id and template.startswith(_OBJECT_SCOPED_PREFIXES)
            else req.event_id
        )
        return (
            f"notif_sent:{template}:{req.recipient.channel.value}:"
            f"{req.recipient.address}:{scope}"
        )

    async def _claim(self, key: str, req: NotificationRequest | None = None) -> bool | None:
        """Claim the right to send. True=claimed, False=duplicate."""
        now = time.monotonic()
        # Prune expired keys
        expired = [k for k, exp in self._claims.items() if exp <= now]
        for k in expired:
            self._claims.pop(k, None)

        if key in self._claims:
            return False

        # Also check PostgreSQL notifications table if a real repository is attached
        if req is not None:
            try:
                from app.notifications.infrastructure.repositories import NotificationRepository

                repo = getattr(self._ctx, "notification_repo", None)
                if isinstance(repo, NotificationRepository):
                    template = req.template_name or ""
                    is_object_scoped = bool(req.booking_id and template.startswith(_OBJECT_SCOPED_PREFIXES))
                    already_sent = await repo.has_sent_notification(
                        channel=req.recipient.channel.value,
                        recipient=req.recipient.address,
                        template_name=req.template_name,
                        booking_id=req.booking_id if is_object_scoped else None,
                        event_id=None if is_object_scoped else req.event_id,
                    )
                    if already_sent:
                        self._claims[key] = now + _DEDUP_TTL_SECONDS
                        return False
            except Exception as exc:  # noqa: BLE001
                logger.debug("notification_dedup_db_check_skipped", error=str(exc))

        self._claims[key] = now + _DEDUP_TTL_SECONDS
        return True

    @classmethod
    async def _release(cls, key: str) -> None:
        cls._claims.pop(key, None)

    @staticmethod
    def _apply_channel_override(req: NotificationRequest) -> NotificationRequest:
        """Apply global ``NOTIFICATION_CHANNEL`` env override for mobile channels.

        - ``sms``      -> routes all SMS/WhatsApp notifications through SMS
        - ``whatsapp`` -> routes all SMS/WhatsApp notifications through WhatsApp
        - ``auto``     -> preserves the handler's chosen channel
        Email notifications and requests with ``force_channel=True`` are untouched.
        """
        if req.force_channel or req.recipient.channel == NotificationChannel.EMAIL:
            return req

        mode = (get_settings().NOTIFICATION_CHANNEL or "auto").strip().lower()
        if mode == "sms" and req.recipient.channel == NotificationChannel.WHATSAPP:
            logger.info(
                "notification_channel_overridden",
                from_channel="whatsapp",
                to_channel="sms",
                template=req.template_name,
                recipient=req.recipient.masked_address,
            )
            return NotificationRequest(
                event_id=req.event_id,
                recipient=Recipient(
                    channel=NotificationChannel.SMS,
                    address=req.recipient.address,
                    name=req.recipient.name,
                    language=req.recipient.language,
                ),
                template_name=req.template_name,
                template_context=req.template_context,
                subject=req.subject,
                customer_id=req.customer_id,
                booking_id=req.booking_id,
                correlation_id=req.correlation_id,
                wa_template_name=None,
                wa_template_language=None,
                wa_template_components=None,
                force_channel=req.force_channel,
            )

        if mode == "whatsapp" and req.recipient.channel == NotificationChannel.SMS:
            logger.info(
                "notification_channel_overridden",
                from_channel="sms",
                to_channel="whatsapp",
                template=req.template_name,
                recipient=req.recipient.masked_address,
            )
            return NotificationRequest(
                event_id=req.event_id,
                recipient=Recipient(
                    channel=NotificationChannel.WHATSAPP,
                    address=req.recipient.address,
                    name=req.recipient.name,
                    language=req.recipient.language,
                ),
                template_name=req.template_name,
                template_context=req.template_context,
                subject=req.subject,
                customer_id=req.customer_id,
                booking_id=req.booking_id,
                correlation_id=req.correlation_id,
                wa_template_name=req.wa_template_name,
                wa_template_language=req.wa_template_language,
                wa_template_components=req.wa_template_components,
                force_channel=req.force_channel,
            )

        return req

    async def send(self, req: NotificationRequest) -> Notification:
        """Send a notification at most once per (template, channel, recipient, scope).

        Uses an in-memory TTL claim plus a PostgreSQL `notifications` check so that
        even if a handler fails after sending and rolls back the DB session, SQS
        redeliveries will not re-send the same SMS/WhatsApp message.
        """
        if req.recipient.channel == NotificationChannel.EMAIL:
            settings = get_settings()
            if settings.SKIP_SENDING_EMIAL or settings.SKIP_SENDING_EMAIL or not settings.EMAIL_ENABLED:
                logger.info(
                    "email_notification_skipped",
                    template=req.template_name,
                    channel=req.recipient.channel.value,
                    recipient=req.recipient.masked_address,
                    event_id=req.event_id,
                    reason="SKIP_SENDING_EMIAL is True",
                )
                return Notification(
                    event_id=req.event_id,
                    channel=req.recipient.channel.value,
                    recipient=req.recipient.address,
                    template_name=req.template_name,
                    status=NotificationStatus.CANCELLED.value,
                )

        req = self._apply_channel_override(req)

        key = self._dedup_key(req)
        claimed = await self._claim(key, req)
        if claimed is False:
            logger.info(
                "notification_duplicate_suppressed",
                template=req.template_name,
                channel=req.recipient.channel.value,
                recipient=req.recipient.masked_address,
                event_id=req.event_id,
            )
            # Transient (unpersisted) record flagged SENT so callers don't fall back to another channel.
            return Notification(
                event_id=req.event_id,
                channel=req.recipient.channel.value,
                recipient=req.recipient.address,
                template_name=req.template_name,
                status=NotificationStatus.SENT.value,
            )

        try:
            notification = await self._send_impl(req)
        except Exception:
            if claimed:
                await self._release(key)
            raise

        if claimed and notification.status not in (
            NotificationStatus.SENT.value,
            NotificationStatus.DELIVERED.value,
        ):
            # Delivery failed — allow a later retry to send.
            await self._release(key)
        return notification

    async def _send_impl(self, req: NotificationRequest) -> Notification:
        """Create and dispatch a notification.

        Args:
            req: NotificationRequest containing recipient, template, and context.

        Returns:
            The created and updated Notification ORM instance.
        """
        channel = req.recipient.channel
        settings = get_settings()

        # Determine active provider name
        provider_name: str
        if channel == NotificationChannel.SMS:
            provider_name = settings.SMS_PROVIDER
        elif channel == NotificationChannel.WHATSAPP:
            provider_name = settings.WHATSAPP_PROVIDER
        elif channel == NotificationChannel.EMAIL:
            provider_name = settings.EMAIL_PROVIDER if (settings.EMAIL_ENABLED and not (settings.SKIP_SENDING_EMIAL or settings.SKIP_SENDING_EMAIL)) else "stub"
        else:
            provider_name = "unknown"

        # 1. Create Notification record in DB
        notification = await self._ctx.notification_repo.create(
            event_id=req.event_id,
            channel=channel.value,
            recipient=req.recipient.address,
            recipient_name=req.recipient.name or None,
            template_name=req.template_name,
            subject=req.subject or None,
            customer_id=req.customer_id,
            booking_id=req.booking_id,
            correlation_id=req.correlation_id,
            provider=provider_name,
        )

        await self._ctx.notification_repo.update_status(
            notification,
            status=NotificationStatus.PROCESSING,
            reason="Dispatching to provider",
        )

        # 2. Render Template
        is_html = (channel == NotificationChannel.EMAIL)
        try:
            if req.template_name in ("raw", "direct", "sms/direct") and "raw_body" in req.template_context:
                rendered_body = str(req.template_context["raw_body"])
            else:
                rendered_body = self._ctx.renderer.render(
                    req.template_name,
                    lang=req.recipient.language,
                    context=req.template_context,
                    is_html=is_html,
                )
        except Exception as exc:
            logger.exception(
                "Template rendering failed",
                template=req.template_name,
                recipient=req.recipient.masked_address,
                error=str(exc),
            )
            await self._ctx.notification_repo.update_status(
                notification,
                status=NotificationStatus.FAILED,
                reason=f"Template rendering failed: {exc}",
            )
            return notification

        # 3. Dispatch to Provider with retry
        attempt_number = 1
        max_attempts = settings.NOTIFICATION_MAX_RETRIES + 1

        while attempt_number <= max_attempts:
            attempt = await self._ctx.attempt_repo.create(
                notification_id=notification.id,
                provider=provider_name,
                attempt_number=attempt_number,
            )

            start_time = time.monotonic()
            result: DeliveryResult

            try:
                if channel == NotificationChannel.SMS:
                    sms_prov = get_sms_provider()
                    result = await sms_prov.send_sms(
                        to=req.recipient.address,
                        body=rendered_body,
                    )
                elif channel == NotificationChannel.WHATSAPP:
                    wa_prov = get_whatsapp_provider()
                    # Use a Meta template message when wa_template_name is set;
                    # otherwise fall back to free-form text (24-h window only).
                    _wa_tpl_lang = (
                        req.wa_template_language
                        or req.recipient.language
                        or "ar"
                    )
                    result = await wa_prov.send_message(
                        to=req.recipient.address,
                        body=rendered_body,
                        template_name=req.wa_template_name or None,
                        template_language=_wa_tpl_lang if req.wa_template_name else None,
                        template_components=list(req.wa_template_components) if req.wa_template_components else [],
                    )
                elif channel == NotificationChannel.EMAIL:
                    email_prov = get_email_provider()
                    subject = req.subject or self._ctx.renderer.render_subject(
                        req.template_name,
                        lang=req.recipient.language,
                        context=req.template_context,
                    ) or "Notification from USHSPA"
                    result = await email_prov.send_email(
                        to=req.recipient.address,
                        subject=subject,
                        html_body=rendered_body,
                        text_body=rendered_body,
                    )
                else:
                    result = DeliveryResult.fail(
                        error_code="UNSUPPORTED_CHANNEL",
                        error_message=f"Unsupported channel {channel}",
                        is_retryable=False,
                    )

            except Exception as exc:  # noqa: BLE001
                result = DeliveryResult.fail(
                    error_code="UNHANDLED_EXCEPTION",
                    error_message=str(exc),
                    is_retryable=True,
                )

            latency_ms = int((time.monotonic() - start_time) * 1000)

            # Record Attempt Outcome
            if result.success:
                raw_resp = (
                    dict(result.raw_response)
                    if isinstance(result.raw_response, dict)
                    else {"raw": result.raw_response}
                )
                # Persist rendered body on WhatsApp attempts so async Meta 'failed'
                # webhooks can trigger an SMS fallback with the exact message text.
                if channel == NotificationChannel.WHATSAPP and rendered_body:
                    raw_resp["_fallback_sms_body"] = rendered_body
                await self._ctx.attempt_repo.mark_success(
                    attempt,
                    provider_message_id=result.provider_message_id,
                    provider_response=raw_resp,
                    latency_ms=latency_ms,
                )
                await self._ctx.notification_repo.update_status(
                    notification,
                    status=NotificationStatus.SENT,
                    reason=f"Successfully sent via {provider_name}",
                )
                logger.info(
                    "Notification delivered successfully",
                    notification_id=notification.id,
                    channel=channel.value,
                    provider=provider_name,
                    attempt=attempt_number,
                )
                return notification
            else:
                raw_resp = result.raw_response if isinstance(result.raw_response, dict) else {"raw": result.raw_response}
                await self._ctx.attempt_repo.mark_failed(
                    attempt,
                    error_code=result.error_code,
                    error_message=result.error_message,
                    provider_response=raw_resp,
                    is_retryable=result.is_retryable,
                    latency_ms=latency_ms,
                )

                if result.is_retryable and attempt_number < max_attempts:
                    await self._ctx.notification_repo.increment_retry(notification)
                    await self._ctx.notification_repo.update_status(
                        notification,
                        status=NotificationStatus.RETRYING,
                        reason=f"Attempt {attempt_number} failed: {result.error_message}. Retrying...",
                    )
                    attempt_number += 1
                    import asyncio
                    delay = min(
                        settings.NOTIFICATION_RETRY_BASE_DELAY * (2 ** (attempt_number - 1)),
                        settings.NOTIFICATION_RETRY_MAX_DELAY,
                    )
                    await asyncio.sleep(delay)
                else:
                    await self._ctx.notification_repo.update_status(
                        notification,
                        status=NotificationStatus.FAILED,
                        reason=f"Delivery failed on attempt {attempt_number}: {result.error_message}",
                    )
                    logger.warning(
                        "Notification delivery failed permanently",
                        notification_id=notification.id,
                        channel=channel.value,
                        provider=provider_name,
                        attempts=attempt_number,
                        error=result.error_message,
                    )
                    break

        return notification
