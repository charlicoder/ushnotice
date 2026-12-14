# Meta WhatsApp Business Templates Registry (USH SPA)

All outbound mobile notifications across `ushauth`, `ushbooknpay`, and `ushshop` are dispatched through `ushnotice`.
Use this document to create, track, and wire approved Meta WhatsApp templates in `app/notifications/application/whatsapp_templates.py`.

> **Note:** In Meta WhatsApp Cloud API, free-form text messages sent outside the 24-hour customer-initiated service window are accepted (`200 OK`) and silently dropped by Meta (`#131047`). Every proactive notification below must use an approved Meta template.

---

## 1. Configured & Wired in Code (WABA `2024200138540442`)

| # | Meta Template Name | Meta Template ID | Event / Trigger | Handler File | Category | Language | Components & Parameters | Status |
|---|---|---|---|---|---|---|---|---|
| 1 | `ush_gift_voucher_utility` | `4658484534469941` | `voucher.active`, `gift.purchase.completed` → **Recipient** | `app/events/handlers/voucher/voucher_active.py`, `app/events/handlers/gifts/gift_purchase_completed.py` | Marketing | `ar` | **Header:** Image URL<br>**Body:** `{{1}}` recipient_name, `{{2}}` sender_name, `{{3}}` secret_code<br>**URL Button[0]:** `{{1}}` public_token (`https://ushwellness.com/gift/{{1}}`) | Approved & Wired |
| 2 | `ush_gitf_booking_confirmation` | `1158836900192226` | `voucher.redeemed` → **Recipient** | `app/events/handlers/voucher/voucher_redeemed.py` | Utility | `ar` | **Header:** Image URL<br>**Body:** `{{1}}` service_name, `{{2}}` appointment_date, `{{3}}` appointment_time, `{{4}}` booking_number<br>**Button:** Static App URL | Wired (Meta Pending) |
| 3 | `ush_voucher_delivered_sender` | `1178227321332756` | `voucher.active`, `gift.purchase.completed` → **Sender** | `app/events/handlers/voucher/voucher_active.py`, `app/events/handlers/gifts/gift_purchase_completed.py` | Utility | `ar` | **Header:** Image URL<br>**Body:** `{{1}}` recipient_name, `{{2}}` service_name, `{{3}}` branch_name, `{{4}}` expire_date | Approved & Wired |
| 4 | `ush_voucher_scheduled_sender` | `2083665885670374` | `voucher.scheduled` → **Sender** | `app/events/handlers/voucher/voucher_scheduled.py` | Utility | `ar` | **Header:** Image URL<br>**Body:** `{{1}}` sender_name, `{{2}}` recipient_name, `{{3}}` scheduled_datetime<br>**URL Button[0]:** `{{1}}` public_token (`https://ushwellness.com/gift/{{1}}`) | Wired (Meta Pending) |

---

## 2. New Meta Templates to Create

### A. Gift Vouchers & Gifts (`ushbooknpay`)

| # | Suggested Meta Template Name | Event / Trigger | Handler File | Category | Language | Parameters Needed | Meta Template ID | Status |
|---|---|---|---|---|---|---|---|---|
| 5 | `ush_gift_claimed_sender` | `gift.claimed` → **Sender** (recipient opened/claimed gift) | `app/events/handlers/gifts/gift_claimed.py` | Utility | `ar` / `en` | `{{1}}` recipient_name, `{{2}}` voucher_number | _TBD_ | Pending |
| 6 | `ush_gift_redeemed_sender` | `gift.redeemed` → **Sender** (recipient redeemed gift) | `app/events/handlers/gifts/gift_redeemed_purchase.py` | Utility | `ar` / `en` | `{{1}}` recipient_name, `{{2}}` service_name | _TBD_ | Pending |

### B. Bookings (`ushbooknpay`)

| # | Suggested Meta Template Name | Event / Trigger | Handler File | Category | Language | Parameters Needed | Meta Template ID | Status |
|---|---|---|---|---|---|---|---|---|
| 7 | `ush_booking_confirmed` | `booking.confirmed` (paid) → **Customer** | `app/events/handlers/booking/booking_confirmed.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` booking_number, `{{3}}` service_name, `{{4}}` branch_name, `{{5}}` appointment_date, `{{6}}` appointment_time | _TBD_ | Pending |
| 8 | `ush_booking_pending_payment` | `booking.confirmed` (pending payment) → **Customer** | `app/events/handlers/booking/booking_confirmed.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` booking_number, `{{3}}` total_amount, `{{4}}` payment_url *(or URL button)* | _TBD_ | Pending |
| 9 | `ush_booking_updated` | `booking.updated` (rescheduled/modified) → **Customer** | `app/events/handlers/booking/booking_updated.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` booking_number, `{{3}}` appointment_date, `{{4}}` appointment_time, `{{5}}` branch_name | _TBD_ | Pending |
| 10 | `ush_booking_completed_feedback` | `booking.completed` → **Customer** (post-visit feedback) | `app/events/handlers/booking/booking_completed_feedback.py` | Utility / Marketing | `ar` / `en` | `{{1}}` customer_name, `{{2}}` service_name, **URL Button[0]:** `{{1}}` feedback_link | _TBD_ | Pending |

