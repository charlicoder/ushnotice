"""
WhatsApp Business API template component builders for USH SPA.

Each function builds the ``components`` list that is passed to the Meta
Cloud API template message payload for a specific approved template.

Template registry (verified against Meta Graph API)
----------------------------------------------------
+----------------------------------+---------------------+-------------------------------+
| Template name                    | Template ID         | Trigger                       |
+==================================+=====================+===============================+
| ush_gift_voucher_notification    | 3303773023154347    | Gift voucher sent to recipient|
|   Body: {{1}} recipient_name     |                     |                               |
|         {{2}} sender_name        |                     |                               |
|         {{3}} secret_code        |                     |                               |
|   Button[0]: {{1}} public_token  |                     |                               |
+----------------------------------+---------------------+-------------------------------+
| ush_gitf_booking_confirmation    | 29463619926566333   | Booking confirmed (voucher    |
|                                  |                     | redeemed)                     |
+----------------------------------+---------------------+-------------------------------+

Parameter ordering follows the approved template definition in Meta Business
Manager.  If a template is updated in Meta, update the corresponding builder
below to match the new parameter positions.
"""
from __future__ import annotations

from app.core.config import get_settings

# ── Template names (constants) ────────────────────────────────────────────────

# Sent to the RECIPIENT when a gift voucher is created by a sender.
TEMPLATE_GIFT_VOUCHER_NOTIFICATION = "ush_gift_voucher_utility"
TEMPLATE_GIFT_VOUCHER_NOTIFICATION_ID = "4658484534469941"

# Sent to the RECIPIENT when a gift voucher booking is confirmed (redeemed).
TEMPLATE_GIFT_BOOKING_CONFIRMATION = "ush_gitf_booking_confirmation"
TEMPLATE_GIFT_BOOKING_CONFIRMATION_ID = "1158836900192226"

# Sent to the SENDER when a gift voucher is delivered & active.
TEMPLATE_VOUCHER_DELIVERED_SENDER = "ush_voucher_delivered_sender"
TEMPLATE_VOUCHER_DELIVERED_SENDER_ID = "1178227321332756"

# Sent to the SENDER when a scheduled gift voucher is confirmed & scheduled.
TEMPLATE_VOUCHER_SCHEDULED_SENDER = "ush_voucher_scheduled_sender"
TEMPLATE_VOUCHER_SCHEDULED_SENDER_ID = "2083665885670374"

# Sent to the RECIPIENT when staff clicks Share Reminder -> WhatsApp in ushdesk.
TEMPLATE_GIFT_VOUCHER_SHARE_REMINDER_RECIPIENT = "gift_voucher_share_reminder_recipient"
TEMPLATE_GIFT_VOUCHER_SHARE_REMINDER_RECIPIENT_ID = "4222828381352514"


def _text_param(value: str) -> dict:
    """Shorthand for a single text-type body parameter."""
    return {"type": "text", "text": str(value or "").strip()}


def _resolve_header_image(ctx: dict) -> str:
    """Resolve the default or per-voucher header image URL for IMAGE-header templates."""
    try:
        settings = get_settings()
        default_img = getattr(settings, "USH_GIFT_VOUCHER_HEADER_IMAGE", "")
    except Exception:
        default_img = ""
    return (
        ctx.get("header_image_url")
        or ctx.get("image")
        or default_img
        or "https://ushwellness.com/images/ush_banner.jpg"
    )


def _resolve_gift_token_suffix(ctx: dict) -> str:
    """Resolve the dynamic URL suffix for https://ushwellness.com/gift/{{1}}."""
    public_token = ctx.get("public_token") or ""
    gift_url = ctx.get("gift_card_url") or ""
    return public_token or (gift_url.rstrip("/").split("/")[-1] if gift_url else "gift")


# ── Template 1: ush_gift_voucher_utility (ID: 4658484534469941) ───────────────

