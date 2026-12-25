"""
Notification management and history endpoints.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import DBSession, RequireAuth
from app.common.pagination import PaginatedResponse, PaginationParams
from app.notifications.domain.enums import NotificationChannel, NotificationStatus
from app.notifications.domain.value_objects import NotificationRequest, Recipient
from app.notifications.infrastructure.repositories import (
    NotificationAttemptRepository,
    NotificationRepository,
)
from app.notifications.interfaces.schemas import (
    AttemptSchema,
    NotificationDetailResponse,
    NotificationResponse,
    StatusHistorySchema,
)
from app.workers.notification_worker import process_notification_background

router = APIRouter(prefix="/notifications", tags=["Notifications"], dependencies=[Depends(RequireAuth)])


@router.get("", response_model=PaginatedResponse[NotificationResponse], summary="List Notifications with Filters")
async def list_notifications(
    db: DBSession,
    pagination: Annotated[PaginationParams, Depends()],
    channel: Annotated[str | None, Query(description="Filter by channel (sms, whatsapp, email)")] = None,
    status_filter: Annotated[str | None, Query(alias="status", description="Filter by status (CREATED, SENT, FAILED, etc.)")] = None,
    provider: Annotated[str | None, Query(description="Filter by provider")] = None,
    customer_id: Annotated[str | None, Query(description="Filter by customer ID")] = None,
    booking_id: Annotated[str | None, Query(description="Filter by booking ID")] = None,
    correlation_id: Annotated[str | None, Query(description="Filter by correlation ID")] = None,
    date_from: Annotated[datetime | None, Query(description="Filter by created date >= date_from")] = None,
    date_to: Annotated[datetime | None, Query(description="Filter by created date <= date_to")] = None,
) -> PaginatedResponse[NotificationResponse]:
    repo = NotificationRepository(db)
    items, total = await repo.list_notifications(
        channel=channel,
        status=status_filter,
        provider=provider,
        customer_id=customer_id,
        booking_id=booking_id,
        correlation_id=correlation_id,
        date_from=date_from,
        date_to=date_to,
        offset=pagination.offset,
        limit=pagination.page_size,
    )

    response_items = [NotificationResponse.from_orm_masked(item) for item in items]
    return PaginatedResponse.build(response_items, total, pagination)


@router.get("/{notification_id}", response_model=NotificationDetailResponse, summary="Get Notification Details")
async def get_notification(
    notification_id: str,
    db: DBSession,
) -> NotificationDetailResponse:
    repo = NotificationRepository(db)
    attempt_repo = NotificationAttemptRepository(db)

    notification = await repo.get_by_id_with_history(notification_id)
    if not notification:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")

    attempts = await attempt_repo.list_for_notification(notification_id)

    # Build base response with masked recipient
    base = NotificationResponse.from_orm_masked(notification)

    attempt_schemas = [
        AttemptSchema.model_validate(att) for att in attempts
    ]
    history_schemas = [
        StatusHistorySchema.model_validate(hist) for hist in notification.status_history
    ]

    return NotificationDetailResponse(
        **base.model_dump(),
        attempts=attempt_schemas,
        status_history=history_schemas,
    )


@router.post("/{notification_id}/resend", summary="Resend a Notification in Background")
async def resend_notification(
    notification_id: str,
    background_tasks: BackgroundTasks,
    db: DBSession,
) -> dict[str, str]:
    repo = NotificationRepository(db)
    notification = await repo.get_by_id_with_history(notification_id)
    if not notification:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")

    # Construct request
    recipient = Recipient(
        channel=NotificationChannel(notification.channel),
        address=notification.recipient,
        name=notification.recipient_name or "",
    )

    req = NotificationRequest(
        event_id=notification.event_id,
        recipient=recipient,
        template_name=notification.template_name or "user/otp",
        template_context={},
        subject=notification.subject or "",
        customer_id=notification.customer_id,
        booking_id=notification.booking_id,
        correlation_id=notification.correlation_id,
    )

    # Schedule background dispatch
    background_tasks.add_task(
        process_notification_background,
        request=req,
        correlation_id=notification.correlation_id,
    )

    return {"message": "Notification scheduled for resend in background", "notification_id": notification_id}


class SendVoucherWhatsAppReminderRequest(BaseModel):
    phone_number: str = Field(..., min_length=6, description="Recipient phone number in E.164 or local format")
    recipient_name: str = Field(default="Valued Guest")
    sender_name: str = Field(default="USH Spa")
    gift_message: str = Field(default="")
    secret_code: str = Field(default="")
    public_token: str = Field(default="")
    gift_card_url: str = Field(default="")
    message: str = Field(default="", description="Optional fallback/custom text body")
    voucher_id: str | None = Field(default=None)
    voucher_number: str | None = Field(default=None)
    use_template: bool = Field(default=True, description="Send via approved Meta template (recommended for outbound)")


@router.post("/whatsapp/voucher-reminder", summary="Send Gift Voucher Reminder via Meta WhatsApp Cloud API")
async def send_voucher_whatsapp_reminder(
    body: SendVoucherWhatsAppReminderRequest,
) -> dict[str, object]:
    """Send a gift voucher reminder directly via Meta WhatsApp Business Cloud API (+96522066603)."""
    import re
    from app.notifications.application.whatsapp_templates import (
        TEMPLATE_GIFT_VOUCHER_SHARE_REMINDER_RECIPIENT,
        build_gift_voucher_share_reminder_components,
    )
    from app.providers.factory import get_whatsapp_provider

    raw_phone = body.phone_number.strip()
    digits = re.sub(r"[^\d]", "", raw_phone)
    if not digits:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid recipient phone number is required.",
        )
    if len(digits) == 8:
        digits = f"965{digits}"
    e164_phone = f"+{digits}"

    provider = get_whatsapp_provider()

    if body.use_template:
        gctx = {
            "recipient_name": body.recipient_name or "Valued Guest",
            "sender_name": body.sender_name or "USH Spa",
            "gift_message": body.gift_message or "",
            "secret_code": body.secret_code or body.voucher_number or "",
            "public_token": body.public_token or "",
            "gift_card_url": body.gift_card_url or "",
        }
        components = build_gift_voucher_share_reminder_components(gctx)
        result = await provider.send_message(
            to=e164_phone,
            body=body.message or "",
            template_name=TEMPLATE_GIFT_VOUCHER_SHARE_REMINDER_RECIPIENT,
            template_language="en",
            template_components=components,
        )
    else:
        if not body.message.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Message content is required when use_template is false.",
            )
        result = await provider.send_message(
            to=e164_phone,
            body=body.message.strip(),
        )

    if not result.success:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=result.error_message or f"Meta WhatsApp API error ({result.error_code})",
        )

    return {
        "success": True,
        "provider": "meta",
        "message_id": result.provider_message_id,
        "recipient": e164_phone,
        "template_name": TEMPLATE_GIFT_VOUCHER_SHARE_REMINDER_RECIPIENT if body.use_template else None,
    }