### C. Course Subscriptions (`ushbooknpay`)

| # | Suggested Meta Template Name | Event / Trigger | Handler File | Category | Language | Parameters Needed | Meta Template ID | Status |
|---|---|---|---|---|---|---|---|---|
| 11 | `ush_course_created` | `course_subscription.created` → **Customer** | `app/events/handlers/course/course_subscription_created.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` course_name, `{{3}}` total_sessions, `{{4}}` payment_url *(if unpaid)* | _TBD_ | Pending |
| 12 | `ush_course_activated` | `course_subscription.activated` → **Customer** | `app/events/handlers/course/course_subscription_activated.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` course_name, `{{3}}` total_sessions, `{{4}}` expire_date | _TBD_ | Pending |
| 13 | `ush_course_session_consumed` | `course_subscription.session_consumed` → **Customer** | `app/events/handlers/course/course_subscription_session_consumed.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` course_name, `{{3}}` used_sessions, `{{4}}` remaining_sessions | _TBD_ | Pending |
| 14 | `ush_course_expired` | `course_subscription.expired` → **Customer** | `app/events/handlers/course/course_subscription_expired.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` course_name, `{{3}}` expire_date | _TBD_ | Pending |
| 15 | `ush_course_refunded` | `course_subscription.refunded` → **Customer** | `app/events/handlers/course/course_subscription_refunded.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` course_name, `{{3}}` refund_amount | _TBD_ | Pending |

### D. Shop Orders (`ushshop`)

| # | Suggested Meta Template Name | Event / Trigger | Handler File | Category | Language | Parameters Needed | Meta Template ID | Status |
|---|---|---|---|---|---|---|---|---|
| 16 | `ush_shop_order_created` | `shop.order_created` → **Customer** | `app/events/handlers/shop/shop_order_created.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` order_number, `{{3}}` total_amount, **URL Button[0]:** `{{1}}` tracking_token | _TBD_ | Pending |

### E. Auth & Account (`ushauth` — required when `NOTIFICATION_CHANNEL=whatsapp`)

| # | Suggested Meta Template Name | Event / Trigger | Handler File | Category | Language | Parameters Needed | Meta Template ID | Status |
|---|---|---|---|---|---|---|---|---|
| 17 | `ush_auth_otp` | `user.registered` → **Customer** (OTP verification) | `app/events/handlers/auth/user_registered.py` | Authentication | `ar` / `en` | `{{1}}` otp_code (Meta one-time passcode button) | _TBD_ | Pending |
| 18 | `ush_customer_welcome` | `customer.new_created`, `customer.created` → **Customer** | `app/events/handlers/auth/customer_new_created.py` | Utility | `ar` / `en` | `{{1}}` customer_name, `{{2}}` phone_number *(and temporary password if applicable)* | _TBD_ | Pending |
| 19 | `ush_user_verified` | `user.verified` → **Customer** | `app/events/handlers/auth/user_verified.py` | Utility | `ar` / `en` | `{{1}}` customer_name | _TBD_ | Pending |
| 20 | `ush_password_reset` | `user.password_reset_requested` → **Customer** | `app/events/handlers/auth/password_reset.py` | Authentication | `ar` / `en` | `{{1}}` otp_or_reset_code | _TBD_ | Pending |
| 21 | `ush_password_changed` | `user.password_changed` → **Customer** | `app/events/handlers/auth/password_changed.py` | Utility | `ar` / `en` | `{{1}}` customer_name | _TBD_ | Pending |

---

## 3. Wiring Checklist (After Meta Approval)

For each approved template:
1. Fill in the **Meta Template ID** and exact **approved template name** & **language code** (`ar` / `en`) in the tables above.
2. Add the template constant and component builder function in `app/notifications/application/whatsapp_templates.py`.
3. Pass `wa_template_name`, `wa_template_language`, and `wa_template_components` in the corresponding `NotificationRequest` inside the handler file listed above.
