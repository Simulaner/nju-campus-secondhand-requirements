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
    """REQ-019: only both participants together can complete a trade, exactly once."""

    def setUp(self):
        users = get_user_model().objects
        self.seller = users.create_user("seller@nju.edu.cn", display_name="卖家")
        self.buyer = users.create_user("buyer@smail.nju.edu.cn", display_name="买家")
        self.admin = users.create_superuser("admin@nju.edu.cn", None, display_name="管理员")
        self.selling = self.session_for(self.seller)
        self.buying = self.session_for(self.buyer)
        self.reviewing = self.session_for(self.admin)

    @staticmethod
    def session_for(user):
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        return client

    def open_page(self, client, user, url):
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.wsgi_request.user.pk, user.pk)
        return page

    @staticmethod
    def post(client, url, **data):
        return client.post(url, data, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)

    def publish(self):
        url = reverse("new_product")
        page = self.open_page(self.selling, self.seller, url)
        submit = self.post(
            self.selling, url, draft_token=page.context["token"], version=0, action="submit",
            title="台灯", category=Category.objects.get(name="生活用品").pk,
            price="19.75", description="功能完好", condition=8, images=[upload()],
        )
        item = Product.objects.get(pk=page.context["product"].pk, seller=self.seller)
        self.assertRedirects(submit, reverse("my_product", args=[item.pk]))
        self.assertEqual(item.status, ProductStatus.PENDING)
        self.assertEqual(item.price_fen, 1975)
        self.assertEqual(item.images.count(), 1)

        url = reverse("moderate", args=[item.pk])
        page = self.open_page(self.reviewing, self.admin, url)
        review = self.post(
            self.reviewing, url, version=page.context["form"].initial["version"],
            decision=ReviewDecision.APPROVED,
        )
        self.assertRedirects(review, reverse("review_queue"))
        item.refresh_from_db()
        self.assertEqual(item.status, ProductStatus.PUBLISHED)
        self.assertEqual(item.reviews.get().reviewer_id, self.admin.pk)
        return item

    def reserve_and_accept(self, item):
        detail = self.open_page(self.buying, self.buyer, reverse("public_product", args=[item.pk]))
        reserve = self.post(
            self.buying, reverse("reserve_product", args=[item.pk]),
            **detail.context["reserve_form"].initial,
        )
        booking = Reservation.objects.get(product=item)
        url = reverse("my_reservation", args=[booking.pk])
        self.assertRedirects(reserve, url)
        item.refresh_from_db()
        self.assertEqual(item.status, ProductStatus.RESERVED)
        self.assertEqual(booking.status, ReservationStatus.PENDING)
        self.assertEqual((booking.buyer_id, booking.seller_id), (self.buyer.pk, self.seller.pk))
        self.assertEqual(booking.expires_at - booking.created_at, timedelta(hours=24))
        self.assertEqual(booking.product_snapshot["price_fen"], 1975)
        self.assertFalse(TradeRecord.objects.filter(reservation=booking).exists())

        page = self.open_page(self.selling, self.seller, url)
        accept = self.post(
            self.selling, reverse("change_reservation", args=[booking.pk]),
            action="accept", version=page.context["reservation"].version,
        )
        self.assertRedirects(accept, url)
        return booking

    def assert_stage(self, booking, *, buyer, seller):
        """Read persisted state before and after retries, including external effects."""
        booking.refresh_from_db()
        done = buyer and seller
        self.assertEqual(booking.buyer_confirmed_at is not None, buyer)
        self.assertEqual(booking.seller_confirmed_at is not None, seller)
        self.assertEqual(
            booking.status, ReservationStatus.COMPLETED if done else ReservationStatus.ACCEPTED
        )
        self.assertEqual(
            booking.product.status, ProductStatus.SOLD if done else ProductStatus.RESERVED
        )

        trades = TradeRecord.objects.filter(reservation=booking)
        audits = AuditLog.objects.filter(
            object_id=booking.pk, object_type="reservation", action="trade_complete", result="success"
        )
        notices = Notification.objects.filter(
            object_id=booking.pk, object_type="reservation", message__contains="已完成交易"
        )
        self.assertEqual(trades.count(), int(done))
        self.assertEqual(audits.count(), int(done))
        self.assertCountEqual(
            notices.values_list("recipient_id", flat=True),
            [self.buyer.pk, self.seller.pk] if done else [],
        )
        if done:
            self.assertEqual(trades.get().agreed_price_fen, 1975)

    def confirm(self, booking, client, *, buyer, seller):
        url = reverse("confirm_handover", args=[booking.pk])
        detail = reverse("my_reservation", args=[booking.pk])
        self.assertContains(client.get(detail), f'action="{url}"')
        self.assertRedirects(self.post(client, url), detail)
        self.assert_stage(booking, buyer=buyer, seller=seller)
        # A retry must not replace the trade, rewrite timestamps or emit new events.
        before = self.snapshot(booking)
        retries = (self.buying, self.selling) if buyer and seller else (client,)
        for retry in retries:
            self.assertNotContains(retry.get(detail), f'action="{url}"')
            self.assertRedirects(self.post(retry, url), detail)
            self.assert_stage(booking, buyer=buyer, seller=seller)
            self.assertEqual(self.snapshot(booking), before)

    @staticmethod
    def snapshot(booking):
        return (
            booking.version, booking.product.version,
            booking.buyer_confirmed_at, booking.seller_confirmed_at,
            list(TradeRecord.objects.filter(reservation=booking).values()),
            set(Notification.objects.filter(object_id=booking.pk).values_list("pk", flat=True)),
            set(AuditLog.objects.filter(object_id=booking.pk).values_list("pk", flat=True)),
        )

    def test_from_submission_to_repeat_confirmation(self):
        for first, second in ((self.buying, self.selling), (self.selling, self.buying)):
            with self.subTest(first="buyer" if first is self.buying else "seller"):
                item = self.publish()
                booking = self.reserve_and_accept(item)
                self.assert_stage(booking, buyer=False, seller=False)
                self.confirm(booking, first, buyer=first is self.buying, seller=first is self.selling)
                self.confirm(booking, second, buyer=True, seller=True)
                for client in (self.buying, self.selling):
                    page = client.get(reverse("my_reservation", args=[booking.pk]))
                    self.assertContains(page, "成交价")
                    self.assertContains(page, "¥19.75")
