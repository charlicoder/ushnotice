"""
app/invoicing/triggers.py
───────────────────────────
Async trigger functions called by ushnotice event handlers to create invoices
and credit notes in ushanr. All functions are non-blocking on failure — they
log a warning and return None rather than raising, so notification flow is
never interrupted by accounting errors.

Functions
─────────
  trigger_booking_invoice(data, correlation_id)
  trigger_shop_order_invoice(data, correlation_id)
  trigger_gift_purchase_invoice(data, correlation_id)
  trigger_voucher_invoice(data, correlation_id)
  trigger_credit_note(source_type, source_id, notes, correlation_id)
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from app.common.course_redemption import is_course_redemption
from app.core.config import get_settings
from app.core.logging import get_logger
from app.integrations.ushanr_client import UshanrClient
from app.integrations.ushbooknpay_client import UshBookNPayClient
from app.invoicing.invoice_helper import (
    build_booking_invoice_lines,
    build_gift_purchase_invoice_lines,
    build_shop_order_invoice_lines,
    build_voucher_invoice_lines,
)
from app.core.timezone import local_today

logger = get_logger(__name__)


def _get_ids() -> tuple[str, str, str]:
    """Return (company_id, ar_journal_id, revenue_account_id) from settings."""
    s = get_settings()
    return s.USHANR_COMPANY_ID, s.USHANR_AR_JOURNAL_ID, s.USHANR_REVENUE_ACCOUNT_ID


def _invoicing_enabled() -> bool:
    """True when all three required ushanr UUID settings are configured."""
    company_id, journal_id, revenue_acct = _get_ids()
    return bool(company_id and journal_id and revenue_acct)


def is_split_payment_data(data: dict[str, Any]) -> bool:
    """Return True when the event payload represents a split-paid or multi-invoice
    (supplementary additional-service) booking or voucher.

    Each split payment leg or supplementary charge already has its own dedicated
    invoice in ushanr and its own payment record in ushbooknpay, so ushnotice must
    NOT create an extra full-amount invoice or overwrite those payment rows' invoice
    numbers (while still sending SMS/WhatsApp/email notifications).
    """
    if not isinstance(data, dict):
        return False
    if data.get("is_split_payment") is True:
        return True
    pdata = data.get("payment_data")
    if isinstance(pdata, dict):
        if pdata.get("is_split_payment") is True:
            return True
        if isinstance(pdata.get("split_payments"), list) and len(pdata["split_payments"]) > 0:
            return True
        if isinstance(pdata.get("supplementary_invoices"), list) and len(pdata["supplementary_invoices"]) > 0:
            return True
        if isinstance(pdata.get("invoices"), list) and any(
            isinstance(inv, dict)
            and (
                inv.get("invoice_role") in ("split_payment", "additional_service")
                or inv.get("split_leg") is not None
            )
            for inv in pdata["invoices"]
        ):
            return True
    if isinstance(data.get("invoices"), list) and any(
        isinstance(inv, dict)
        and (
            inv.get("invoice_role") in ("split_payment", "additional_service")
            or inv.get("split_leg") is not None
        )
        for inv in data["invoices"]
    ):
        return True
    return False


async def _link_invoice_to_payments(
    source_type: str, source_id: str, result: dict[str, Any], correlation_id: str | None = None
) -> None:
    """Push the new invoice number onto the payments of the source document (non-blocking)."""
    invoice_number = result.get("invoice_name")
    if not invoice_number:
        return
    pay_client = UshBookNPayClient()
    try:
        await pay_client.link_payment_invoice(
            source_type=source_type,
            source_id=str(source_id),
            invoice_number=invoice_number,
            correlation_id=correlation_id,
        )
        if source_type == "booking":
            try:
                await pay_client.link_booking_invoice(
                    booking_id=str(source_id),
                    invoice_number=invoice_number,
                    correlation_id=correlation_id,
                )
            except Exception as b_exc:
                logger.debug("booking_invoice_direct_link_warning", booking_id=str(source_id), error=str(b_exc))
    except Exception as exc:

        logger.warning(
            "payment_invoice_link_failed",
            source_type=source_type,
            source_id=str(source_id),
            error=str(exc),
        )
    finally:
        try:
            await pay_client.aclose()
        except Exception:
            pass


async def trigger_booking_invoice(
    data: dict[str, Any],
    correlation_id: str | None = None,
) -> None:
    """
    Create an invoice in ushanr for a confirmed, paid booking.

    Non-blocking: any error is logged as a warning and swallowed.
    """
    if not _invoicing_enabled():
        logger.debug("ushanr_invoicing_skipped_not_configured")
        return

    booking_id = str(data.get("booking_id") or "")
    if not booking_id:
        return

    if is_split_payment_data(data):
        logger.info(
            "booking_invoice_skipped_split_payment",
            booking_id=booking_id,
            correlation_id=correlation_id,
            message="Skipping full booking invoice because split-payment leg invoices are already managed individually.",
        )
        return

    # Never create an invoice for a booking with pending payment status
    p_status = str(data.get("payment_status") or "").strip().lower()
    is_explicit_paid = (
        data.get("is_paid") is True
        or data.get("is_paid") == "true"
        or (isinstance(data.get("payment_data"), dict) and data["payment_data"].get("is_paid") is True)
    )
    if p_status in ("pending", "not_initiated", "unpaid") or (
        p_status not in ("paid", "success", "rewarded", "completed") and not is_explicit_paid
    ):
        logger.info(
            "booking_invoice_skipped_payment_not_successful",
            booking_id=booking_id,
            payment_status=p_status,
            correlation_id=correlation_id,
            message="Skipping invoice creation because booking payment_status is not success/paid.",
        )
        return

    # Gift voucher redemptions: idempotently settle a Booking Redemption Invoice
    # against the parent Gift Voucher Invoice (IFRS 15: Dr 230000 Liability / Cr 120000 AR).
    # If ushbooknpay already settled it synchronously, ushanr returns the existing settlement.
    p_type = str(data.get("payment_type") or "").strip().lower()
    v_id = str(data.get("voucher_id") or (data.get("voucher_data") or {}).get("id") or "").strip()
    p_method = str(data.get("payment_method") or "").strip().lower()
    if p_type == "gift_voucher" or (v_id and v_id.lower() != "none") or p_method in ("voucher", "gift_voucher"):
        if v_id and v_id.lower() != "none":
            company_id_v, journal_id_v, _ = _get_ids()
            cust_data_v: dict = data.get("customer_data") or {}
            cust_id_v = str(data.get("customer_id") or "")
            cust_name_v = data.get("customer_name") or cust_data_v.get("name") or ""
            cust_phone_v = (
                data.get("customer_phone")
                or cust_data_v.get("phone")
                or cust_data_v.get("phone_number")
                or ""
            )
            cust_email_v = data.get("customer_email") or cust_data_v.get("email") or ""
            bk_num_v = str(data.get("booking_number") or "")
            v_num_v = str(data.get("voucher_number") or (data.get("voucher_data") or {}).get("voucher_number") or "") or None
            v_lines = build_booking_invoice_lines(data)
            v_client = UshanrClient()
            try:
                partner_id_v = await v_client.ensure_partner(
                    company_id=company_id_v,
                    external_id=cust_id_v or booking_id,
                    name=cust_name_v,
                    phone=cust_phone_v,
                    email=cust_email_v,
                )
                stl_res = await v_client.settle_booking_from_voucher(
                    company_id=company_id_v,
                    partner_id=partner_id_v,
                    journal_id=journal_id_v,
                    invoice_date=local_today().isoformat(),
                    booking_id=booking_id,
                    booking_number=bk_num_v,
                    voucher_id=v_id,
                    voucher_number=v_num_v,
                    currency_code=str(data.get("currency") or "KWD"),
                    settlement_amount=Decimal(str(data.get("total_amount") or 0)) if data.get("total_amount") else None,
                    notes=f"Booking {bk_num_v or booking_id} — Settled from Gift Voucher {v_num_v or v_id}",
                    lines=v_lines,
                )
                logger.info(
                    "booking_voucher_settlement_synced",
                    booking_id=booking_id,
                    voucher_id=v_id,
                    booking_invoice_name=stl_res.get("booking_invoice_name"),
                    voucher_settlement_status=stl_res.get("voucher_settlement_status"),
                    already_settled=stl_res.get("already_settled"),
                    correlation_id=correlation_id,
                )
            except Exception as stl_exc:
                logger.warning(
                    "booking_voucher_settlement_fallback_failed",
                    booking_id=booking_id,
                    voucher_id=v_id,
                    error=str(stl_exc),
                    correlation_id=correlation_id,
                )
            finally:
                await v_client.aclose()
        return

    # Skip invoice generation for course redemptions (course invoiced at subscription activation)
    if is_course_redemption(data):
        logger.info(
            "booking_invoice_skipped_course_redemption",
            booking_id=booking_id,
            course_subscription_id=str(data.get("course_subscription_id") or ""),
            correlation_id=correlation_id,
            message="Skipping invoice creation for course redemption; course was invoiced at activation.",
        )
        return

    company_id, journal_id, _ = _get_ids()
    settings = get_settings()

    customer_id = str(data.get("customer_id") or "")
    customer_data: dict = data.get("customer_data") or {}
    customer_name = (
        data.get("customer_name")
        or customer_data.get("name")
        or ""
    )
    customer_phone = (
        data.get("customer_phone")
        or customer_data.get("phone")
        or customer_data.get("phone_number")
        or customer_data.get("contact_number")
        or ""
    )
    customer_email = (
        data.get("customer_email")
        or customer_data.get("email")
        or ""
    )

    booking_number = str(data.get("booking_number") or "")
    appointment_date = (
        data.get("appointment_date")
        or data.get("appointment_start", "")
    )

    # Invoice date is always the date the invoice record is created
    try:
        if appointment_date:
            inv_date_str = local_today().isoformat()  # invoice date = creation date
        else:
            inv_date_str = local_today().isoformat()
    except Exception:
        inv_date_str = local_today().isoformat()

    lines = build_booking_invoice_lines(data)
    if not lines:
        logger.warning("trigger_booking_invoice_no_lines", booking_id=booking_id)
        return

    notes = f"Booking {booking_number}" if booking_number else f"Booking {booking_id}"
    service_name = data.get("service_name") or ""
    if service_name:
        notes += f" — {service_name}"
    _pricing = data.get("pricing") or {}
    _disc = Decimal(str(data.get("discount") or _pricing.get("discount") or 0))
    if _disc > Decimal("0"):
        _tot = Decimal(str(data.get("total_amount") or _pricing.get("total") or 0))
        _sub = _tot + _disc
        _req_by = str(data.get("discount_requested_by") or _pricing.get("discount_requested_by") or "").strip()
        _curr = str(data.get("currency") or _pricing.get("currency") or "KWD")
        _req_part = f" (Requested by: {_req_by})" if _req_by else ""
        notes += f" | Subtotal: {_sub:.3f} {_curr} | Discount: -{_disc:.3f} {_curr}{_req_part} | Final Total: {_tot:.3f} {_curr}"

    client = UshanrClient()
    try:
        # 1. Ensure the customer has a Partner record in ushanr
        partner_id = await client.ensure_partner(
            company_id=company_id,
            external_id=customer_id,
            name=customer_name,
            phone=customer_phone,
            email=customer_email,
        )

        # 2. Create + post the invoice (always paid for booking invoices)
        p_status = str(data.get("payment_status") or "").lower()
        tot_amount = Decimal(str(data.get("total_amount") or 0))

        result = await client.create_invoice(
            company_id=company_id,
            partner_id=partner_id,
            journal_id=journal_id,
            invoice_date=inv_date_str,
            source_document_type="booking",
            source_document_id=booking_id,
            source_document_ref=booking_number,
            currency_code="KWD",
            notes=notes,
            lines=lines,
            is_paid=True,
            payment_status=p_status or "success",
            amount_paid=tot_amount,
            payment_id=str(data.get("payment_id") or ""),
        )
        await _link_invoice_to_payments("booking", booking_id, result)
        logger.info(
            "booking_invoice_created",
            invoice_id=result.get("invoice_id"),
            invoice_name=result.get("invoice_name"),
            booking_id=booking_id,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        logger.warning(
            "booking_invoice_failed",
            booking_id=booking_id,
            error=str(exc),
            correlation_id=correlation_id,
        )
    finally:
        await client.aclose()


async def trigger_shop_order_invoice(
    data: dict[str, Any],
    correlation_id: str | None = None,
) -> None:
    """
    Create an invoice in ushanr for a paid shop order.

    Non-blocking: any error is logged as a warning and swallowed.
    """
    if not _invoicing_enabled():
        return

    order_id = str(data.get("order_id") or "")
    if not order_id:
        return

    company_id, journal_id, _ = _get_ids()
    customer_id = str(data.get("customer_id") or "")
    customer_data: dict = data.get("customer_data") or {}
    customer_name = data.get("customer_name") or customer_data.get("name") or ""
    customer_phone = (
        data.get("customer_phone")
        or customer_data.get("phone")
        or customer_data.get("contact_number")
        or ""
    )

    order_number = str(data.get("order_number") or "")
    lines = build_shop_order_invoice_lines(data)
    if not lines:
        logger.warning("trigger_shop_order_invoice_no_lines", order_id=order_id)
        return

    client = UshanrClient()
    try:
        partner_id = await client.ensure_partner(
            company_id=company_id,
            external_id=customer_id,
            name=customer_name,
            phone=customer_phone,
        )
        tot_amount = Decimal(str(data.get("total_amount") or 0))
        result = await client.create_invoice(
            company_id=company_id,
            partner_id=partner_id,
            journal_id=journal_id,
            invoice_date=local_today().isoformat(),
            source_document_type="shop_order",
            source_document_id=order_id,
            source_document_ref=order_number,
            currency_code=str(data.get("currency") or "KWD"),
            notes=f"Shop Order {order_number}" if order_number else f"Shop Order {order_id}",
            lines=lines,
            is_paid=True,
            payment_status="paid",
            amount_paid=tot_amount,
            payment_id=str(data.get("payment_id") or ""),
        )
        await _link_invoice_to_payments("shop_order", order_id, result)
        logger.info(
            "shop_order_invoice_created",
            invoice_id=result.get("invoice_id"),
            invoice_name=result.get("invoice_name"),
            order_id=order_id,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        logger.warning(
            "shop_order_invoice_failed",
            order_id=order_id,
            error=str(exc),
            correlation_id=correlation_id,
        )
    finally:
        await client.aclose()


async def trigger_gift_purchase_invoice(
    data: dict[str, Any],
    correlation_id: str | None = None,
) -> None:
    """
    Create an invoice for a gift voucher purchase (gift.purchase.completed).

    Non-blocking: any error is logged as a warning and swallowed.
    """
    if not _invoicing_enabled():
        return

    purchase_id = str(data.get("id") or "")
    if not purchase_id:
        return

    company_id, journal_id, _ = _get_ids()

    sender_id = str(data.get("sender_id") or "")
    sender_data: dict = data.get("sender_data") or {}
    sender_name = sender_data.get("name") or data.get("sender_name") or ""
    sender_phone = sender_data.get("phone_number") or sender_data.get("phone") or ""

    public_token = str(data.get("public_token") or "")
    lines = build_gift_purchase_invoice_lines(data)
    if not lines:
        return

    client = UshanrClient()
    try:
        partner_id = await client.ensure_partner(
            company_id=company_id,
            external_id=sender_id or purchase_id,
            name=sender_name,
            phone=sender_phone,
        )
        tot_amount = Decimal(str(data.get("total_amount") or 0))
        result = await client.create_invoice(
            company_id=company_id,
            partner_id=partner_id,
            journal_id=journal_id,
            invoice_date=local_today().isoformat(),
            source_document_type="gift_voucher_purchase",
            source_document_id=purchase_id,
            source_document_ref=public_token,
            currency_code="KWD",
            notes=f"Gift Voucher Purchase{f' — {public_token}' if public_token else ''}",
            lines=lines,
            is_paid=True,
            payment_status="paid",
            amount_paid=tot_amount,
            payment_id=str(data.get("payment_id") or ""),
            account_code="230000",
            invoice_role="gift_voucher",
        )
        await _link_invoice_to_payments("gift_voucher_purchase", purchase_id, result)
        logger.info(
            "gift_purchase_invoice_created",
            invoice_id=result.get("invoice_id"),
            invoice_name=result.get("invoice_name"),
            purchase_id=purchase_id,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        logger.warning(
            "gift_purchase_invoice_failed",
            purchase_id=purchase_id,
            error=str(exc),
            correlation_id=correlation_id,
        )
    finally:
        await client.aclose()


async def trigger_voucher_invoice(
    data: dict[str, Any],
    correlation_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """
    Create an invoice for a classic gift voucher purchase (voucher.active).

    Non-blocking: any error is logged as a warning and returns None.
    """
    if not _invoicing_enabled():
        return None

    voucher_id = str(data.get("id") or data.get("voucher_id") or "")
    if not voucher_id:
        return None

    if is_split_payment_data(data):
        logger.info(
            "voucher_invoice_skipped_split_payment",
            voucher_id=voucher_id,
            correlation_id=correlation_id,
            message="Skipping full voucher invoice because split-payment leg invoices are already managed individually.",
        )
        return None

    company_id, journal_id, _ = _get_ids()

    sender_details: dict = data.get("sender_details") or data.get("sender_data") or {}
    sender_id = str(data.get("sender_id") or sender_details.get("id") or "")
    sender_name = sender_details.get("name") or data.get("sender_name") or ""
    sender_phone = (
        sender_details.get("phone_number")
        or sender_details.get("phone")
        or ""
    )

    voucher_number = str(data.get("voucher_number") or "")
    lines = build_voucher_invoice_lines(data)
    if not lines:
        return None

    client = UshanrClient()
    try:
        partner_id = await client.ensure_partner(
            company_id=company_id,
            external_id=sender_id or voucher_id,
            name=sender_name,
            phone=sender_phone,
        )
        tot_amount = Decimal(str(data.get("total_amount") or 0))
        v_notes = f"Gift Voucher{f' {voucher_number}' if voucher_number else ''}"
        v_disc = Decimal(str(data.get("discount") or 0))
        if v_disc > Decimal("0"):
            v_sub = tot_amount + v_disc
            v_req_by = str(data.get("discount_requested_by") or "").strip()
            v_curr = str(data.get("currency") or "KWD")
            v_req_part = f" (Requested by: {v_req_by})" if v_req_by else ""
            v_notes += f" | Subtotal: {v_sub:.3f} {v_curr} | Discount: -{v_disc:.3f} {v_curr}{v_req_part} | Final Total: {tot_amount:.3f} {v_curr}"
        result = await client.create_invoice(
            company_id=company_id,
            partner_id=partner_id,
            journal_id=journal_id,
            invoice_date=local_today().isoformat(),
            source_document_type="gift_voucher",
            source_document_id=voucher_id,
            source_document_ref=voucher_number,
            currency_code="KWD",
            notes=v_notes,
            lines=lines,
            is_paid=True,
            payment_status="paid",
            amount_paid=tot_amount,
            payment_id=str(data.get("payment_id") or ""),
            account_code="230000",
            invoice_role="gift_voucher",
        )
        await _link_invoice_to_payments("gift_voucher", voucher_id, result, correlation_id=correlation_id)
        logger.info(
            "voucher_invoice_created",
            invoice_id=result.get("invoice_id"),
            invoice_name=result.get("invoice_name"),
            voucher_id=voucher_id,
            correlation_id=correlation_id,
        )
        return result
    except Exception as exc:
        logger.warning(
            "voucher_invoice_failed",
            voucher_id=voucher_id,
            error=str(exc),
            correlation_id=correlation_id,
        )
        return None
    finally:
        await client.aclose()


async def trigger_credit_note(
    *,
    source_document_type: str,
    source_document_id: str,
    notes: str | None = None,
    correlation_id: str | None = None,
    cancellation_fee: float | Decimal | None = None,
    refund_amount: float | Decimal | None = None,
    refund_method: str | None = None,
    refund_number: str | None = None,
    branch_id: str | None = None,
    processed_by: str | None = None,
    record_refund_payment: bool = False,
) -> dict[str, Any] | None:
    """
    Create a credit note in ushanr reversing the invoice for the given source document.

    Called on booking cancellations and payment refunds.

    Args:
        record_refund_payment: When False (default, cancellation path), only the
            credit note (revenue reversal) is created — no cash movement is
            posted because the refund hasn't been settled yet.
            When True (refund_completed path), ushanr also posts the outbound
            refund payment that records the actual cash leaving the account.

    Non-blocking: any error is logged as a warning and swallowed.
    Returns the ushanr response dict on success, or None on failure.
    """
    if not _invoicing_enabled():
        return None

    if not source_document_id:
        return None

    company_id, journal_id, _ = _get_ids()

    client = UshanrClient()
    try:
        result = await client.create_credit_note(
            company_id=company_id,
            journal_id=journal_id,
            source_document_type=source_document_type,
            source_document_id=source_document_id,
            notes=notes,
            cancellation_date=local_today(),
            cancellation_fee=cancellation_fee,
            refund_amount=refund_amount,
            refund_method=refund_method,
            refund_number=refund_number,
            branch_id=branch_id,
            processed_by=processed_by,
            record_refund_payment=record_refund_payment,
        )
        logger.info(
            "credit_note_created",
            credit_note_id=result.get("invoice_id"),
            credit_note_name=result.get("invoice_name"),
            source_type=source_document_type,
            source_id=source_document_id,
            record_refund_payment=record_refund_payment,
            correlation_id=correlation_id,
        )
        return result
    except Exception as exc:
        logger.warning(
            "credit_note_failed",
            source_type=source_document_type,
            source_id=source_document_id,
            error=str(exc),
            correlation_id=correlation_id,
        )
        return None
    finally:
        await client.aclose()
