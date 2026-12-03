"""
Meta WhatsApp webhook processing service.

Handles incoming callbacks from Meta WhatsApp Cloud API:
- Status updates (sent, delivered, read, failed)
- Inbound customer messages (text, interactive, button, etc.)
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.masking import mask_phone
from app.core.config import get_settings
from app.core.logging import get_logger
from app.notifications.domain.enums import (
    AttemptStatus,
    NotificationChannel,
    NotificationStatus,
)
from app.notifications.infrastructure.repositories import (
    InboundMessageRepository,
    NotificationAttemptRepository,
    NotificationRepository,
)
from app.providers.factory import get_sms_provider

logger = get_logger(__name__)


class WhatsAppWebhookService:
    """Service to process Meta WhatsApp Cloud API webhook callbacks."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.attempt_repo = NotificationAttemptRepository(db)
        self.notification_repo = NotificationRepository(db)
        self.inbound_repo = InboundMessageRepository(db)

    async def process_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Parse and process the full Meta WhatsApp webhook payload.

        Returns summary stats of processed events.
        """
        object_type = payload.get("object")
        if object_type != "whatsapp_business_account":
            logger.info("Ignored non-whatsapp_business_account callback", object_type=object_type)
            return {"status": "ignored", "reason": "not_whatsapp_business_account"}

        processed_statuses = 0
        processed_messages = 0
        sms_fallbacks_triggered = 0

        entries = payload.get("entry", [])
        for entry in entries:
            changes = entry.get("changes", [])
            for change in changes:
                if change.get("field") != "messages":
                    continue

                value = change.get("value", {})
                metadata = value.get("metadata", {})
                phone_number_id = metadata.get("phone_number_id")

                # 1. Process delivery statuses (sent, delivered, read, failed)
                statuses = value.get("statuses", [])
                for status_item in statuses:
                    updated, fallback_sent = await self._process_status(status_item)
                    if updated:
                        processed_statuses += 1
                    if fallback_sent:
                        sms_fallbacks_triggered += 1

                # 2. Process inbound customer messages
                messages = value.get("messages", [])
                contacts_map: dict[str, str | None] = {}
                for contact in value.get("contacts", []):
                    wa_id = contact.get("wa_id")
                    if wa_id:
                        contacts_map[wa_id] = contact.get("profile", {}).get("name")

                for msg_item in messages:
                    created = await self._process_inbound_message(
                        msg_item,
                        contacts=contacts_map,
                        phone_number_id=phone_number_id,
                    )
                    if created:
                        processed_messages += 1

        await self.db.flush()
        return {
            "status": "success",
            "processed_statuses": processed_statuses,
            "processed_messages": processed_messages,
            "sms_fallbacks_triggered": sms_fallbacks_triggered,
        }

    @staticmethod
    def _parse_webhook_timestamp(ts_raw: Any) -> str:
        """Convert Meta Unix epoch timestamp string into an ISO-8601 UTC string."""
        try:
            if ts_raw is not None and str(ts_raw).strip():
                return datetime.fromtimestamp(int(str(ts_raw).strip()), tz=timezone.utc).isoformat()
        except Exception:
            pass
        return datetime.now(tz=timezone.utc).isoformat()

    @staticmethod
    def _merge_webhook_metadata(
        existing_resp: Any,
        *,
        status_name: str,
        status_item: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a fresh dict merging Meta webhook delivery metadata into provider_response."""
        merged: dict[str, Any] = dict(existing_resp) if isinstance(existing_resp, dict) else {}
        ts_iso = WhatsAppWebhookService._parse_webhook_timestamp(status_item.get("timestamp"))
        merged["webhook_status"] = status_name
        merged["webhook_timestamp"] = ts_iso
        merged["webhook_recipient_id"] = status_item.get("recipient_id")
        if status_item.get("conversation"):
            merged["webhook_conversation"] = status_item.get("conversation")
        if status_item.get("pricing"):
            merged["webhook_pricing"] = status_item.get("pricing")
        if status_name == "delivered":
            merged["delivered_at"] = ts_iso
        elif status_name == "read":
            merged["read_at"] = ts_iso
        elif status_name == "failed":
            merged["failed_at"] = ts_iso
            merged["webhook_errors"] = status_item.get("errors", [])
        if extra:
            merged.update(extra)
        return merged

    async def _process_status(self, status_item: dict[str, Any]) -> tuple[bool, bool]:
        """Process a single status callback event.

        Returns:
            ``(updated, sms_fallback_triggered)``
        """
        message_id = status_item.get("id")
        status_name = (status_item.get("status") or "").lower()
        recipient_id = status_item.get("recipient_id")

        if not message_id or not status_name:
            return False, False

        attempt = await self.attempt_repo.get_by_provider_message_id(message_id)
        if not attempt:
            logger.info(
                "Received WhatsApp status for unknown provider_message_id",
                provider_message_id=message_id,
                status=status_name,
                recipient=mask_phone(recipient_id or ""),
            )
            return False, False

        notification = await self.notification_repo.get_by_id(attempt.notification_id)
        if not notification:
            return False, False

        logger.info(
            "Processing WhatsApp message status transition",
            provider_message_id=message_id,
            notification_id=notification.id,
            current_status=notification.status,
            new_status=status_name,
        )

        existing_resp = attempt.provider_response if isinstance(attempt.provider_response, dict) else {}

        if status_name == "delivered":
            # Only transition forward (do not downgrade READ -> DELIVERED or duplicate DELIVERED)
            if notification.status not in (
                NotificationStatus.READ.value,
                NotificationStatus.DELIVERED.value,
            ):
                await self.notification_repo.update_status(
                    notification,
                    status=NotificationStatus.DELIVERED,
                    reason="Meta WhatsApp delivery status: delivered",
                )
            attempt.status = AttemptStatus.SUCCESS.value
            attempt.provider_response = self._merge_webhook_metadata(
                existing_resp,
                status_name="delivered",
                status_item=status_item,
            )
            await self.db.flush()
            return True, False

        elif status_name == "read":
            if notification.status != NotificationStatus.READ.value:
                await self.notification_repo.update_status(
                    notification,
                    status=NotificationStatus.READ,
                    reason="Meta WhatsApp delivery status: read",
                )
            attempt.status = AttemptStatus.SUCCESS.value
            attempt.provider_response = self._merge_webhook_metadata(
                existing_resp,
                status_name="read",
                status_item=status_item,
            )
            await self.db.flush()
            return True, False

        elif status_name == "failed":
            errors = status_item.get("errors", [])
            error_code = None
            error_message = "WhatsApp message delivery failed"
            if errors:
                err_dict = errors[0]
                error_code = str(err_dict.get("code", "")) or None
                parts = [
                    str(err_dict.get("title") or "").strip(),
                    str(err_dict.get("message") or "").strip(),
                    str((err_dict.get("error_data") or {}).get("details") or "").strip(),
                ]
                combined = " — ".join(dict.fromkeys(p for p in parts if p))
                if combined:
                    error_message = combined

            merged_resp = self._merge_webhook_metadata(
                existing_resp,
                status_name="failed",
                status_item=status_item,
            )

            await self.attempt_repo.mark_failed(
                attempt,
                error_code=error_code,
                error_message=error_message,
                provider_response=merged_resp,
                is_retryable=False,
            )
            if notification.status != NotificationStatus.FAILED.value:
                await self.notification_repo.update_status(
                    notification,
                    status=NotificationStatus.FAILED,
                    reason=f"Meta WhatsApp delivery failed ({error_code or 'unknown'}): {error_message}",
                )

            fallback_body = existing_resp.get("_fallback_sms_body")
            fallback_sent, fallback_notif_id = await self._trigger_sms_fallback(
                notification=notification,
                fallback_body=fallback_body,
                error_code=error_code,
                error_message=error_message,
            )
            if fallback_sent or fallback_notif_id:
                attempt.provider_response = {
                    **merged_resp,
                    "sms_fallback_triggered": fallback_sent,
                    "sms_fallback_notification_id": fallback_notif_id,
                }
                await self.db.flush()
            return True, fallback_sent

        elif status_name == "sent":
            if notification.status in (
                NotificationStatus.PROCESSING.value,
                NotificationStatus.QUEUED.value,
                NotificationStatus.CREATED.value,
            ):
                await self.notification_repo.update_status(
                    notification,
                    status=NotificationStatus.SENT,
                    reason="Meta WhatsApp delivery status: sent",
                )
            attempt.provider_response = self._merge_webhook_metadata(
                existing_resp,
                status_name="sent",
                status_item=status_item,
            )
            await self.db.flush()
            return True, False

        return False, False

    async def _trigger_sms_fallback(
        self,
        *,
        notification: Any,
        fallback_body: str | None,
        error_code: str | None,
        error_message: str,
    ) -> tuple[bool, str | None]:
        """Send an SMS fallback when Meta reports an asynchronous WhatsApp delivery failure."""
        if notification.channel != NotificationChannel.WHATSAPP.value:
            return False, None

        recipient_phone = (notification.recipient or "").strip()
        if not recipient_phone:
            return False, None

        sms_body = (fallback_body or "").strip()
        if not sms_body:
            logger.warning(
                "whatsapp_async_fallback_skipped_no_body",
                notification_id=notification.id,
                template_name=notification.template_name,
                recipient=mask_phone(recipient_phone),
            )
            return False, None

        # Deduplicate: avoid sending duplicate SMS if one was already sent for this event/object & recipient
        is_object_scoped = bool(
            notification.booking_id
            and (notification.template_name or "").startswith(("voucher/", "gifts/"))
        )
        already_sent_sms = await self.notification_repo.has_sent_notification(
            channel=NotificationChannel.SMS.value,
            recipient=recipient_phone,
            booking_id=notification.booking_id if is_object_scoped else None,
            event_id=None if is_object_scoped else notification.event_id,
        )
        if already_sent_sms:
            logger.info(
                "whatsapp_async_fallback_sms_already_sent",
                notification_id=notification.id,
                recipient=mask_phone(recipient_phone),
            )
            return False, None

        settings = get_settings()
        fallback_template = f"{notification.template_name or 'whatsapp'}_sms_fallback"

        sms_notif = await self.notification_repo.create(
            event_id=notification.event_id,
            channel=NotificationChannel.SMS.value,
            recipient=recipient_phone,
            recipient_name=notification.recipient_name,
            template_name=fallback_template,
            subject=notification.subject,
            customer_id=notification.customer_id,
            booking_id=notification.booking_id,
            correlation_id=notification.correlation_id,
            provider=settings.SMS_PROVIDER,
        )
        await self.notification_repo.update_status(
            sms_notif,
            status=NotificationStatus.PROCESSING,
            reason=f"SMS fallback triggered after async WhatsApp failure ({error_code or 'unknown'})",
        )

        sms_attempt = await self.attempt_repo.create(
            notification_id=sms_notif.id,
            provider=settings.SMS_PROVIDER,
            attempt_number=1,
        )

        try:
            sms_provider = get_sms_provider()
            result = await sms_provider.send_sms(to=recipient_phone, body=sms_body)
        except Exception as exc:  # noqa: BLE001
            await self.attempt_repo.mark_failed(
                sms_attempt,
                error_code="UNHANDLED_EXCEPTION",
                error_message=str(exc),
                provider_response={"raw": None},
                is_retryable=False,
            )
            await self.notification_repo.update_status(
                sms_notif,
                status=NotificationStatus.FAILED,
                reason=f"SMS fallback failed: {exc}",
            )
            logger.warning(
                "whatsapp_async_fallback_sms_exception",
                original_notification_id=notification.id,
                fallback_notification_id=sms_notif.id,
                recipient=mask_phone(recipient_phone),
                error=str(exc),
            )
            return False, sms_notif.id

        raw_resp = result.raw_response if isinstance(result.raw_response, dict) else {"raw": result.raw_response}
        if result.success:
            await self.attempt_repo.mark_success(
                sms_attempt,
                provider_message_id=result.provider_message_id,
                provider_response=raw_resp,
            )
            await self.notification_repo.update_status(
                sms_notif,
                status=NotificationStatus.SENT,
                reason=f"SMS fallback sent via {settings.SMS_PROVIDER} after WhatsApp failure ({error_code or error_message})",
            )
            logger.info(
                "whatsapp_async_fallback_sms_sent",
                original_notification_id=notification.id,
                fallback_notification_id=sms_notif.id,
                recipient=mask_phone(recipient_phone),
            )
            return True, sms_notif.id

        await self.attempt_repo.mark_failed(
            sms_attempt,
            error_code=result.error_code,
            error_message=result.error_message,
            provider_response=raw_resp,
            is_retryable=result.is_retryable,
        )
        await self.notification_repo.update_status(
            sms_notif,
            status=NotificationStatus.FAILED,
            reason=f"SMS fallback delivery failed: {result.error_message}",
        )
        logger.warning(
            "whatsapp_async_fallback_sms_failed",
            original_notification_id=notification.id,
            fallback_notification_id=sms_notif.id,
            recipient=mask_phone(recipient_phone),
            error=result.error_message,
        )
        return False, sms_notif.id

    async def _process_inbound_message(
        self,
        msg_item: dict[str, Any],
        contacts: dict[str, str | None],
        phone_number_id: str | None,
    ) -> bool:
        """Process an inbound message received from a user."""
        msg_id = msg_item.get("id")
        from_number = msg_item.get("from")
        msg_type = msg_item.get("type", "text")

        if not msg_id or not from_number:
            return False

        body: str | None = None
        if msg_type == "text":
            body = msg_item.get("text", {}).get("body")
        elif msg_type == "button":
            body = msg_item.get("button", {}).get("text")
        elif msg_type == "interactive":
            interactive = msg_item.get("interactive", {})
            itype = interactive.get("type")
            if itype == "button_reply":
                body = interactive.get("button_reply", {}).get("title")
            elif itype == "list_reply":
                body = interactive.get("list_reply", {}).get("title")

        sender_name = contacts.get(from_number)

        inbound = await self.inbound_repo.create(
            provider_message_id=msg_id,
            from_number=from_number,
            channel="whatsapp",
            provider="meta",
            to_number_id=phone_number_id,
            sender_name=sender_name,
            message_type=msg_type,
            body=body,
            payload=msg_item,
        )

        logger.info(
            "Persisted inbound WhatsApp message",
            provider_message_id=msg_id,
            from_number=mask_phone(from_number),
            message_type=msg_type,
            inbound_id=inbound.id,
        )
        return True