def build_gift_voucher_notification_components(gctx: dict) -> list[dict]:
    """Build Meta template components for ``ush_gift_voucher_utility``.

    Sent to the gift **recipient** when a sender purchases and sends a voucher.

    Verified template components in Meta (WABA 2024200138540442, ar):
        1. Header (format: IMAGE) -> requires image link parameter
        2. Body (3 text parameters):
            {{1}} recipient_name  — name of the gift recipient
            {{2}} sender_name     — name of the person who sent the gift
            {{3}} secret_code     — voucher redemption code
        3. Button (URL type, index 0):
            {{1}} public_token    — dynamic URL suffix for https://ushwellness.com/gift/
    """
    header_img = _resolve_header_image(gctx)
    body_params = [
        _text_param(gctx.get("recipient_name") or "Valued Customer"),
        _text_param(gctx.get("sender_name") or "A generous friend"),
        _text_param(gctx.get("secret_code") or ""),
    ]
    token_suffix = _resolve_gift_token_suffix(gctx)

    return [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {
                        "link": header_img,
                    },
                }
            ],
        },
        {
            "type": "body",
            "parameters": body_params,
        },
        {
            "type": "button",
            "sub_type": "url",
            "index": "0",
            "parameters": [
                {
                    "type": "text",
                    "text": token_suffix,
                }
            ],
        },
    ]


# ── Template 2: ush_gitf_booking_confirmation (ID: 1158836900192226) ──────────

def build_gift_booking_confirmation_components(vctx: dict) -> list[dict]:
    """Build Meta template components for ``ush_gitf_booking_confirmation``.

    Sent to the gift **recipient** when a voucher booking appointment is confirmed.

    Verified template components in Meta (WABA 2024200138540442, ar):
        1. Header (format: IMAGE) -> requires image link parameter
        2. Body (4 text parameters):
            {{1}} service_name       — spa service(s) booked
            {{2}} appointment_date   — date of the appointment (e.g. "2026-11-17")
            {{3}} appointment_time   — start time (e.g. "03:00 PM")
            {{4}} booking_number     — booking reference number (e.g. BOK/2026/11/001)
        3. Button (static URL — no dynamic parameter required)
    """
    header_img = _resolve_header_image(vctx)

    # Format date nicely if it is a raw ISO date
    appt_date = vctx.get("appointment_date") or ""
    try:
        from datetime import datetime as _dt
        if appt_date and len(appt_date) == 10:
            appt_date = _dt.strptime(appt_date, "%Y-%m-%d").strftime("%d %b %Y")
    except Exception:
        pass

    # Format time nicely (strip seconds if present)
    appt_time = vctx.get("appointment_time") or ""
    try:
        from datetime import datetime as _dt
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                appt_time = _dt.strptime(appt_time[:8], fmt).strftime("%I:%M %p").lstrip("0")
                break
            except Exception:
                continue
    except Exception:
        pass

    body_params = [
        _text_param(vctx.get("service_name") or "Spa Experience"),
        _text_param(appt_date or "—"),
        _text_param(appt_time or "—"),
        _text_param(vctx.get("booking_number") or "—"),
    ]

    return [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {
                        "link": header_img,
                    },
                }
            ],
        },
        {
            "type": "body",
            "parameters": body_params,
        },
    ]


# ── Template 3: ush_voucher_delivered_sender (ID: 1178227321332756) ───────────

def build_voucher_delivered_sender_components(vctx: dict) -> list[dict]:
    """Build Meta template components for ``ush_voucher_delivered_sender``.

    Sent to the gift **sender** when a gift voucher is delivered & active.

    Verified template components in Meta (WABA 2024200138540442, ar):
        1. Header (format: IMAGE) -> requires image link parameter
        2. Body (4 text parameters):
            {{1}} recipient_name  — name of the gift recipient
            {{2}} service_name    — gifted spa service / package name
            {{3}} branch_name     — branch name
            {{4}} expire_date     — voucher expiry date
    """
    header_img = _resolve_header_image(vctx)
    recipient_name = vctx.get("recipient_name") or "المستلم"
    if recipient_name in ("Valued Customer", "Customer", ""):
        recipient_name = "المستلم"

    body_params = [
        _text_param(recipient_name),
        _text_param(vctx.get("service_name") or "تجربة سبا"),
        _text_param(vctx.get("branch_name") or "USH Spa"),
        _text_param(vctx.get("expire_date") or "—"),
    ]

    return [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {
                        "link": header_img,
                    },
                }
            ],
        },
        {
            "type": "body",
            "parameters": body_params,
        },
    ]


