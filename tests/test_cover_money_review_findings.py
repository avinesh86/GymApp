"""Ways the review of the cover and invoice fixes found to pay the wrong person,
the wrong amount, or across gyms. Each test is one of them, closed."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.cover import services
from apps.cover.models import CoverOffer, CoverRequest
from apps.cover.tasks import expire_stale_cover_requests
from apps.invoices.models import Invoice, InvoiceLineItem
from apps.invoices.services import reject_invoice, submit_invoice
from apps.timetable.models import TimetableEvent
from tests.factories import StaffProfileFactory, TimetableEventFactory
from tests.test_cover_cancel_and_uncovered import (  # noqa: F401  (fixtures)
    E, R, _api, _cancel, _class, _invoice, _offered, ended, manager_api, public_api, rates, upcoming,
)

pytestmark = pytest.mark.django_db
S = Invoice.Status


def _attendance(api, event, count=8):
    return api.post("/api/v1/attendance/records/submit-for-event/", {"event": event.pk, "count": count}, format="json")


def _assign(api, event, staff):
    return api.post(
        f"/api/v1/timetable/events/{event.pk}/assign-instructor/",
        {"instructor_id": staff.pk if staff else None}, format="json",
    )


def _listed(api):
    return [row["id"] for row in api.get("/api/v1/timetable/events/uncovered/").data["results"]]


class TestAfterTheRequestExpires:
    """The scheduled job expires a request soon after its class ends, so this is
    the state most classes are in when a manager settles them."""

    def test_the_cover_still_gets_the_bonus_and_the_original_is_kept(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        expire_stale_cover_requests()
        _attendance(manager_api, ended)

        _assign(manager_api, ended, instructor_b)

        request.refresh_from_db()
        ended.refresh_from_db()
        assert (request.status, request.accepted_by_id) == (R.ACCEPTED, instructor_b.pk)
        assert ended.original_instructor_id == instructor.pk
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_a_class_completed_before_this_release_is_still_held_back(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        expire_stale_cover_requests()

        assert _listed(manager_api) == [ended.pk]
        assert _invoice(instructor).total_amount == 0

    def test_a_manager_can_still_accept_an_offer(self, manager_api, public_api, ended, instructor_b, manager_user):
        request, offer = _offered(ended, instructor_b, manager_user)
        expire_stale_cover_requests()

        link = public_api.post("/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json")
        assert link.data["reason"] == "ended"
        board = manager_api.post(f"/api/v1/cover/requests/{request.pk}/accept/", {"offer_id": offer.pk}, format="json")
        assert board.status_code == 200

    def test_an_older_repeat_request_does_not_hold_back_a_covered_class(self, upcoming, instructor_b, manager_user, rates):
        """Before this release, accepting one request left a repeat of it open."""
        repeat = services.create_cover_request(upcoming, None, manager_user)
        _, offer = _offered(upcoming, instructor_b, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        CoverRequest.objects.filter(pk=repeat.pk).update(status=R.EXPIRED)
        start = timezone.now() - timedelta(days=1)
        TimetableEvent.objects.filter(pk=upcoming.pk).update(
            start_datetime=start, end_datetime=start + timedelta(hours=1), status=E.COMPLETED
        )
        assert _invoice(instructor_b).total_amount == Decimal("50.00")


class TestCancellingAndDenying:
    def test_cancelling_an_old_request_does_not_pay_the_absent_instructor(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user)
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)

        _cancel(manager_api, request)

        assert _listed(manager_api) == [ended.pk]
        assert _invoice(instructor).total_amount == 0

    def test_cancelling_while_the_class_is_running_does_not_either(self, tenant, class_type, manager_api, instructor, instructor_b, manager_user, rates):
        running = _class(tenant, class_type, instructor, starts_in=timedelta(minutes=-30))
        request, _ = _offered(running, instructor_b, manager_user)
        _cancel(manager_api, request, "Nobody could cover")
        running.refresh_from_db()
        assert running.status == E.NEEDS_COVER

    def test_a_denied_request_puts_an_upcoming_class_back(self, manager_api, upcoming, manager_user):
        request = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        assert manager_api.post(f"/api/v1/cover/requests/{request.pk}/deny/", {}, format="json").status_code == 200
        upcoming.refresh_from_db()
        assert upcoming.status == E.SCHEDULED

    def test_cover_cannot_be_requested_for_a_cancelled_class(self, manager_api, upcoming):
        TimetableEvent.objects.filter(pk=upcoming.pk).update(status=E.CANCELLED)
        response = manager_api.post("/api/v1/cover/requests/", {"timetable_event": upcoming.pk}, format="json")
        assert response.status_code == 400
        upcoming.refresh_from_db()
        assert upcoming.status == E.CANCELLED

    def test_offers_from_a_stale_page_do_not_reopen_a_cancelled_request(self, upcoming, instructor_b, manager_user):
        request, _ = _offered(upcoming, instructor_b, manager_user)
        other = StaffProfileFactory(tenant=upcoming.tenant, email="late@test.com")
        stale = CoverRequest.objects.get(pk=request.pk)
        services.cancel_cover_request(request, manager_user, "No longer needed")

        assert services._create_offers(stale, [other], manager_user) == []

        request.refresh_from_db()
        assert request.status == R.CANCELLED
        assert not CoverOffer.objects.filter(cover_request=request, staff=other).exists()


class TestBonusGoesToTheRightPerson:
    def _taught(self, event):
        start = timezone.now() - timedelta(days=1)
        TimetableEvent.objects.filter(pk=event.pk).update(
            start_datetime=start, end_datetime=start + timedelta(hours=1), status=E.COMPLETED
        )

    def test_clearing_the_request_off_the_board_keeps_it(self, manager_api, upcoming, instructor_b, manager_user, rates):
        request, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        self._taught(upcoming)
        assert manager_api.delete(f"/api/v1/cover/requests/{request.pk}/").status_code == 204
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_unassigning_then_reassigning_the_original_pays_no_bonus(self, manager_api, upcoming, instructor, instructor_b, manager_user, rates):
        _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        _assign(manager_api, upcoming, None)
        _assign(manager_api, upcoming, instructor)
        self._taught(upcoming)
        assert _invoice(instructor).total_amount == Decimal("50.00")

    def test_the_original_is_paid_it_when_they_cover_for_their_cover(self, upcoming, instructor, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        upcoming.refresh_from_db()
        _, back = _offered(upcoming, instructor, manager_user, bonus=Decimal("30"))
        services.accept_cover_offer(back, accepted_by=manager_user)
        self._taught(upcoming)
        assert _invoice(instructor).total_amount == Decimal("80.00")


class TestClassesSettledLate:
    @pytest.fixture
    def taught(self, tenant, class_type, instructor_b):
        """A class instructor B simply taught, five days ago."""
        return _class(tenant, class_type, instructor_b, starts_in=timedelta(days=-5), status=E.COMPLETED)

    def test_it_joins_the_open_draft(self, manager_api, taught, ended, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)
        _attendance(manager_api, ended)
        draft = _invoice(instructor_b)
        assert draft.total_amount == Decimal("50.00")

        _assign(manager_api, ended, instructor_b)

        again = _invoice(instructor_b)
        assert (again.pk, again.total_amount) == (draft.pk, Decimal("100.00"))
        assert _invoice(instructor_b).total_amount == Decimal("100.00")

    def test_after_submitting_only_the_new_class_is_invoiced(self, manager_api, taught, ended, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)
        _attendance(manager_api, ended)
        first = submit_invoice(_invoice(instructor_b), instructor_b.user)
        _assign(manager_api, ended, instructor_b)

        second = _invoice(instructor_b)

        assert second.pk != first.pk
        assert second.total_amount == Decimal("50.00")
        # And with nothing new, there's no third.
        submit_invoice(second, instructor_b.user)
        assert _invoice(instructor_b).pk == second.pk
        assert Invoice.objects.filter(instructor=instructor_b).count() == 2

    def test_a_line_the_instructor_removed_stays_removed(self, tenant, taught, instructor_b, rates):
        draft = _invoice(instructor_b)
        api = _api(instructor_b.user, tenant)
        line = draft.line_items.get()
        assert api.delete(f"/api/v1/invoices/{draft.pk}/line-items/{line.pk}/").status_code == 204
        assert _invoice(instructor_b).total_amount == 0

    def test_the_class_leaves_the_absent_instructors_draft(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        """Drafted before this release, when the class still counted as theirs."""
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        draft = _invoice(instructor)
        assert draft.total_amount == Decimal("50.00")
        ended.refresh_from_db()
        _offered(ended, instructor_b, manager_user)
        assert _listed(manager_api) == [ended.pk]
        _attendance(manager_api, ended)

        _assign(manager_api, ended, instructor_b)

        draft.refresh_from_db()
        assert draft.total_amount == 0
        assert _invoice(instructor_b).total_amount == Decimal("50.00")

    def test_an_invoice_with_an_unsettled_class_cannot_be_approved(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        invoice = submit_invoice(_invoice(instructor), instructor.user)
        ended.refresh_from_db()
        _offered(ended, instructor_b, manager_user)

        refused = manager_api.post(f"/api/v1/invoices/{invoice.pk}/approve/", {}, format="json")

        assert refused.status_code == 409
        assert "Cover Board" in refused.data["detail"]
        _assign(manager_api, ended, instructor)
        assert manager_api.post(f"/api/v1/invoices/{invoice.pk}/approve/", {}, format="json").status_code == 200

    def test_rejecting_takes_off_a_class_someone_else_taught(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        invoice = submit_invoice(_invoice(instructor), instructor.user)
        _assign(manager_api, ended, instructor_b)
        invoice.refresh_from_db()
        assert invoice.total_amount == Decimal("50.00")

        reject_invoice(invoice, manager_user, "Taught by someone else")

        invoice.refresh_from_db()
        assert invoice.total_amount == 0


class TestWhatAnInstructorCannotChange:
    def test_the_bonus_on_a_cover_request(self, tenant, upcoming, instructor, instructor_b, manager_user):
        request, _ = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        api = _api(instructor_b.user, tenant)
        assert api.patch(f"/api/v1/cover/requests/{request.pk}/", {"bonus_amount": "5000"}, format="json").status_code == 405

        own = _api(instructor.user, tenant).post(
            "/api/v1/cover/requests/", {"timetable_event": upcoming.pk, "bonus_amount": "5000"}, format="json"
        )
        assert own.status_code == 201, own.data
        assert CoverRequest.objects.get(pk=own.data["id"]).bonus_amount == 0

    def test_a_bonus_cannot_be_negative(self, manager_api, upcoming):
        response = manager_api.post(
            "/api/v1/cover/requests/", {"timetable_event": upcoming.pk, "bonus_amount": "-5"}, format="json"
        )
        assert response.status_code == 400

    def test_other_peoples_accept_codes_are_not_shown(self, tenant, upcoming, instructor, instructor_b, manager_user):
        request, offer = _offered(upcoming, instructor_b, manager_user)
        response = _api(instructor.user, tenant).get(f"/api/v1/cover/requests/{request.pk}/")
        assert response.status_code == 200
        assert offer.accept_code not in str(response.data)

    def test_what_a_line_pays_for(self, tenant, ended, instructor_b, rates):
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED, instructor=instructor_b)
        draft = _invoice(instructor_b)
        line = draft.line_items.get()
        api = _api(instructor_b.user, tenant)

        api.patch(
            f"/api/v1/invoices/{draft.pk}/line-items/{line.pk}/",
            {"is_bonus": True, "timetable_event": None}, format="json",
        )

        line.refresh_from_db()
        assert (line.is_bonus, line.timetable_event_id) == (False, ended.pk)

    def test_a_line_added_by_hand_does_not_hide_an_uncovered_class(self, tenant, manager_api, ended, instructor, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user)
        draft = _invoice(instructor)
        added = _api(instructor.user, tenant).post(
            f"/api/v1/invoices/{draft.pk}/line-items/",
            {"timetable_event": ended.pk, "description": "Mine", "quantity": "1", "rate": "50"}, format="json",
        )
        assert added.status_code == 201, added.data
        invoice = submit_invoice(Invoice.objects.get(pk=draft.pk), instructor.user)

        assert _listed(manager_api) == [ended.pk]
        assert manager_api.post(f"/api/v1/invoices/{invoice.pk}/approve/", {}, format="json").status_code == 409


class TestOtherGyms:
    def test_a_line_cannot_point_at_their_class(self, tenant, other_tenant, instructor_b, rates):
        theirs = TimetableEventFactory(tenant=other_tenant)
        draft = _invoice(instructor_b)
        response = _api(instructor_b.user, tenant).post(
            f"/api/v1/invoices/{draft.pk}/line-items/",
            {"timetable_event": theirs.pk, "description": "x", "quantity": "1", "rate": "5"}, format="json",
        )
        assert response.status_code == 400

    def test_their_rows_do_not_touch_our_pay(self, tenant, other_tenant, manager_api, ended, instructor, rates):
        """Rows already pointing across gyms, from before that was refused."""
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        CoverRequest.objects.create(tenant=other_tenant, timetable_event=ended, status=R.OPEN)
        CoverRequest.objects.create(
            tenant=other_tenant, timetable_event=ended, status=R.ACCEPTED, accepted_by=instructor,
            accepted_at=timezone.now(), bonus_amount=500,
        )
        assert _listed(manager_api) == []
        assert _invoice(instructor).total_amount == Decimal("50.00")


class TestEditingAClass:
    def test_a_cancelled_class_stays_cancelled(self, manager_api, upcoming, instructor_b):
        TimetableEvent.objects.filter(pk=upcoming.pk).update(status=E.CANCELLED)
        manager_api.patch(f"/api/v1/timetable/events/{upcoming.pk}/", {"instructor": instructor_b.pk}, format="json")
        upcoming.refresh_from_db()
        assert upcoming.status == E.CANCELLED

    def test_status_cannot_be_set_past_the_cover_check(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user)
        _cancel(manager_api, request)
        manager_api.patch(f"/api/v1/timetable/events/{ended.pk}/", {"status": "completed"}, format="json")
        assert _invoice(instructor).total_amount == 0


def test_my_calendar_takes_the_live_offer_over_a_dead_one(tenant, upcoming, instructor_b, manager_user):
    old, _ = _offered(upcoming, instructor_b, manager_user)
    CoverRequest.objects.filter(pk=old.pk).update(status=R.CANCELLED)  # as cancelling used to leave it
    _offered(upcoming, instructor_b, manager_user)

    response = _api(instructor_b.user, tenant).post(
        "/api/v1/cover/offers/accept-mine/", {"event": upcoming.pk}, format="json"
    )
    assert response.status_code == 200, response.data


def test_two_offers_sharing_a_code_do_not_crash_the_link(public_api, tenant, class_type, upcoming, instructor, instructor_b, manager_user):
    _, old = _offered(_class(tenant, class_type, instructor, starts_in=timedelta(days=3)), instructor_b, manager_user)
    _, live = _offered(upcoming, instructor_b, manager_user)
    CoverOffer.objects.filter(pk=old.pk).update(accept_code=live.accept_code, status=CoverOffer.Status.EXPIRED)
    response = public_api.post("/api/v1/cover/offers/accept-by-code/", {"accept_code": live.accept_code}, format="json")
    assert response.status_code == 200


def test_the_line_kept_by_hand_is_not_billed_twice(tenant, class_type, instructor_b, rates):
    """An instructor who added a class themselves doesn't get it again."""
    event = _class(tenant, class_type, instructor_b, starts_in=timedelta(days=-3))
    draft = _invoice(instructor_b)
    InvoiceLineItem.objects.create(
        tenant=tenant, invoice=draft, timetable_event=event, description="By hand",
        quantity=1, rate=Decimal("50"), is_manual_adjustment=True,
    )
    draft.recalculate_total()
    TimetableEvent.objects.filter(pk=event.pk).update(status=E.COMPLETED)
    assert _invoice(instructor_b).total_amount == Decimal("50.00")
