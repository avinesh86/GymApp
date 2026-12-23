"""Cancelled cover stops for good, and classes nobody covered stay with the
manager instead of being paid to the instructor who was away.

Driven through the API wherever a person would be clicking a button or link.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.cover import services
from apps.cover.models import CoverOffer, CoverRequest
from apps.invoices.models import InvoiceLineItem
from apps.invoices.services import generate_invoice_for_instructor
from apps.staff.models import StaffClassTypeCapability
from apps.timetable.models import TimetableEvent
from apps.users.models import Membership
from tests.factories import StaffPayRateFactory, TimetableEventFactory, UserFactory

pytestmark = pytest.mark.django_db
E = TimetableEvent.Status
R = CoverRequest.Status
Offer = CoverOffer.Status


def _api(user, tenant):
    Membership.objects.get_or_create(
        user=user, tenant=tenant, defaults={"role": user.role, "is_active": True}
    )
    client = APIClient()
    client.force_authenticate(user=user)
    client.defaults["HTTP_HOST"] = "test.localhost"
    return client


@pytest.fixture
def manager_api(tenant, manager_user):
    return _api(manager_user, tenant)


@pytest.fixture
def public_api():
    client = APIClient()
    client.defaults["HTTP_HOST"] = "test.localhost"
    return client


@pytest.fixture
def rates(tenant, instructor, instructor_b):
    for staff in (instructor, instructor_b):
        StaffPayRateFactory(
            tenant=tenant, staff=staff, amount=Decimal("50.00"),
            effective_from=timezone.localdate() - timedelta(days=60),
        )


def _class(tenant, class_type, instructor, *, starts_in, status=E.SCHEDULED):
    start = timezone.now() + starts_in
    return TimetableEventFactory(
        tenant=tenant, class_type=class_type, instructor=instructor,
        start_datetime=start, end_datetime=start + timedelta(hours=1), status=status,
    )


def _offered(event, staff, manager_user, bonus=0):
    """A live request on `event`, with an offer waiting on `staff`."""
    StaffClassTypeCapability.objects.get_or_create(
        tenant=event.tenant, staff=staff, class_type=event.class_type
    )
    request = services.create_cover_request(event, None, manager_user, bonus_amount=bonus)
    services.send_cover_offers(request, created_by=manager_user, tier=1)
    return request, CoverOffer.objects.get(cover_request=request, staff=staff)


def _invoice(staff):
    today = timezone.localdate()
    return generate_invoice_for_instructor(staff, today - timedelta(days=20), today + timedelta(days=1))


@pytest.fixture
def upcoming(tenant, class_type, instructor):
    return _class(tenant, class_type, instructor, starts_in=timedelta(days=2))


@pytest.fixture
def ended(tenant, class_type, instructor):
    return _class(tenant, class_type, instructor, starts_in=timedelta(days=-2))


def _cancel(api, request, reason="Not needed"):
    return api.post(
        f"/api/v1/cover/requests/{request.pk}/cancel/", {"cancellation_reason": reason}, format="json"
    )


class TestCancellingStopsTheOffer:
    def test_offers_close_and_the_class_goes_back(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)

        assert _cancel(manager_api, request).status_code == 200

        offer.refresh_from_db()
        upcoming.refresh_from_db()
        assert offer.status == Offer.EXPIRED
        assert upcoming.status == E.SCHEDULED
        assert upcoming.instructor_id == instructor.pk

    def test_a_class_with_no_instructor_goes_back_to_unfilled(self, manager_api, tenant, class_type, instructor_b, manager_user):
        event = _class(tenant, class_type, None, starts_in=timedelta(days=2), status=E.UNFILLED)
        request, _ = _offered(event, instructor_b, manager_user)

        _cancel(manager_api, request)

        event.refresh_from_db()
        assert event.status == E.UNFILLED

    def test_the_old_email_link_no_longer_takes_the_class(self, manager_api, public_api, upcoming, instructor, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)
        _cancel(manager_api, request)

        response = public_api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json"
        )

        assert response.status_code == 404
        assert response.data["reason"] == "cancelled"
        upcoming.refresh_from_db()
        assert upcoming.instructor_id == instructor.pk

    def test_an_offer_left_open_by_an_earlier_cancellation_is_refused(self, public_api, upcoming, instructor, instructor_b, manager_user):
        """Requests cancelled before this fix still have pending offers."""
        request, offer = _offered(upcoming, instructor_b, manager_user)
        CoverRequest.objects.filter(pk=request.pk).update(status=R.CANCELLED)

        response = public_api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json"
        )

        assert response.status_code == 404
        upcoming.refresh_from_db()
        offer.refresh_from_db()
        assert upcoming.instructor_id == instructor.pk
        assert offer.status == Offer.PENDING

    def test_the_notification_button_and_my_calendar_refuse_too(self, tenant, manager_api, upcoming, instructor, instructor_b, manager_user):
        from apps.notifications.models import Notification

        request, offer = _offered(upcoming, instructor_b, manager_user)
        CoverRequest.objects.filter(pk=request.pk).update(status=R.CANCELLED)
        api = _api(instructor_b.user, tenant)
        notice = Notification.objects.get(recipient=instructor_b.user, action_type="accept_cover")

        from_notice = api.post(f"/api/v1/notifications/{notice.pk}/accept-cover/")
        from_calendar = api.post("/api/v1/cover/offers/accept-mine/", {"event": upcoming.pk}, format="json")

        assert from_notice.status_code == 409, from_notice.data
        assert from_calendar.status_code == 409, from_calendar.data
        assert "no longer needed" in from_calendar.data["detail"]
        upcoming.refresh_from_db()
        assert upcoming.instructor_id == instructor.pk

    def test_cancelling_the_class_stops_its_offers(self, manager_api, public_api, upcoming, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)

        assert manager_api.post(f"/api/v1/timetable/events/{upcoming.pk}/cancel/", {}, format="json").status_code == 200

        request.refresh_from_db()
        assert request.status == R.CANCELLED
        response = public_api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json"
        )
        assert response.status_code == 404
        upcoming.refresh_from_db()
        assert upcoming.status == E.CANCELLED

    def test_offers_cannot_be_sent_for_a_cancelled_request(self, manager_api, upcoming, instructor_b, manager_user):
        StaffClassTypeCapability.objects.create(
            tenant=upcoming.tenant, staff=instructor_b, class_type=upcoming.class_type
        )
        request = services.create_cover_request(upcoming, None, manager_user)
        _cancel(manager_api, request)

        response = manager_api.post(
            f"/api/v1/cover/requests/{request.pk}/send-offers/", {"staff_ids": [instructor_b.pk]}, format="json"
        )

        assert response.status_code == 400
        assert not CoverOffer.objects.filter(cover_request=request).exists()

    def test_another_live_request_keeps_the_class_needing_cover(self, manager_api, upcoming, instructor_b, manager_user):
        first, _ = _offered(upcoming, instructor_b, manager_user)
        services.create_cover_request(upcoming, None, manager_user)

        _cancel(manager_api, first)

        upcoming.refresh_from_db()
        assert upcoming.status == E.NEEDS_COVER

    def test_accepting_closes_the_classs_other_requests(self, upcoming, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)
        duplicate = services.create_cover_request(upcoming, None, manager_user)

        services.accept_cover_offer(offer, accepted_by=manager_user)

        duplicate.refresh_from_db()
        assert duplicate.status == R.CANCELLED

    def test_an_expired_request_cannot_be_cancelled_but_does_not_crash(self, manager_api, upcoming, instructor_b, manager_user):
        request, _ = _offered(upcoming, instructor_b, manager_user)
        CoverRequest.objects.filter(pk=request.pk).update(status=R.EXPIRED)
        assert _cancel(manager_api, request).status_code == 400

    def test_the_link_says_when_someone_else_got_there_first(self, tenant, public_api, upcoming, instructor_b, manager_user, class_type):
        from tests.factories import StaffProfileFactory

        other = StaffProfileFactory(tenant=tenant, email="other@test.com")
        StaffClassTypeCapability.objects.create(tenant=tenant, staff=other, class_type=class_type)
        request, offer = _offered(upcoming, instructor_b, manager_user)
        theirs = CoverOffer.objects.get(cover_request=request, staff=other)
        services.accept_cover_offer(offer, accepted_by=None)

        response = public_api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": theirs.accept_code}, format="json"
        )

        assert (response.status_code, response.data["reason"]) == (404, "filled")


class TestUncoveredClasses:
    def _attendance(self, api, event, count=8):
        return api.post(
            "/api/v1/attendance/records/submit-for-event/", {"event": event.pk, "count": count}, format="json"
        )

    def _listed(self, api):
        response = api.get("/api/v1/timetable/events/uncovered/")
        assert response.status_code == 200, response.data
        return [row["id"] for row in response.data["results"]]

    def test_absent_instructor_is_not_paid_when_attendance_is_recorded(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)

        assert self._attendance(manager_api, ended).status_code == 201

        assert _invoice(instructor).total_amount == 0
        assert self._listed(manager_api) == [ended.pk]

    def test_a_class_completed_before_this_release_is_held_back_too(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)

        assert _invoice(instructor).total_amount == 0
        assert self._listed(manager_api) == [ended.pk]

    def test_naming_who_taught_pays_them_and_clears_the_list(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user)
        self._attendance(manager_api, ended)

        response = manager_api.post(
            f"/api/v1/timetable/events/{ended.pk}/assign-instructor/", {"instructor_id": instructor_b.pk}, format="json"
        )

        assert response.status_code == 200
        request.refresh_from_db()
        ended.refresh_from_db()
        assert (request.status, request.accepted_by_id) == (R.ACCEPTED, instructor_b.pk)
        assert ended.status == E.COMPLETED
        assert ended.original_instructor_id == instructor.pk
        assert self._listed(manager_api) == []
        assert _invoice(instructor_b).total_amount == Decimal("50.00")
        assert _invoice(instructor).total_amount == 0

    def test_the_original_instructor_can_be_confirmed_as_the_teacher(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user)
        self._attendance(manager_api, ended)

        manager_api.post(
            f"/api/v1/timetable/events/{ended.pk}/assign-instructor/", {"instructor_id": instructor.pk}, format="json"
        )

        request.refresh_from_db()
        assert request.status == R.CANCELLED
        assert _invoice(instructor).total_amount == Decimal("50.00")
        assert self._listed(manager_api) == []

    def test_cancelling_the_request_after_the_class_still_asks_who_taught(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user)
        _cancel(manager_api, request)
        self._attendance(manager_api, ended)

        assert self._listed(manager_api) == [ended.pk]
        assert _invoice(instructor).total_amount == 0

    def test_only_the_manager_can_fill_a_class_that_has_finished(self, manager_api, public_api, ended, instructor, instructor_b, manager_user, rates):
        """Otherwise an old link would add the class to someone's pay."""
        request, offer = _offered(ended, instructor_b, manager_user)
        self._attendance(manager_api, ended)

        link = public_api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json"
        )
        assert (link.status_code, link.data["reason"]) == (404, "ended")

        board = manager_api.post(f"/api/v1/cover/requests/{request.pk}/accept/", {"offer_id": offer.pk}, format="json")
        assert board.status_code == 200
        ended.refresh_from_db()
        assert ended.status == E.COMPLETED

    def test_what_the_list_shows(self, tenant, manager_api, class_type, instructor, other_tenant):
        nobody = _class(tenant, class_type, None, starts_in=timedelta(days=-1), status=E.UNFILLED)
        _class(tenant, class_type, instructor, starts_in=timedelta(days=-1), status=E.COMPLETED)
        _class(tenant, class_type, None, starts_in=timedelta(days=-1), status=E.CANCELLED)
        _class(tenant, class_type, None, starts_in=timedelta(days=1), status=E.UNFILLED)
        TimetableEventFactory(
            tenant=other_tenant, status=E.UNFILLED,
            start_datetime=timezone.now() - timedelta(days=1),
            end_datetime=timezone.now() - timedelta(hours=23),
        )
        assert self._listed(manager_api) == [nobody.pk]

    def test_the_hourly_clean_up_does_not_complete_it(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        from apps.timetable.tasks import mark_past_events_completed

        request, _ = _offered(ended, instructor_b, manager_user)
        _cancel(manager_api, request)

        mark_past_events_completed()

        assert self._listed(manager_api) == [ended.pk]
        assert _invoice(instructor).total_amount == 0

    def test_it_reads_needs_cover_after_attendance_not_completed(self, manager_api, ended, instructor_b, manager_user):
        _offered(ended, instructor_b, manager_user)
        self._attendance(manager_api, ended)
        assert manager_api.get(f"/api/v1/timetable/events/{ended.pk}/").data["status"] == "needs_cover"

    def test_a_class_already_approved_for_payment_is_not_listed(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        """Approved before this release, so it has been dealt with."""
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        invoice = _invoice(instructor)
        type(invoice).objects.filter(pk=invoice.pk).update(status="manager_approved")
        _offered(ended, instructor_b, manager_user)
        assert self._listed(manager_api) == []

    def test_changing_the_instructor_by_editing_settles_the_request(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)

        response = manager_api.patch(
            f"/api/v1/timetable/events/{upcoming.pk}/", {"instructor": instructor_b.pk, "notes": "Swapped"}, format="json"
        )

        assert response.status_code == 200, response.data
        assert response.data["instructor"] == instructor_b.pk
        request.refresh_from_db()
        upcoming.refresh_from_db()
        assert (request.status, request.accepted_by_id) == (R.ACCEPTED, instructor_b.pk)
        assert (upcoming.status, upcoming.notes) == (E.SCHEDULED, "Swapped")
        assert upcoming.original_instructor_id == instructor.pk

    def test_a_team_leader_can_see_who_to_choose_from(self, tenant, team_leader_user, ended, instructor, instructor_b, manager_user, payroll_user):
        from tests.factories import StaffProfileFactory

        StaffProfileFactory(tenant=tenant, role="payroll", email="pay@test.com", name="Pat Payroll")
        _offered(ended, instructor_b, manager_user)

        data = _api(team_leader_user, tenant).get("/api/v1/timetable/events/uncovered/").data

        assert {t["id"] for t in data["teachers"]} == {instructor.pk, instructor_b.pk}
        assert set(data["teachers"][0]) == {"id", "name", "active"}

    def test_instructors_cannot_see_the_list(self, tenant, instructor):
        api = _api(UserFactory(tenant=tenant, role="instructor"), tenant)
        assert api.get("/api/v1/timetable/events/uncovered/").status_code == 403

    def test_assigning_an_upcoming_class_closes_its_request(self, manager_api, public_api, upcoming, instructor, instructor_b, manager_user):
        from tests.factories import StaffProfileFactory

        chosen = StaffProfileFactory(tenant=upcoming.tenant, email="chosen@test.com")
        request, offer = _offered(upcoming, instructor_b, manager_user)

        manager_api.post(
            f"/api/v1/timetable/events/{upcoming.pk}/assign-instructor/", {"instructor_id": chosen.pk}, format="json"
        )

        request.refresh_from_db()
        offer.refresh_from_db()
        assert (request.status, offer.status) == (R.ACCEPTED, Offer.EXPIRED)


class TestCoverBonusIsPaid:
    def _taught(self, event):
        start = timezone.now() - timedelta(days=1)
        TimetableEvent.objects.filter(pk=event.pk).update(
            start_datetime=start, end_datetime=start + timedelta(hours=1), status=E.COMPLETED
        )

    def test_the_cover_instructor_gets_the_offered_bonus(self, upcoming, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20.00"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        self._taught(upcoming)

        invoice = _invoice(instructor_b)

        assert invoice.total_amount == Decimal("70.00")
        line = InvoiceLineItem.objects.get(invoice=invoice, is_bonus=True)
        assert line.amount == Decimal("20.00")
        assert line.description.startswith("Cover bonus")

    def test_a_manager_assigned_cover_gets_it_too(self, manager_api, upcoming, instructor_b, manager_user, rates):
        _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20.00"))
        manager_api.post(
            f"/api/v1/timetable/events/{upcoming.pk}/assign-instructor/", {"instructor_id": instructor_b.pk}, format="json"
        )
        self._taught(upcoming)
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_no_bonus_when_the_original_instructor_teaches_after_all(self, manager_api, upcoming, instructor, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20.00"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        manager_api.post(
            f"/api/v1/timetable/events/{upcoming.pk}/assign-instructor/", {"instructor_id": instructor.pk}, format="json"
        )
        self._taught(upcoming)
        assert _invoice(instructor).total_amount == Decimal("50.00")
