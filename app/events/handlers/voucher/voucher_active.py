"""
Handler for `voucher.active` event.

On a voucher.active event this handler:
  1. Creates a payment record in ushbooknpay using voucher_id as the payment ID.
  2. Sends notifications to the SENDER:
       • WhatsApp/SMS — "Your gift has been sent to [recipient name]."
       • Email         — same information, with gift details.
  3. Sends notifications to the RECIPIENT:
       • WhatsApp/SMS — "You received a gift from [sender], expires [date], follow link or install app."
       • Email         — same information with full gift card details.

All side-effects are best-effort — failures are logged but never block event acknowledgement.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.events.handlers.base import EventHandler, HandlerContext
from app.events.schemas.envelope import EventEnvelope
from app.integrations.ushbooknpay_client import UshBookNPayClient
from app.invoicing.triggers import is_split_payment_data, trigger_voucher_invoice
from app.notifications.application.channel_resolver import ChannelResolver
from app.notifications.application.notification_service import NotificationService
from app.notifications.domain.enums import NotificationChannel, NotificationStatus
from app.notifications.application.whatsapp_templates import (
    TEMPLATE_GIFT_VOUCHER_NOTIFICATION,
    TEMPLATE_VOUCHER_DELIVERED_SENDER,
    build_gift_voucher_notification_components,
    build_voucher_delivered_sender_components,
)
from app.notifications.domain.value_objects import NotificationRequest, Recipient

logger = get_logger(__name__)

# Public gift-card page URL template fallback — {public_token} will be filled at runtime.
_GIFT_CARD_PAGE_URL = "https://ushspa.co/gift/{public_token}"
# App Store link and website shown to recipients who may not be customers yet.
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


# ── Context helpers ────────────────────────────────────────────────────────────

def _fmt_expire(expire_date: str) -> str:
    """Format an ISO expire_date string as 'DD MMM YYYY', gracefully."""
    try:
        dt = datetime.fromisoformat(expire_date.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y")
    except Exception:
        return expire_date


def _build_voucher_context(data: dict) -> dict:
    """Extract and normalise all gift-voucher fields for template rendering."""
    sender_details: dict = data.get("sender_data") or data.get("sender_details") or {}
    recipient_details: dict = data.get("recipient_data") or data.get("recipient_details") or {}
    form_data: dict = data.get("form_data") or data.get("form") or {}
    voucher_data: dict = data.get("voucher_data") or {}

    service_data: dict = data.get("service_data") or {}
    branch_data: dict = data.get("branch_data") or {}

    expire_raw = data.get("expire_date") or ""
    expire_fmt = _fmt_expire(expire_raw) if expire_raw else ""

    public_token = data.get("public_token") or ""
    gift_card_url = data.get("gift_card_url") or _build_gift_voucher_url(public_token)

    gift_from = (
        data.get("gift_from")
        or sender_details.get("gift_from")
        or form_data.get("gift_from")
        or voucher_data.get("gift_from")
        or data.get("from")
        or data.get("From")
        or sender_details.get("from")
        or sender_details.get("From")
        or form_data.get("from")
        or form_data.get("From")
        or ""
    )
    if isinstance(gift_from, str):
        gift_from = gift_from.strip()
    else:
        gift_from = str(gift_from or "").strip()

    raw_sender = (
        form_data.get("sender_name")
        or form_data.get("sender_full_name")
        or form_data.get("name")
        or sender_details.get("name")
        or data.get("sender_name")
        or data.get("sender_full_name")
        or voucher_data.get("sender_name")
        or ""
    )
    if isinstance(raw_sender, str):
        raw_sender = raw_sender.strip()
    else:
        raw_sender = str(raw_sender or "").strip()

    if gift_from:
        sender_name = gift_from
    elif raw_sender:
        sender_name = raw_sender
    else:
        sender_name = "A generous friend"

    # Resolve recipient name from form data (ushspa "To", ushweb "Recipient's Full Name *")
    # Form data must overwrite database/customer names.
    form_to = (
        form_data.get("to")
        or form_data.get("To")
        or data.get("to")
        or data.get("To")
        or voucher_data.get("to")
        or voucher_data.get("To")
        or recipient_details.get("to")
        or recipient_details.get("To")
        or ""
    )
    if isinstance(form_to, str):
        form_to = form_to.strip()
    else:
        form_to = str(form_to or "").strip()

    form_rec_full_name = (
        form_data.get("Recipient's Full Name *")
        or form_data.get("Recipient's Full Name")
        or form_data.get("Recipient Full Name")
        or form_data.get("recipient_full_name")
        or data.get("Recipient's Full Name *")
        or data.get("Recipient's Full Name")
        or data.get("Recipient Full Name")
        or data.get("recipient_full_name")
        or voucher_data.get("recipient_full_name")
        or recipient_details.get("Recipient's Full Name *")
        or recipient_details.get("Recipient's Full Name")
        or recipient_details.get("Recipient Full Name")
        or recipient_details.get("recipient_full_name")
        or ""
    )
    if isinstance(form_rec_full_name, str):
        form_rec_full_name = form_rec_full_name.strip()
    else:
        form_rec_full_name = str(form_rec_full_name or "").strip()

    generic_rec = (
        form_data.get("recipient_name")
        or form_data.get("full_name")
        or form_data.get("name")
        or recipient_details.get("name")
        or recipient_details.get("full_name")
        or recipient_details.get("recipient_name")
        or data.get("recipient_name")
        or voucher_data.get("recipient_name")
        or ""
    )
    if isinstance(generic_rec, str):
        generic_rec = generic_rec.strip()
    else:
        generic_rec = str(generic_rec or "").strip()

    raw_recipient = form_to or form_rec_full_name or generic_rec
    recipient_name = raw_recipient or "Valued Customer"
    service_name = service_data.get("name") or data.get("service_name") or "Spa Experience"
    # Multi-service vouchers: show every gifted service name
    _svc_names = [
        str(((e or {}).get("service_data") or {}).get("name") or "").strip()
        for e in (data.get("services") or [])
        if isinstance(e, dict)
    ]
    _svc_names = [n for n in _svc_names if n]
    if len(_svc_names) > 1:
        service_name = " + ".join(_svc_names)
    branch_name = branch_data.get("name") or data.get("branch_name") or "USHSPA"

    sender_language = (
        "en"
        if str(
            data.get("sender_language")
            or sender_details.get("language_preference")
            or sender_details.get("language")
            or ""
        ).strip().lower().startswith("en")
        else "ar"
    )
    recipient_language = (
        "en"
        if str(
            data.get("recipient_language")
            or recipient_details.get("language_preference")
            or recipient_details.get("language")
            or ""
        ).strip().lower().startswith("en")
        else "ar"
    )

    is_new_user = bool(
        recipient_details.get("is_new_user")
        or recipient_details.get("created")
        or data.get("is_new_user")
        or data.get("is_new_recipient")
    )

    return {
        "voucher_id": str(data.get("id") or ""),
        "voucher_number": str(data.get("voucher_number") or ""),
        "secret_code": str(data.get("secret_code") or ""),
        "public_token": public_token,
        "gift_card_url": gift_card_url,
        "app_install_url": _APP_INSTALL_URL,
        "website_url": _WEBSITE_URL,
        "expire_date": expire_fmt,
        "expire_date_raw": expire_raw,
        "gift_message": data.get("gift_message") or "",
        "gift_from": gift_from,
        "gift_template": data.get("gift_template") or "",
        "total_amount": str(data.get("total_amount") or ""),
        "total_duration": str(data.get("total_duration") or ""),
        "currency": "KWD",
        "service_name": service_name,
        "branch_name": branch_name,
        "sender_name": sender_name,
        "sender_phone": sender_details.get("phone_number") or data.get("sender_phone") or "",
        "sender_language": sender_language,
        "recipient_name": recipient_name,
        "recipient_phone": recipient_details.get("phone_number") or data.get("recipient_phone") or "",
        "recipient_email": recipient_details.get("email") or data.get("recipient_email") or "",
        "recipient_password": str(recipient_details.get("password") or data.get("recipient_password") or ""),
        "recipient_language": recipient_language,
        "is_new_user": is_new_user,
    }


# ── Message composers — SENDER ─────────────────────────────────────────────────

def _sender_whatsapp_message(ctx: dict) -> str:
    lines = [
        "🎁 *Gift Sent Successfully* — USHSPA",
        "",
        f"Dear {ctx['sender_name']},",
        "",
        f"Your gift has been sent to *{ctx['recipient_name']}* and is now active! 🎉",
        "",
        f"🧴 *Service:* {ctx['service_name']}",
        f"📍 *Branch:* {ctx['branch_name']}",
    ]
    if ctx["total_amount"]:
        lines.append(f"💳 *Value:* {ctx['total_amount']} {ctx['currency']}")
    if ctx["expire_date"]:
        lines.append(f"📅 *Expires:* {ctx['expire_date']}")
    if ctx["gift_message"]:
        lines += ["", f"💬 *Your message:* _{ctx['gift_message']}_"]
    lines += [
        "",
        "Thank you for sharing the USHSPA experience!",
        "— The USHSPA Team",
    ]
    return "\n".join(lines)


def _sender_whatsapp_message_ar(ctx: dict) -> str:
    sender_name = ctx.get("gift_from") or ctx.get("sender_name") or "عميلنا"
    if sender_name in ("A generous friend", ""):
        sender_name = "عميلنا"
    recipient_name = ctx.get("recipient_name") or "المستلم"
    if recipient_name in ("Valued Customer", "Customer", ""):
        recipient_name = "المستلم"
    lines = [
        "🎁 *تم إرسال الهدية بنجاح* — USHSPA",
        "",
        f"عزيزي {sender_name}،",
        "",
        f"تم إرسال هديتك إلى *{recipient_name}* وهي الآن مفعّلة! 🎉",
        "",
        f"🧴 *الخدمة:* {ctx['service_name']}",
        f"📍 *الفرع:* {ctx['branch_name']}",
    ]
    if ctx["total_amount"]:
        lines.append(f"💳 *القيمة:* {ctx['total_amount']} {ctx['currency']}")
    if ctx["expire_date"]:
        lines.append(f"📅 *تاريخ الانتهاء:* {ctx['expire_date']}")
    if ctx["gift_message"]:
        lines += ["", f"💬 *رسالتك:* _{ctx['gift_message']}_"]
    lines += [
        "",
        "شكراً لمشاركتك تجربة USHSPA!",
        "— فريق USHSPA",
    ]
    return "\n".join(lines)


def _sender_sms_message(ctx: dict) -> str:
    # All SMS must be in Arabic, with no price or amount
    return _sender_sms_message_ar(ctx)


def _sender_sms_message_ar(ctx: dict) -> str:
    sender = ctx.get("gift_from") or ctx.get("sender_name") or "عميلنا"
    if sender in ("A generous friend", ""):
        sender = "عميلنا"
    name_first = sender.split()[0] if sender else "عميلنا"
    recipient = ctx.get("recipient_name") or "المستلم"
    if recipient in ("Valued Customer", "Customer", ""):
        recipient = "المستلم"
    expire_part = f" تنتهي في: {ctx['expire_date']}." if ctx.get("expire_date") else ""
    return (
        f"USHSPA: مرحباً {name_first}، تم إرسال هديتك إلى {recipient}.{expire_part} "
        f"شكراً لك!"
    )


def _sender_email_subject(ctx: dict) -> str:
    recipient = ctx["recipient_name"] or "Your Recipient"
    return f"🎁 Your USHSPA Gift Has Been Sent to {recipient}"


# ── Message composers — RECIPIENT ─────────────────────────────────────────────

def _format_recipient_arabic(recipient_name: str) -> str:
    """Format recipient name with Arabic honorific 'العزيزة'."""
    name = (recipient_name or "").strip()
    if not name or name in ("عميلتنا العزيزة", "Valued Customer", "Customer", "عميلتنا"):
        return "عميلتنا العزيزة"
    if name.endswith("العزيزة"):
        return name
    return f"{name} العزيزة"


def _recipient_voucher_active_message(ctx: dict) -> str:
    """Compose the active gift voucher SMS/WhatsApp message for recipient."""
    recipient = _format_recipient_arabic(ctx.get("recipient_name") or "")
    sender = ctx.get("gift_from") or ctx.get("sender_name") or "شخص مميز"
    if sender in ("A generous friend", ""):
        sender = "شخص مميز"
    secret_code = ctx.get("secret_code") or ""
    gift_card_url = ctx.get("gift_card_url") or ""

    lines = [
        "A Gift of Serenity ✨",
        "",
        f"{recipient}،",
        f"أُعدّ لكِ هذا الإهداء من {sender}، لتنعمي ",
        "بتجربة من الرفاهية والاسترخاء ",
        "في ush wellness .. ",
        "",
        f"Gift Code: {secret_code}",
        "للاطلاع على تفاصيل الإهداء",
        "",
        gift_card_url,
        "",
        "لحظاتٌ لكِ وحدكِ، ",
        "من الهدوء والعناية والدلال 🤍",
    ]
    return "\n".join(lines)


def _recipient_whatsapp_message(ctx: dict) -> str:
    return _recipient_voucher_active_message(ctx)


def _recipient_sms_message(ctx: dict) -> str:
    return _recipient_voucher_active_message(ctx)


def _recipient_whatsapp_message_ar(ctx: dict) -> str:
    return _recipient_voucher_active_message(ctx)


def _recipient_sms_message_ar(ctx: dict) -> str:
    return _recipient_voucher_active_message(ctx)


def _recipient_email_subject(ctx: dict) -> str:
    sender = ctx["sender_name"] or "Someone Special"
    return f"🎁 {sender} Sent You an USHSPA Gift!"


# ── Handler ────────────────────────────────────────────────────────────────────

class VoucherActiveHandler:
    """
    Processes voucher.active events.

    Responsibilities (in order):
      1. Create payment record in ushbooknpay (voucher_id used as the payment identifier).
      2. Notify SENDER via WhatsApp/SMS + Email — "gift sent successfully".
      3. Notify RECIPIENT via WhatsApp/SMS + Email — "you received a gift", include
         secret_code, expiry, gift card URL, and app install link.
    """

    event_type: str = "voucher.active"

    async def handle(self, envelope: EventEnvelope, ctx: HandlerContext) -> None:
        data = envelope.data
        service = NotificationService(ctx)
        correlation_id = envelope.correlation_id_str

        voucher_id = str(data.get("id") or "")
        vctx = _build_voucher_context(data)

        # ── 1 & 2. Accounting invoice + payment record ───────────────────────
        # Split-paid vouchers already have dedicated per-leg invoices in ushanr
        # and per-leg payment rows in ushbooknpay — skip creating a 3rd full
        # invoice or overwriting the split payment records.
        if is_split_payment_data(data):
            logger.info(
                "voucher_active_skip_full_invoice_and_payment_for_split",
                voucher_id=voucher_id,
                correlation_id=correlation_id,
            )
        else:
            # ── 1. Create invoice in ushanr FIRST ────────────────────────────
            invoice_result: dict[str, Any] | None = None
            if voucher_id:
                try:
                    invoice_result = await trigger_voucher_invoice(
                        data, correlation_id=correlation_id
                    )
                except Exception as inv_err:
                    logger.warning(
                        "voucher_active_invoice_trigger_failed",
                        voucher_id=voucher_id,
                        error=str(inv_err),
                        correlation_id=correlation_id,
                    )

            # ── 2. Create payment record in ushbooknpay against that invoice ─
            await self._create_payment_record(
                data=data,
                voucher_id=voucher_id,
                vctx=vctx,
                correlation_id=correlation_id,
                invoice_result=invoice_result,
            )

        # ── Payment gate: notify ONLY when the voucher is ACTIVE (payment successful) ──
        _voucher_status = str(data.get("status") or "").strip().lower()
        if _voucher_status and _voucher_status != "active":
            logger.info(
                "voucher_active_notifications_skipped_not_active",
                voucher_id=voucher_id,
                status=_voucher_status,
            )
            return

        # ── 3. Notify SENDER ─────────────────────────────────────────────────
        # NOTE: the ushbooknpay VoucherActiveEvent snapshot uses `sender_data`
        # (not `sender_details`).  Accept both keys for forward-compatibility.
        sender_details: dict = data.get("sender_data") or data.get("sender_details") or {}
        sender_phone = sender_details.get("phone_number") or data.get("sender_phone") or ""
        sender_name = vctx["sender_name"]

        # ── 4. Notify RECIPIENT ──────────────────────────────────────────────
        # NOTE: the ushbooknpay VoucherActiveEvent snapshot uses `recipient_data`
        # (not `recipient_details`).  Accept both keys for forward-compatibility.
        recipient_details: dict = data.get("recipient_data") or data.get("recipient_details") or {}
        recipient_phone = (
            recipient_details.get("phone_number")
            or data.get("recipient_phone")
            or ""
        )
        recipient_email = recipient_details.get("email") or data.get("recipient_email") or ""
        recipient_name = vctx["recipient_name"]

        # Normalise phone digits to detect self-gifting (purchasing for own phone)
        sender_digits = "".join(c for c in sender_phone if c.isdigit())
        recipient_digits = "".join(c for c in recipient_phone if c.isdigit())
        is_self_gift = bool(sender_digits and recipient_digits and sender_digits == recipient_digits)

        # Detect whether this voucher is being activated from a scheduled delivery
        is_from_scheduled = bool(
            str(data.get("delivery_mode") or "").strip().lower() == "scheduled"
            or data.get("scheduled_delivery_at")
            or (data.get("delivery_result") or {}).get("source") == "scheduler"
            or any(
                isinstance(h, dict) and h.get("action") == "scheduled_delivery_activated"
                for h in (data.get("update_history") or [])
            )
        )

        if sender_phone:
            if is_self_gift:
                logger.info(
                    "voucher_active_sender_skipped_self_gift",
                    voucher_id=voucher_id,
                    phone=sender_phone,
                )
            else:
                await self._notify_sender(
                    envelope=envelope,
                    service=service,
                    vctx=vctx,
                    sender_phone=sender_phone,
                    sender_name=sender_name,
                    voucher_id=voucher_id,
                    correlation_id=correlation_id,
                    is_from_scheduled=is_from_scheduled,
                )
        else:
            logger.info("voucher_active_sender_no_phone", voucher_id=voucher_id)

        if recipient_phone or recipient_email:
            await self._notify_recipient(
                envelope=envelope,
                service=service,
                vctx=vctx,
                recipient_phone=recipient_phone,
                recipient_email=recipient_email,
                recipient_name=recipient_name,
                voucher_id=voucher_id,
                correlation_id=correlation_id,
                is_from_scheduled=is_from_scheduled,
            )
        else:
            logger.info("voucher_active_recipient_no_contact", voucher_id=voucher_id)

    # ── Private helpers ────────────────────────────────────────────────────────

    async def _create_payment_record(
        self,
        *,
        data: dict,
        voucher_id: str,
        vctx: dict,
        correlation_id: str | None,
        invoice_result: dict[str, Any] | None = None,
    ) -> None:
        """POST a payment record to ushbooknpay using voucher_id as the record ID."""
        if not voucher_id:
            logger.warning("voucher_active_payment_record_skipped_no_voucher_id")
            return
        try:
            client = UshBookNPayClient()
            payment_data: dict = data.get("payment_data") or {}
            sender_details: dict = data.get("sender_data") or data.get("sender_details") or {}

            # ── Derive gateway-level and invoice fields ───────────────────
            invoice_number: str | None = (
                (invoice_result.get("invoice_name") if invoice_result else None)
                or data.get("invoice_number")
                or payment_data.get("invoice_number")
                or None
            )
            invoice_id_ushanr: str | None = (
                (invoice_result.get("invoice_id") if invoice_result else None)
            )
            payment_id: str = str(data.get("payment_id") or payment_data.get("invoiceId") or payment_data.get("invoice_id") or "")
            invoice_id: str = invoice_id_ushanr or str(payment_data.get("invoice_id") or payment_data.get("invoiceId") or payment_data.get("InvoiceId") or "")
            invoice_value: Any = (
                vctx["total_amount"]
                or payment_data.get("invoiceValue")
                or payment_data.get("InvoiceValue")
                or ""
            )
            payment_url: str = str(data.get("payment_url") or "")

            # sender_id is the registered customer UUID who purchased the voucher
            sender_id: str = str(data.get("sender_id") or "")
            resolved_customer_id: str = (
                str(data.get("customer_id") or "")
                or sender_id
                or str(data.get("recipient_id") or "")
                or str(voucher_id)
            )

            # ── Normalise payment_gateway to spec values ───────────────────
            _gw_raw = str(payment_data.get("paymentGateway") or payment_data.get("PaymentGateway") or "").upper()
            if "KNET" in _gw_raw or "K-NET" in _gw_raw:
                normalised_gw = "KNET"
            elif "TAP" in _gw_raw:
                normalised_gw = "TAP"
            elif _gw_raw:
                normalised_gw = "Other"
            else:
                normalised_gw = None

            # ── Service / location fields ──────────────────────────────────
            service_id: str | None = str(data.get("service_id") or "") or None
            service_data: dict | None = data.get("service_data") or None
            branch_id: str | None = str(data.get("branch_id") or "") or None
            branch_data: dict | None = data.get("branch_data") or None
            service_arrangement_id: str | None = str(data.get("service_arrangement_id") or "") or None
            service_arrangement_data: dict | None = data.get("service_arrangement_data") or None

            # ── Addons & pricing breakdown ─────────────────────────────────
            addons: list = data.get("addons") or []
            # Sum the "price" field from each addon dict (gracefully handle missing/non-numeric)
            addons_price_total: float = 0.0
            for addon in addons:
                try:
                    addons_price_total += float(addon.get("price") or 0)
                except (TypeError, ValueError):
                    pass
            addons_price: str | None = (
                f"{addons_price_total:.3f}" if addons_price_total > 0 else None
            )

            extra_time: int | None = data.get("extra_time") or None
            price_for_extra_time: str | None = data.get("price_for_extra_time") or None

            # ── Recipient fields ───────────────────────────────────────────
            recipient_id: str | None = str(data.get("recipient_id") or "") or None
            recipient_phone: str | None = (
                data.get("recipient_phone")
                or (data.get("recipient_data") or {}).get("phone_number")
                or vctx.get("recipient_phone")
                or None
            )
            recipient_data: dict | None = data.get("recipient_data") or None

            # ── Creator ────────────────────────────────────────────────────
            raw_created_by = (
                data.get("created_by_user")
                or data.get("created_by")
                or sender_id
                or ""
            )
            created_by_user: str | None = str(raw_created_by).strip() if raw_created_by and str(raw_created_by).strip() else None

            raw_creator_data = (
                data.get("created_by_user_data")
                or data.get("user_data")
            )
            if isinstance(raw_creator_data, dict) and raw_creator_data:
                created_by_user_data: dict[str, Any] = dict(raw_creator_data)
                if created_by_user and not created_by_user_data.get("id"):
                    created_by_user_data["id"] = created_by_user
                if not created_by_user_data.get("user_type"):
                    created_by_user_data["user_type"] = created_by_user_data.get("role") or ("customer" if (created_by_user == sender_id or not created_by_user) else "user")
                if not created_by_user_data.get("role"):
                    created_by_user_data["role"] = created_by_user_data.get("user_type") or ("customer" if (created_by_user == sender_id or not created_by_user) else "user")
            else:
                created_by_user_data = {
                    "id": created_by_user or sender_id or "",
                    "name": sender_details.get("name") or "",
                    "phone": sender_details.get("phone_number") or sender_details.get("mobile") or "",
                    "email": sender_details.get("email") or "",
                    "user_type": "customer" if (created_by_user == sender_id or not created_by_user) else "user",
                    "role": "customer" if (created_by_user == sender_id or not created_by_user) else "user",
                }

            built_payment_data: dict[str, Any] = dict(payment_data) if isinstance(payment_data, dict) else {}
            for k, v in [
                ("payment_id", payment_id),
                ("invoice_id", invoice_id),
                ("invoice_number", invoice_number),
                ("ushanr_invoice_id", invoice_id_ushanr),
                ("invoice_value", invoice_value),
                ("payment_url", payment_url),
                ("payment_gateway", normalised_gw),
                ("invoice_reference", payment_data.get("invoiceReference") or payment_data.get("InvoiceReference") or payment_data.get("invoice_reference")),
                ("customer_reference", payment_data.get("customerReference") or payment_data.get("CustomerReference") or payment_data.get("customer_reference")),
            ]:
                if v is not None and k not in built_payment_data:
                    built_payment_data[k] = v

            voucher_number: str = str(
                data.get("voucher_number")
                or vctx.get("voucher_number")
                or (data.get("voucher_data") or {}).get("voucher_number")
                or ""
            )

            payload: dict[str, Any] = {
                # ── Required fields ────────────────────────────────────────
                "customer_id": resolved_customer_id,
                "total_amount": str(vctx["total_amount"] or invoice_value or "0"),
                "total_duration": int(vctx.get("total_duration") or 0),
                "currency": vctx["currency"],
                # ── Associations ───────────────────────────────────────────
                "voucher_id": voucher_id,
                "voucher_number": voucher_number or None,
                "booking_id": None,
                # ── Status & classification ────────────────────────────────
                "status": "success",
                "payment_for": "gift_voucher",
                # MyFatoorah is the implicit provider only for the customer-facing channels
                # (USHWeb / USHSpa). Never guess it for USHDesk: staff may have taken the
                # payment on the branch KNET POS, Deema or Boubyan link.
                "payment_provider": str(
                    data.get("payment_provider")
                    or (
                        "MyFatoorah"
                        if str(data.get("payment_through") or "ushspa").strip().lower()
                        in ("ushspa", "ushweb", "app", "web", "mobile")
                        else ""
                    )
                ) or None,
                "payment_through": str(data.get("payment_through") or "ushspa"),
                "payment_gateway": normalised_gw,
                "payment_method": str(
                    payment_data.get("paymentMethod")
                    or payment_data.get("PaymentMethod")
                    or "card"
                ),
                # ── Invoice & transaction identifiers ──────────────────────
                "payment_id": payment_id,
                "invoice_number": invoice_number,
                "transaction_id": str(
                    payment_data.get("transactionId")
                    or payment_data.get("TransactionId")
                    or payment_id
                ),
                "track_id": str(
                    payment_data.get("trace_id")      # snake_case (actual format)
                    or payment_data.get("trackId")    # camelCase (MyFatoorah)
                    or payment_data.get("TrackId")
                    or ""
                ) or None,
                "invoice_id": invoice_id or None,
                "reference_id": str(
                    payment_data.get("reference_id")  # snake_case (actual format)
                    or payment_data.get("referenceId")
                    or payment_data.get("ReferenceId")
                    or ""
                ) or None,
                "transaction_date": str(
                    payment_data.get("transaction_date")   # snake_case (actual format)
                    or payment_data.get("transactionDate")
                    or payment_data.get("TransactionDate")
                    or ""
                ) or None,
                "transaction_status": (
                    "success"
                    if str(payment_data.get("status", "")).lower() in ("paid", "success")
                    else str(payment_data.get("status") or "") or None
                ),
                "invoice_value": str(invoice_value),
                "payment_url": payment_url,
                # ── Service & location ─────────────────────────────────────
                "service_id": service_id,
                "service_data": service_data,
                "branch_id": branch_id,
                "branch_data": branch_data,
                "service_arrangement_id": service_arrangement_id,
                "service_arrangement_data": service_arrangement_data,
                # ── Pricing breakdown ──────────────────────────────────────
                "addons": addons or None,
                "addons_price": addons_price,
                "extra_time": extra_time,
                "price_for_extra_time": price_for_extra_time,
                # ── Recipient ──────────────────────────────────────────────
                "recipient_id": recipient_id,
                "recipient_phone": recipient_phone,
                "recipient_data": recipient_data,
                # ── Sender as customer snapshot ────────────────────────────
                "sender_id": sender_id or None,
                "sender_data": sender_details or None,
                "customer_data": {
                    "name": sender_details.get("name") or "",
                    "mobile": (
                        sender_details.get("phone_number")
                        or sender_details.get("mobile")
                        or ""
                    ),
                    "email": sender_details.get("email") or "",
                },
                # ── Audit / Creator ────────────────────────────────────────
                "created_by": created_by_user,
                "created_by_user": created_by_user,
                "created_by_user_data": created_by_user_data,
                # ── Voucher data snapshot ──────────────────────────────────
                "voucher_data": {
                    "voucher_id": voucher_id,
                    "voucher_number": voucher_number,
                    "service_id": service_id or "",
                    "service_name": vctx["service_name"],
                    "branch_id": branch_id or "",
                    "branch_name": vctx["branch_name"],
                    "expire_date": vctx["expire_date_raw"],
                    "total_amount": vctx["total_amount"],
                    "total_duration": vctx["total_duration"],
                    "recipient_phone": recipient_phone or vctx.get("recipient_phone") or "",
                    "recipient_name": vctx.get("recipient_name") or "",
                    "sender_name": vctx.get("sender_name") or "",
                    "sender_phone": vctx.get("sender_phone") or "",
                    "addons_price": addons_price,
                    "price_for_extra_time": price_for_extra_time,
                    "invoice_number": invoice_number,
                    "invoice_id": invoice_id or None,
                    "gift_message": vctx.get("gift_message") or "",
                    "gift_template": vctx.get("gift_template") or "",
                    "public_token": vctx.get("public_token") or "",
                    "secret_code": vctx.get("secret_code") or "",
                },
                # ── Raw gateway data → payment_data JSONB ──────────────────
                "payment_data": built_payment_data,
            }

            await client._client.post(
                "/api/v1/payments/",
                json=payload,
                correlation_id=correlation_id,
            )
            await client.aclose()
            logger.info(
                "voucher_active_payment_record_created",
                voucher_id=voucher_id,
                voucher_number=voucher_number,
                payment_id=payment_id,
                total_amount=vctx["total_amount"],
                addons_price=addons_price,
                price_for_extra_time=price_for_extra_time,
                service_id=service_id,
            )
        except Exception as exc:
            # Non-blocking — payment record failure must never prevent notifications
            logger.warning(
                "voucher_active_payment_record_failed",
                voucher_id=voucher_id,
                error=str(exc),
            )


    async def _notify_sender(
        self,
        *,
        envelope: EventEnvelope,
        service: NotificationService,
        vctx: dict,
        sender_phone: str,
        sender_name: str,
        voucher_id: str,
        correlation_id: str | None,
        is_from_scheduled: bool = False,
    ) -> None:
        """Send WhatsApp/SMS + Email to the gift sender."""
        sender_lang = "en" if str(vctx.get("sender_language") or "").strip().lower().startswith("en") else "ar"
        whatsapp_sent = False

        # WhatsApp
        try:
            if sender_lang == "en":
                wa_body = _sender_whatsapp_message(vctx)
            else:
                wa_body = _sender_whatsapp_message_ar(vctx)
            sender_payload = {
                "phone_number": sender_phone,
                "customer_name": sender_name,
                "language_preference": sender_lang,
            }
            wa_recipient = ChannelResolver.resolve_whatsapp_recipient(sender_payload)
            if wa_recipient:
                req = NotificationRequest(
                    event_id=envelope.event_id_str,
                    recipient=wa_recipient,
                    template_name="voucher/active_sender_whatsapp",
                    template_context={**vctx, "message_body": wa_body},
                    customer_id=None,
                    booking_id=voucher_id or None,
                    correlation_id=correlation_id,
                    wa_template_name=TEMPLATE_VOUCHER_DELIVERED_SENDER,
                    wa_template_language="ar",
                    wa_template_components=build_voucher_delivered_sender_components(vctx),
                )
                notification = await service.send(req)
                status_val = getattr(notification, "status", None)
                if status_val in (
                    NotificationStatus.SENT,
                    NotificationStatus.DELIVERED,
                    NotificationStatus.SENT.value,
                    NotificationStatus.DELIVERED.value,
                ) or (notification is not None and not isinstance(status_val, (str, NotificationStatus))):
                    whatsapp_sent = True
                logger.info(
                    "voucher_active_sender_whatsapp_sent",
                    voucher_id=voucher_id,
                    status=str(status_val),
                )
        except Exception as exc:
            logger.warning("voucher_active_sender_whatsapp_failed", voucher_id=voucher_id, error=str(exc))

        # SMS fallback (only sent if WhatsApp was NOT sent, and ONLY after payment success for non-scheduled vouchers)
        if not is_from_scheduled and not whatsapp_sent:
            try:
                # All SMS must be in Arabic with no price or amount
                sms_body = _sender_sms_message_ar(vctx)
                sender_payload_sms = {
                    "phone_number": sender_phone,
                    "customer_name": sender_name,
                    "language_preference": "ar",
                }
                sms_recipient = ChannelResolver.resolve_sms_recipient(sender_payload_sms)
                if sms_recipient:
                    req = NotificationRequest(
                        event_id=envelope.event_id_str,
                        recipient=sms_recipient,
                        template_name="voucher/active_sender_sms",
                        template_context={**vctx, "message_body": sms_body},
                        customer_id=None,
                        booking_id=voucher_id or None,
                        correlation_id=correlation_id,
                    )
                    await service.send(req)
                    logger.info("voucher_active_sender_sms_sent", voucher_id=voucher_id)
            except Exception as exc:
                logger.warning("voucher_active_sender_sms_failed", voucher_id=voucher_id, error=str(exc))

        # Email — sender may have an email in sender_details
        sender_email = (
            (vctx.get("sender_details") if isinstance(vctx.get("sender_details"), dict) else {})
            .get("email") or ""
        )
        # Also check top-level event data for sender email
        if not sender_email:
            # sender_details is already destructured into vctx; check envelope.data directly
            sender_details_raw = envelope.data.get("sender_details") or {}
            sender_email = sender_details_raw.get("email") or ""

        if sender_email:
            try:
                sender_email_payload = {
                    "email": sender_email,
                    "customer_name": sender_name,
                    "language_preference": sender_lang,
                }
                email_recipient = ChannelResolver.resolve_email_recipient(sender_email_payload)
                if email_recipient:
                    req = NotificationRequest(
                        event_id=envelope.event_id_str,
                        recipient=email_recipient,
                        template_name="voucher/active_sender_email",
                        template_context={**vctx, "customer_name": sender_name},
                        subject=_sender_email_subject(vctx),
                        customer_id=None,
                        booking_id=voucher_id or None,
                        correlation_id=correlation_id,
                    )
                    await service.send(req)
                    logger.info("voucher_active_sender_email_sent", voucher_id=voucher_id)
            except Exception as exc:
                logger.warning("voucher_active_sender_email_failed", voucher_id=voucher_id, error=str(exc))
        else:
            logger.info("voucher_active_sender_email_skipped_no_email", voucher_id=voucher_id)

    async def _notify_recipient(
        self,
        *,
        envelope: EventEnvelope,
        service: NotificationService,
        vctx: dict,
        recipient_phone: str,
        recipient_email: str,
        recipient_name: str,
        voucher_id: str,
        correlation_id: str | None,
        is_from_scheduled: bool = False,
    ) -> None:
        # Recipient messages must always be sent in Arabic as requested
        recipient_lang = "ar"
        whatsapp_sent = False

        # WhatsApp
        if recipient_phone:
            try:
                wa_body = _recipient_whatsapp_message_ar(vctx)
                recipient_payload = {
                    "phone_number": recipient_phone,
                    "customer_name": recipient_name,
                    "language_preference": recipient_lang,
                }
                wa_recipient = ChannelResolver.resolve_whatsapp_recipient(recipient_payload)
                if wa_recipient:
                    # Build Meta template components for ush_gift_voucher_notification
                    wa_components = build_gift_voucher_notification_components(vctx)
                    req = NotificationRequest(
                        event_id=envelope.event_id_str,
                        recipient=wa_recipient,
                        template_name="voucher/active_recipient_whatsapp",
                        template_context={**vctx, "message_body": wa_body},
                        customer_id=None,
                        booking_id=voucher_id or None,
                        correlation_id=correlation_id,
                        wa_template_name=TEMPLATE_GIFT_VOUCHER_NOTIFICATION,
                        wa_template_language="ar",
                        wa_template_components=wa_components,
                    )
                    notification = await service.send(req)
                    status_val = getattr(notification, "status", None)
                    if status_val in (
                        NotificationStatus.SENT,
                        NotificationStatus.DELIVERED,
                        NotificationStatus.SENT.value,
                        NotificationStatus.DELIVERED.value,
                    ) or (notification is not None and not isinstance(status_val, (str, NotificationStatus))):
                        whatsapp_sent = True
                    logger.info(
                        "voucher_active_recipient_whatsapp_sent",
                        voucher_id=voucher_id,
                        status=str(status_val),
                    )
            except Exception as exc:
                logger.warning("voucher_active_recipient_whatsapp_failed", voucher_id=voucher_id, error=str(exc))

            # SMS fallback (only sent if WhatsApp was NOT sent)
            if not whatsapp_sent:
                try:
                    sms_body = _recipient_sms_message_ar(vctx)
                    recipient_payload_sms = {
                        "phone_number": recipient_phone,
                        "customer_name": recipient_name,
                        "language_preference": recipient_lang,
                    }
                    sms_recipient = ChannelResolver.resolve_sms_recipient(recipient_payload_sms)
                    if sms_recipient:
                        req = NotificationRequest(
                            event_id=envelope.event_id_str,
                            recipient=sms_recipient,
                            template_name="voucher/active_recipient_sms",
                            template_context={**vctx, "message_body": sms_body},
                            customer_id=None,
                            booking_id=voucher_id or None,
                            correlation_id=correlation_id,
                        )
                        await service.send(req)
                        logger.info("voucher_active_recipient_sms_sent", voucher_id=voucher_id)
                except Exception as exc:
                    logger.warning("voucher_active_recipient_sms_failed", voucher_id=voucher_id, error=str(exc))

        # Email — send independently if available
        if recipient_email:
            try:
                recipient_email_payload = {
                    "email": recipient_email,
                    "customer_name": recipient_name,
                }
                email_recipient = ChannelResolver.resolve_email_recipient(recipient_email_payload)
                if email_recipient:
                    req = NotificationRequest(
                        event_id=envelope.event_id_str,
                        recipient=email_recipient,
                        template_name="voucher/active_recipient_email",
                        template_context={**vctx, "customer_name": recipient_name},
                        subject=_recipient_email_subject(vctx),
                        customer_id=None,
                        booking_id=voucher_id or None,
                        correlation_id=correlation_id,
                    )
                    await service.send(req)
                    logger.info("voucher_active_recipient_email_sent", voucher_id=voucher_id)
            except Exception as exc:
                logger.warning("voucher_active_recipient_email_failed", voucher_id=voucher_id, error=str(exc))
        else:
            logger.info("voucher_active_recipient_email_skipped_no_email", voucher_id=voucher_id)