# ── Template 4: ush_voucher_scheduled_sender (ID: 2083665885670374) ───────────

def build_voucher_scheduled_sender_components(vctx: dict) -> list[dict]:
    """Build Meta template components for ``ush_voucher_scheduled_sender``.

    Sent to the gift **sender** when a scheduled gift voucher order is confirmed.

    Verified template components in Meta (WABA 2024200138540442, ar):
        1. Header (format: IMAGE) -> requires image link parameter
        2. Body (3 text parameters):
            {{1}} sender_name         — name of the gift sender
            {{2}} recipient_name      — name of the gift recipient
            {{3}} scheduled_datetime  — formatted scheduled delivery date & time
        3. Button (URL type, index 0):
            {{1}} public_token        — dynamic URL suffix for https://ushwellness.com/gift/
    """
    header_img = _resolve_header_image(vctx)
    sender_name = vctx.get("gift_from") or vctx.get("sender_name") or "عميلنا العزيز"
    if sender_name in ("A generous friend", ""):
        sender_name = "عميلنا العزيز"
    recipient_name = vctx.get("recipient_name") or "المستلم"
    if recipient_name in ("Valued Customer", "Customer", ""):
        recipient_name = "المستلم"
    scheduled_dt = vctx.get("scheduled_delivery_display") or vctx.get("scheduled_delivery_at") or "—"
    token_suffix = _resolve_gift_token_suffix(vctx)

    body_params = [
        _text_param(sender_name),
        _text_param(recipient_name),
        _text_param(scheduled_dt),
    ]

    return [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {
                        "link": header_img,
                    },
                }
            ],
        },
        {
            "type": "body",
            "parameters": body_params,
        },
        {
            "type": "button",
            "sub_type": "url",
            "index": "0",
            "parameters": [
                {
                    "type": "text",
                    "text": token_suffix,
                }
            ],
        },
    ]


# ── Template 5: gift_voucher_share_reminder_recipient (ID: 4222828381352514) ──

def build_gift_voucher_share_reminder_components(gctx: dict) -> list[dict]:
    """Build Meta template components for ``gift_voucher_share_reminder_recipient``.

    Verified template components in Meta (WABA 2024200138540442, en):
        1. Header (format: IMAGE) -> requires image link parameter
        2. Body (2 text parameters):
            {{1}} sender_name   — name of the person who sent the gift
            {{2}} gift_message  — gift message (sanitized for Meta parameter rules)
        3. Button (URL type, index 0):
            {{1}} public_token  — dynamic URL suffix for https://ushwellness.com/gift/
    """
    import re

    header_img = _resolve_header_image(gctx)
    raw_sender = str(gctx.get("sender_name") or gctx.get("gift_from") or "USH Spa").strip()
    sender_clean = re.sub(r"\s+", " ", raw_sender) or "USH Spa"

    raw_msg = str(gctx.get("gift_message") or "").strip()
    msg_clean = re.sub(r"\s+", " ", raw_msg) or "Wishing you moments of care & serenity"

    token_suffix = _resolve_gift_token_suffix(gctx)

    return [
        {
            "type": "header",
            "parameters": [
                {
                    "type": "image",
                    "image": {
                        "link": header_img,
                    },
                }
            ],
        },
        {
            "type": "body",
            "parameters": [
                _text_param(sender_clean),
                _text_param(msg_clean),
            ],
        },
        {
            "type": "button",
            "sub_type": "url",
            "index": "0",
            "parameters": [
                {
                    "type": "text",
                    "text": token_suffix,
                }
            ],
        },
    ]
