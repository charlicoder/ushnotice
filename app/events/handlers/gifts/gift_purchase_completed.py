"""
Handler for `gift.purchase.completed` event.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.events.handlers.base import EventHandler, HandlerContext
from app.events.schemas.envelope import EventEnvelope
from app.invoicing.triggers import trigger_gift_purchase_invoice
from app.notifications.application.channel_resolver import ChannelResolver
from app.notifications.application.notification_service import NotificationService
from app.notifications.application.whatsapp_templates import (
    TEMPLATE_GIFT_VOUCHER_NOTIFICATION,
    TEMPLATE_VOUCHER_DELIVERED_SENDER,
    build_gift_voucher_notification_components,
    build_voucher_delivered_sender_components,
)
from app.notifications.domain.value_objects import NotificationRequest

logger = get_logger(__name__)

# Public gift-card page URL template fallback — {public_token} will be filled at runtime.
_GIFT_CARD_PAGE_URL = "https://ushspa.co/gift/{public_token}"
_APP_INSTALL_URL = "https://apps.apple.com/kw/app/ushspa/id6771279814"
_WEBSITE_URL = "https://ushspa.co/"


def _build_gift_voucher_url(public_token: str) -> str:
    """Build the public gift-card URL using USH_GIFT_VOUCHER_BASE_URL."""
    if not public_token:
        return _APP_INSTALL_URL
    settings = get_settings()
    base_url = (getattr(settings, "USH_GIFT_VOUCHER_BASE_URL", "") or "").rstrip("/")
    if base_url:
        return f"{base_url}/{public_token}"
    return _GIFT_CARD_PAGE_URL.format(public_token=public_token)


def _fmt_expire(expire_date: str) -> str:
    """Format an ISO expire_date string as 'DD MMM YYYY', gracefully."""
    try:
        dt = datetime.fromisoformat(expire_date.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y")
    except Exception:
        return expire_date


def _build_gift_context(data: dict) -> dict:
    """Extract and normalise all gift fields for template rendering."""
    sender_data: dict = data.get("sender_data") or {}
    recipient_data: dict = data.get("recipient_data") or {}

    expire_raw = data.get("expire_date") or ""
    expire_fmt = _fmt_expire(expire_raw) if expire_raw else ""

    public_token = data.get("public_token") or ""
    gift_card_url = _build_gift_voucher_url(public_token)

    sender_name = sender_data.get("name") or data.get("sender_id") or "A generous friend"
    recipient_name = recipient_data.get("name") or "Valued Customer"

    is_new_user = bool(
        recipient_data.get("is_new_user")
        or recipient_data.get("created")
        or data.get("is_new_user")
        or data.get("is_new_recipient")
    )

    return {
        "id": str(data.get("id") or ""),
        "gift_type": str(data.get("gift_type") or ""),
        "public_token": public_token,
        "secret_code": str(data.get("secret_code") or ""),
        "digital_gift_data": data.get("digital_gift_data") or {},
        "total_amount": str(data.get("total_amount") or ""),
        "currency": "KWD",
        "expire_date": expire_fmt,
        "expire_date_raw": expire_raw,
        "gift_message": data.get("gift_message") or "",
        "gift_card_url": gift_card_url,
        "app_install_url": _APP_INSTALL_URL,
        "sender_id": str(data.get("sender_id") or ""),
        "sender_name": sender_name,
        "sender_phone": sender_data.get("phone_number") or "",
        "sender_email": sender_data.get("email") or "",
        "sender_language": (
            "en"
            if str(data.get("sender_language") or sender_data.get("language_preference") or sender_data.get("language") or "").strip().lower().startswith("en")
            else "ar"
        ),
        "recipient_name": recipient_name,
        "recipient_phone": data.get("recipient_phone") or recipient_data.get("phone_number") or "",
        "recipient_email": recipient_data.get("email") or "",
        "recipient_password": str(recipient_data.get("password") or data.get("recipient_password") or ""),
        "recipient_language": (
            "en"
            if str(data.get("recipient_language") or recipient_data.get("language_preference") or recipient_data.get("language") or "").strip().lower().startswith("en")
            else "ar"
        ),
        "payment_provider": str(data.get("payment_provider") or ""),
        "payment_through": str(data.get("payment_through") or ""),
        "is_new_user": is_new_user,
    }


def _sender_whatsapp_message(ctx: dict) -> str:
    lines = [
        "🎁 Gift Sent Successfully — USHSPA ",
        "",
        f"Dear {ctx['sender_name']},",
        "",
        f"Your gift has been sent to {ctx['recipient_name']} and is now active!"
    ]
    if ctx["total_amount"]:
        lines.append(f"Value: {ctx['total_amount']} {ctx['currency']}")
    if ctx["expire_date"]:
        lines.append(f"Expires: {ctx['expire_date']}")
    lines.append(f"View your gift link: {ctx['gift_card_url']}")
    return "\n".join(lines)


def _sender_whatsapp_message_ar(ctx: dict) -> str:
    lines = [
        "🎁 تم إرسال الهدية بنجاح — USHSPA",
        "",
        f"عزيزي {ctx['sender_name']}،",
        "",
        f"تم إرسال هديتك إلى {ctx['recipient_name']} وهي الآن مفعّلة!"
    ]
    if ctx["total_amount"]:
        lines.append(f"القيمة: {ctx['total_amount']} {ctx['currency']}")
    if ctx["expire_date"]:
        lines.append(f"تنتهي في: {ctx['expire_date']}")
    lines.append(f"رابط الهدية: {ctx['gift_card_url']}")
    return "\n".join(lines)


def _recipient_whatsapp_message_en(ctx: dict) -> str:
    if ctx.get("recipient_password"):
        pass_part = f"\nYour Login Password: {ctx['recipient_password']}"
    elif ctx.get("is_new_user"):
        pass_part = f"\nA new account has been created for you. Download our app and set your password:\n{ctx.get('app_install_url') or _APP_INSTALL_URL}"
    else:
        pass_part = ""
    return (
        f"🎁 You received a gift from {ctx['sender_name']}!\n\n"
        f"Your Secret Code: {ctx['secret_code']}\n"
        f"Expires: {ctx['expire_date']}{pass_part}\n"
        f"View your gift: {ctx['gift_card_url']}"
    )


def _recipient_whatsapp_message_ar(ctx: dict) -> str:
    recipient_name = ctx.get("recipient_name") or "عميلتنا العزيزة"
    if recipient_name in ("Valued Customer", "Customer", ""):
        recipient_name = "عميلتنا العزيزة"
    sender_name = ctx.get("sender_name") or "شخص مميز"

    if ctx.get("recipient_password"):
        pass_part = f"\nكلمة المرور لتسجيل الدخول: {ctx['recipient_password']}"
    elif ctx.get("is_new_user"):
        pass_part = f"\nتم إنشاء حساب جديد لك. حمّل تطبيقنا وعيّن كلمة المرور الخاصة بك:\n{ctx.get('app_install_url') or _APP_INSTALL_URL}"
    else:
        pass_part = ""

    lines = [
        "🌸 *إهداء خاص وتجربة استرخاء فاخرة من Ush Spa* 🌸",
        "",
        f"مرحباً بكِ {recipient_name}،",
        "",
        f"يسرّنا إعلامكِ بأن *{sender_name}* قد أهدى لكِ تجربة استرخاء وعناية مميزة لدى معهد كوايت أوش للسبا التايلاندي 💆‍♀️✨",
        "",
        f"رمز الهدية السري: {ctx['secret_code']}",
    ]
    if ctx.get("expire_date"):
        lines.append(f"تنتهي في: {ctx['expire_date']}")
    if ctx.get("gift_message"):
        lines += ["", f"رسالة الإهداء: _{ctx['gift_message']}_"]
    if pass_part:
        lines.append(pass_part)
    lines += [
        "",
        f"شاهد هديتك: {ctx['gift_card_url']}",
        "",
        "نتطلع بكل مودة لاستقبالكِ ونتمنى لكِ قضاء أمتع أوقات الراحة والسكينة 🌿",
        "— معهد كوايت أوش للسبا الصحي (Ush Spa)",
    ]
    return "\n".join(lines)


class GiftPurchaseCompletedHandler:
    """
    Processes gift.purchase.completed events.
    """
    event_type: str = "gift.purchase.completed"

    async def handle(self, envelope: EventEnvelope, ctx: HandlerContext) -> None:
        data = envelope.data
        service = NotificationService(ctx)
        correlation_id = envelope.correlation_id_str

        gift_id = str(data.get("id") or "")
        gctx = _build_gift_context(data)

        payment_through = gctx["payment_through"]
        sender_phone = gctx["sender_phone"]
        sender_name = gctx["sender_name"]

        # Normalise phone digits to detect self-gifting (purchasing for own phone)
        sender_digits = "".join(c for c in sender_phone if c.isdigit())
        recipient_digits = "".join(c for c in (gctx.get("recipient_phone") or "") if c.isdigit())
        is_self_gift = bool(sender_digits and recipient_digits and sender_digits == recipient_digits)

        # ── Notify SENDER ─────────────────────────────────────────────────
        if sender_phone:
            if is_self_gift:
                logger.info(
                    "gift_purchase_completed_sender_skipped_self_gift",
                    gift_id=gift_id,
                    phone=sender_phone,
                )
            else:
                await self._notify_sender(
                    envelope=envelope,
                    service=service,
                    gctx=gctx,
                    sender_phone=sender_phone,
                    sender_name=sender_name,
                    gift_id=gift_id,
                    correlation_id=correlation_id,
                )
        else:
            logger.info("gift_purchase_completed_sender_no_phone", gift_id=gift_id)

        # ── Notify RECIPIENT ──────────────────────────────────────────────
        if payment_through not in ("desk", "ushdesk"):
            recipient_phone = gctx["recipient_phone"]
            recipient_name = gctx["recipient_name"]

            if recipient_phone:
                await self._notify_recipient(
                    envelope=envelope,
                    service=service,
                    gctx=gctx,
                    recipient_phone=recipient_phone,
                    recipient_name=recipient_name,
                    gift_id=gift_id,
                    correlation_id=correlation_id,
                )
            else:
                logger.info("gift_purchase_completed_recipient_no_contact", gift_id=gift_id)
        else:
            logger.info("gift_purchase_completed_recipient_skipped_desk", gift_id=gift_id)

        # ── Invoice: create in ushanr (non-blocking) ──────────────────────────
        if gift_id:
            await trigger_gift_purchase_invoice(data, correlation_id=correlation_id)

    async def _notify_sender(
        self,
        *,
        envelope: EventEnvelope,
        service: NotificationService,
        gctx: dict,
        sender_phone: str,
        sender_name: str,
        gift_id: str,
        correlation_id: str | None,
    ) -> None:
        """Send WhatsApp to the gift sender."""
        try:
            sender_lang = "en" if str(gctx.get("sender_language") or "").strip().lower().startswith("en") else "ar"
            if sender_lang == "en":
                wa_body = _sender_whatsapp_message(gctx)
            else:
                wa_body = _sender_whatsapp_message_ar(gctx)
            # Remove secret_code from context for safety before sending
            safe_ctx = {k: v for k, v in gctx.items() if k != "secret_code"}
            sender_payload = {
                "phone_number": sender_phone,
                "customer_name": sender_name,
                "language_preference": sender_lang,
            }
            recipient = ChannelResolver.resolve_whatsapp_recipient(sender_payload)
            if recipient:
                req = NotificationRequest(
                    event_id=envelope.event_id_str,
                    recipient=recipient,
                    template_name="gifts/purchase_sender_whatsapp",
                    template_context={**safe_ctx, "message_body": wa_body},
                    customer_id=None,
                    booking_id=gift_id or None,
                    correlation_id=correlation_id,
                    wa_template_name=TEMPLATE_VOUCHER_DELIVERED_SENDER,
                    wa_template_language="ar",
                    wa_template_components=build_voucher_delivered_sender_components(safe_ctx),
                )
                await service.send(req)
                logger.info("gift_purchase_sender_whatsapp_sent", gift_id=gift_id)
        except Exception as exc:
            logger.warning("gift_purchase_sender_whatsapp_failed", gift_id=gift_id, error=str(exc))

    async def _notify_recipient(
        self,
        *,
        envelope: EventEnvelope,
        service: NotificationService,
        gctx: dict,
        recipient_phone: str,
        recipient_name: str,
        gift_id: str,
        correlation_id: str | None,
    ) -> None:
        """Send WhatsApp to the gift recipient with secret_code and link.

        Uses the approved Meta template ``ush_gift_voucher_notification``
        (ID: 3303773023154347) so the message is delivered even outside the
        24-hour customer-service window.
        """
        try:
            # Recipient messages always use Arabic template as default
            lang = "ar"
            wa_body = _recipient_whatsapp_message_ar(gctx)

            recipient_payload = {
                "phone_number": recipient_phone,
                "customer_name": recipient_name,
                "language_preference": lang,
            }
            recipient = ChannelResolver.resolve_whatsapp_recipient(recipient_payload)
            if recipient:
                req = NotificationRequest(
                    event_id=envelope.event_id_str,
                    recipient=recipient,
                    template_name="gifts/purchase_recipient_whatsapp",
                    template_context={**gctx, "message_body": wa_body},
                    customer_id=None,
                    booking_id=gift_id or None,
                    correlation_id=correlation_id,
                    # ── Meta WhatsApp Business template ──────────────────
                    wa_template_name=TEMPLATE_GIFT_VOUCHER_NOTIFICATION,
                    wa_template_language=lang,
                    wa_template_components=build_gift_voucher_notification_components(gctx),
                )
                await service.send(req)
                logger.info(
                    "gift_purchase_recipient_whatsapp_sent",
                    gift_id=gift_id,
                    wa_template=TEMPLATE_GIFT_VOUCHER_NOTIFICATION,
                )
        except Exception as exc:
            logger.warning("gift_purchase_recipient_whatsapp_failed", gift_id=gift_id, error=str(exc))
