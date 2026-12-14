"""Lab 4: deadline boundaries, price intervals and an HTTP transaction."""
from datetime import datetime, timedelta, timezone

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from .forms import ImagesField, SearchForm
from .models import (
    AuditLog, Category, Notification, Product, ProductStatus, Reservation,
    ReservationStatus, ReviewDecision, TradeRecord,
)
from .test_products import upload


class DeadlineTests(SimpleTestCase):
    """REQ-018, six states and three moments per state."""


def expiry_case(state, seconds, expected):
    def check(self):
        deadline = datetime(2026, 1, 2, tzinfo=timezone.utc)
        booking = Reservation(status=state, expires_at=deadline)
        self.assertIs(booking.pending_expired(deadline + timedelta(seconds=seconds)), expected)
    return check


# Expose all 18 cases to the Django runner individually, including in CI logs.
for status in ReservationStatus.values:
    for moment, offset in (("before", -1), ("at", 0), ("after", 1)):
        setattr(DeadlineTests, f"test_{status}_{moment}", expiry_case(
            status, offset, status == "pending" and offset >= 0
        ))


class ImageFieldTests(SimpleTestCase):
    def test_clean_accepts_field_value_keyword(self):
        self.assertEqual(ImagesField(required=False).clean(value=[]), [])


class PriceTests(SimpleTestCase):
    def test_equal_endpoints(self):
        self.assertTrue(SearchForm({"min_price": "5.00", "max_price": "5"}).is_valid())

    def test_open_interval(self):
        for data in ({}, {"min_price": "0"}, {"max_price": "3.99"}):
            with self.subTest(data=data):
                self.assertTrue(SearchForm(data).is_valid())

    def test_reversed_interval(self):
        self.assertIn("max_price", SearchForm({"min_price": "5.01", "max_price": "5"}).errors)


class TransactionTests(TestCase):
    def test_from_submission_to_repeat_confirmation(self):
        users = get_user_model().objects
        seller = users.create_user("seller@nju.edu.cn", display_name="卖家")
        buyer = users.create_user("buyer@smail.nju.edu.cn", display_name="买家")
        admin = users.create_superuser("admin@nju.edu.cn", None, display_name="管理员")
        selling, buying, reviewing = Client(), Client(), Client()
        for browser, user in ((selling, seller), (buying, buyer), (reviewing, admin)):
            browser.force_login(user)

        url = reverse("new_product")
        submit = selling.post(url, {
            "draft_token": selling.get(url).context["token"], "version": 0, "action": "submit",
            "title": "台灯", "category": Category.objects.get(name="生活用品").pk,
            "price": "19.75", "description": "功能完好", "condition": 8, "images": [upload()],
        })
        self.assertEqual(submit.status_code, 302)
        item = Product.objects.get(seller=seller)
        self.assertEqual(item.status, ProductStatus.PENDING)
        review = reviewing.post(reverse("moderate", args=[item.pk]), {
            "version": item.version, "decision": ReviewDecision.APPROVED,
        })
        self.assertRedirects(review, reverse("review_queue"))
        item.refresh_from_db()
        self.assertEqual(item.status, ProductStatus.PUBLISHED)

        detail = buying.get(reverse("public_product", args=[item.pk]))
        reserve = buying.post(reverse("reserve_product", args=[item.pk]),
                              detail.context["reserve_form"].initial)
        booking = Reservation.objects.get(product=item, buyer=buyer)
        self.assertRedirects(reserve, reverse("my_reservation", args=[booking.pk]))
        self.assertEqual(booking.expires_at - booking.created_at, timedelta(hours=24))
        accept = selling.post(reverse("change_reservation", args=[booking.pk]),
                              {"action": "accept", "version": booking.version})
        self.assertEqual(accept.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, ReservationStatus.ACCEPTED)
        trades = TradeRecord.objects.filter(reservation=booking)
        counts = [trades.count()]
        for browser, expected in ((buying, ProductStatus.RESERVED),
                                  (selling, ProductStatus.SOLD), (buying, ProductStatus.SOLD)):
            response = browser.post(reverse("confirm_handover", args=[booking.pk]))
            self.assertEqual(response.status_code, 302)
            item.refresh_from_db()
            self.assertEqual(item.status, expected)
            counts.append(trades.count())
        self.assertEqual(counts, [0, 0, 1, 1])
        self.assertEqual(trades.get().agreed_price_fen, 1975)
        booking.refresh_from_db()
        self.assertEqual(booking.status, ReservationStatus.COMPLETED)
        self.assertEqual(AuditLog.objects.filter(
            object_id=booking.pk, action="trade_complete", result="success"
        ).count(), 1)
        recipients = Notification.objects.filter(
            object_id=booking.pk, message__contains="已完成交易"
        ).values_list("recipient_id", flat=True)
        self.assertCountEqual(recipients, [buyer.pk, seller.pk])
