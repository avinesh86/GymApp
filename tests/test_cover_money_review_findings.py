"""Ways the review of the cover and invoice fixes found to pay the wrong person,
the wrong amount, or across gyms. Each test is one of them, closed."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.attendance.models import AttendanceRecord
from apps.cover import services
from apps.cover.models import Absence, CoverOffer, CoverRequest
from apps.cover.tasks import expire_stale_cover_requests, send_cover_reminders
from apps.invoices.models import Invoice, InvoiceLineItem
from apps.invoices.services import reject_invoice, submit_invoice
from apps.invoices.tasks import auto_generate_invoices
from apps.notifications.models import Notification
from apps.tenants.models import TenantSettings
from apps.timetable.models import ClassBonus, TimetableEvent
from tests.factories import StaffPayRateFactory, StaffProfileFactory, TimetableEventFactory
from tests.test_cover_cancel_and_uncovered import (  # noqa: F401  (fixtures)
    E, R, _api, _cancel, _class, _invoice, _offered, ended, manager_api, public_api, rates, upcoming,
)

pytestmark = pytest.mark.django_db
S = Invoice.Status


def _attendance(api, event, count=8):
    return api.post("/api/v1/attendance/records/submit-for-event/", {"event": event.pk, "count": count}, format="json")


def _assign(api, event, staff, **extra):
    return api.post(
        f"/api/v1/timetable/events/{event.pk}/assign-instructor/",
        {"instructor_id": staff.pk if staff else None, **extra}, format="json",
    )


def _listed(api):
    return [row["id"] for row in api.get("/api/v1/timetable/events/uncovered/").data["results"]]


class TestAfterTheRequestExpires:
    """The scheduled job expires a request soon after its class ends, so this is
    the state most classes are in when a manager settles them."""

    def test_the_manager_can_add_the_bonus_and_the_original_is_kept(self, manager_api, ended, instructor, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        expire_stale_cover_requests()
        _attendance(manager_api, ended)

        _assign(manager_api, ended, instructor_b, include_cover_bonus=True)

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

    def test_a_denied_request_leaves_the_class_without_an_instructor(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        request = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        assert manager_api.post(f"/api/v1/cover/requests/{request.pk}/deny/", {}, format="json").status_code == 200
        upcoming.refresh_from_db()
        assert (upcoming.status, upcoming.instructor_id) == (E.UNFILLED, None)
        assert upcoming.original_instructor_id == instructor.pk
        card = manager_api.get(f"/api/v1/cover/requests/{request.pk}/").data
        assert card["original_instructor_name"] == instructor.name

    def test_a_denied_class_pays_the_original_only_once_they_are_put_back(self, manager_api, ended, instructor, manager_user, rates):
        request = services.create_cover_request(ended, None, manager_user, initial_status=R.PENDING_APPROVAL)
        manager_api.post(f"/api/v1/cover/requests/{request.pk}/deny/", {}, format="json")
        _attendance(manager_api, ended)
        assert _listed(manager_api) == [ended.pk]
        assert _invoice(instructor).total_amount == 0

        _assign(manager_api, ended, instructor)

        assert _listed(manager_api) == []
        assert _invoice(instructor).total_amount == Decimal("50.00")

    def test_denying_one_request_leaves_another_running(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        _offered(upcoming, instructor_b, manager_user)
        repeat = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        manager_api.post(f"/api/v1/cover/requests/{repeat.pk}/deny/", {}, format="json")
        upcoming.refresh_from_db()
        assert (upcoming.status, upcoming.instructor_id) == (E.NEEDS_COVER, None)

    def test_cancelling_the_other_request_does_not_put_a_denied_instructor_back(self, manager_api, upcoming, instructor_b, manager_user):
        running, _ = _offered(upcoming, instructor_b, manager_user)
        repeat = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        manager_api.post(f"/api/v1/cover/requests/{repeat.pk}/deny/", {}, format="json")
        _cancel(manager_api, running)
        upcoming.refresh_from_db()
        assert (upcoming.status, upcoming.instructor_id) == (E.UNFILLED, None)

    def test_the_instructor_is_told_they_are_off_the_class(self, manager_api, upcoming, instructor, manager_user):
        request = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        manager_api.post(f"/api/v1/cover/requests/{request.pk}/deny/", {}, format="json")
        notice = Notification.objects.get(recipient=instructor.user, title="Cover request denied")
        assert "taken off" in notice.body

    def test_someone_taken_off_a_class_is_not_offered_it_back(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        """B took A's class on, then couldn't teach it either."""
        _, offer = _offered(upcoming, instructor_b, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        upcoming.refresh_from_db()
        denied = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        manager_api.post(f"/api/v1/cover/requests/{denied.pk}/deny/", {}, format="json")
        upcoming.refresh_from_db()

        again = services.create_cover_request(upcoming, None, manager_user, bonus_amount=Decimal("20"))

        asked = {s.pk for s in services.find_eligible_instructors(again)}
        assert not asked & {instructor.pk, instructor_b.pk}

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

    def test_denying_a_leftover_repeat_leaves_the_cover_on_the_class(self, manager_api, upcoming, instructor_b, manager_user):
        """Before this release, accepting one request left a repeat of it open."""
        repeat = services.create_cover_request(upcoming, None, manager_user, initial_status=R.PENDING_APPROVAL)
        _, offer = _offered(upcoming, instructor_b, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        CoverRequest.objects.filter(pk=repeat.pk).update(status=R.PENDING_APPROVAL)
        url = f"/api/v1/cover/requests/{repeat.pk}/"
        assert manager_api.get(url).data["already_covered"] is True

        assert manager_api.post(f"{url}deny/", {}, format="json").status_code == 200

        upcoming.refresh_from_db()
        assert (upcoming.status, upcoming.instructor_id) == (E.SCHEDULED, instructor_b.pk)
        assert not Notification.objects.filter(title="Cover request denied").exists()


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
    def test_the_bonus_on_a_cover_request(self, tenant, class_type, upcoming, instructor, instructor_b, manager_user):
        request, _ = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        api = _api(instructor_b.user, tenant)
        assert api.patch(f"/api/v1/cover/requests/{request.pk}/", {"bonus_amount": "5000"}, format="json").status_code == 405

        another = _class(tenant, class_type, instructor, starts_in=timedelta(days=4))
        own = _api(instructor.user, tenant).post(
            "/api/v1/cover/requests/", {"timetable_event": another.pk, "bonus_amount": "5000"}, format="json"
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


# ─── Found by the second review ───────────────────────────────────────────────

def _approve(api, invoice):
    return api.post(f"/api/v1/invoices/{invoice.pk}/approve/", {}, format="json")


class TestApprovingOnlyWhatTheyTaught:
    @pytest.fixture
    def submitted(self, ended, instructor, rates):
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        return submit_invoice(_invoice(instructor), instructor.user)

    def test_not_once_someone_else_is_recorded(self, manager_api, submitted, ended, instructor_b, manager_user):
        ended.refresh_from_db()
        _offered(ended, instructor_b, manager_user)
        assert _approve(manager_api, submitted).data["code"] == "teacher_not_confirmed"
        _assign(manager_api, ended, instructor_b)

        refused = _approve(manager_api, submitted)

        assert (refused.status_code, refused.data["code"]) == (409, "not_their_class")
        assert "Reject this invoice" in refused.data["detail"]

    def test_nor_once_the_class_did_not_run(self, manager_api, submitted, ended):
        manager_api.post(f"/api/v1/timetable/events/{ended.pk}/cancel/", {"reason": "Did not run"}, format="json")
        assert _approve(manager_api, submitted).status_code == 409

        reject_invoice(submitted, None, "Did not run")
        submitted.refresh_from_db()
        assert submitted.total_amount == 0

    def test_rejecting_takes_off_a_wrong_class_added_by_hand(self, manager_api, submitted, ended, instructor_b):
        submitted.line_items.update(is_manual_adjustment=True)
        _assign(manager_api, ended, instructor_b)
        reject_invoice(submitted, None, "Not theirs")
        submitted.refresh_from_db()
        assert submitted.total_amount == 0

    def test_rejecting_takes_off_a_class_on_their_other_invoice(self, tenant, submitted, ended, instructor):
        twin = Invoice.objects.create(
            tenant=tenant, instructor=instructor, period_start=submitted.period_start,
            period_end=submitted.period_end, status=S.SUBMITTED,
        )
        InvoiceLineItem.objects.create(
            tenant=tenant, invoice=twin, timetable_event=ended, description="Again", quantity=1, rate=Decimal("50"),
        )
        twin.recalculate_total()
        reject_invoice(twin, None, "Already invoiced")
        reject_invoice(submitted, None, "And this one")
        twin.refresh_from_db()
        submitted.refresh_from_db()
        # Off one of them, but not off both.
        assert (twin.total_amount, submitted.total_amount) == (0, Decimal("50.00"))

    def test_submitting_leaves_off_a_class_someone_else_taught(self, ended, instructor, instructor_b, rates):
        TimetableEvent.objects.filter(pk=ended.pk).update(status=E.COMPLETED)
        draft = _invoice(instructor)
        TimetableEvent.objects.filter(pk=ended.pk).update(instructor=instructor_b)  # reassigned before this release
        submit_invoice(draft, instructor.user)
        draft.refresh_from_db()
        assert draft.total_amount == 0


class TestDraftsKeepUp:
    @pytest.fixture
    def taught(self, tenant, class_type, instructor_b):
        return _class(tenant, class_type, instructor_b, starts_in=timedelta(days=-5), status=E.COMPLETED)

    def test_with_attendance_entered_after_the_draft(self, tenant, class_type, taught, instructor_b):
        StaffPayRateFactory(
            tenant=tenant, staff=instructor_b, rate_type="per_head", amount=0, per_head_rate=Decimal("5"),
            effective_from=timezone.localdate() - timedelta(days=60),
        )
        ClassBonus.objects.create(
            tenant=tenant, class_type=class_type, name="Full house",
            bonus_type=ClassBonus.BonusType.ATTENDANCE_THRESHOLD, threshold=15, bonus_amount=Decimal("10"),
        )
        assert _invoice(instructor_b).total_amount == 0
        record = AttendanceRecord.objects.create(tenant=tenant, timetable_event=taught, count=20)
        assert _invoice(instructor_b).total_amount == Decimal("110.00")
        record.count = 10
        record.save()
        assert _invoice(instructor_b).total_amount == Decimal("50.00")

    def test_but_keep_what_someone_changed(self, tenant, taught, instructor_b, rates):
        draft = _invoice(instructor_b)
        line = draft.line_items.get()
        _api(instructor_b.user, tenant).patch(
            f"/api/v1/invoices/{draft.pk}/line-items/{line.pk}/", {"rate": "45"}, format="json"
        )
        assert _invoice(instructor_b).total_amount == Decimal("45.00")

    def test_a_removed_class_stays_off_the_next_invoice_too(self, tenant, class_type, taught, instructor_b, rates):
        """With its bonuses, which could otherwise be collected again and again."""
        ClassBonus.objects.create(
            tenant=tenant, class_type=class_type, name="Flat",
            bonus_type=ClassBonus.BonusType.FLAT_BONUS, bonus_amount=Decimal("20"),
        )
        draft = _invoice(instructor_b)
        assert draft.total_amount == Decimal("70.00")
        line = draft.line_items.get(is_bonus=False)
        _api(instructor_b.user, tenant).delete(f"/api/v1/invoices/{draft.pk}/line-items/{line.pk}/")
        draft.refresh_from_db()
        assert draft.total_amount == 0

        submit_invoice(draft, instructor_b.user)
        assert _invoice(instructor_b).pk == draft.pk

    def test_lines_removed_before_this_release_stay_removed(self, taught, instructor_b, rates):
        draft = _invoice(instructor_b)
        draft.line_items.get().soft_delete(deleted_by=instructor_b.user)
        assert _invoice(instructor_b).total_amount == 0

    def test_older_drafts_gain_the_cover_bonus(self, upcoming, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        TestBonusGoesToTheRightPerson()._taught(upcoming)
        draft = _invoice(instructor_b)
        draft.line_items.filter(is_bonus=True).delete()
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_the_job_picks_up_classes_settled_after_their_period(self, tenant, class_type, instructor_b, rates):
        TenantSettings.objects.update_or_create(tenant=tenant, defaults={"invoice_frequency": "weekly"})
        today = timezone.localdate()
        last_week = _class(
            tenant, class_type, instructor_b, status=E.COMPLETED,
            starts_in=timedelta(days=-(today.weekday() + 4)),
        )
        auto_generate_invoices()
        auto_generate_invoices()
        assert InvoiceLineItem.objects.filter(timetable_event=last_week, is_deleted=False).count() == 1
        # The other instructor has nothing from last week, so gets no empty invoice for it.
        assert Invoice.objects.filter(tenant=tenant, total_amount=0, period_end__lt=today).count() == 0


class TestSettlingCover:
    def test_after_the_expired_request_was_cleared_off_the_board(self, manager_api, ended, instructor_b, manager_user, rates):
        request, _ = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        expire_stale_cover_requests()
        assert manager_api.delete(f"/api/v1/cover/requests/{request.pk}/").status_code == 204
        _attendance(manager_api, ended)
        _assign(manager_api, ended, instructor_b, include_cover_bonus=True)
        assert _listed(manager_api) == []
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_a_cancelled_class_cannot_be_assigned(self, manager_api, upcoming, instructor_b):
        TimetableEvent.objects.filter(pk=upcoming.pk).update(status=E.CANCELLED)
        assert _assign(manager_api, upcoming, instructor_b).status_code == 400
        assert _assign(manager_api, upcoming, None).status_code == 400
        upcoming.refresh_from_db()
        assert upcoming.status == E.CANCELLED

    def test_the_original_is_not_offered_their_own_class_once_taken_off_it(self, manager_api, upcoming, instructor, instructor_b, manager_user):
        request, _ = _offered(upcoming, instructor_b, manager_user)
        services.StaffClassTypeCapability.objects.get_or_create(
            tenant=upcoming.tenant, staff=instructor, class_type=upcoming.class_type
        )
        _assign(manager_api, upcoming, None)
        manager_api.post(
            f"/api/v1/cover/requests/{request.pk}/send-offers/", {"staff_ids": [instructor.pk]}, format="json"
        )
        assert not CoverOffer.objects.filter(cover_request=request, staff=instructor).exists()

    def test_an_instructor_cannot_request_cover_twice(self, tenant, upcoming, instructor, instructor_b, manager_user):
        _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        response = _api(instructor.user, tenant).post(
            "/api/v1/cover/requests/", {"timetable_event": upcoming.pk}, format="json"
        )
        assert response.status_code == 400
        assert "already" in str(response.data)

    def test_a_repeat_from_before_does_not_wipe_the_bonus(self, manager_api, upcoming, instructor_b, manager_user):
        offered, _ = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.create_cover_request(upcoming, None, manager_user)
        _assign(manager_api, upcoming, instructor_b)
        offered.refresh_from_db()
        assert offered.status == R.ACCEPTED

    def test_a_newer_repeat_does_not_hold_back_a_covered_class(self, upcoming, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user)
        repeat = services.create_cover_request(upcoming, None, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        CoverRequest.objects.filter(pk=repeat.pk).update(status=R.EXPIRED)  # as accepting used to leave it
        TestBonusGoesToTheRightPerson()._taught(upcoming)
        assert _invoice(instructor_b).total_amount == Decimal("50.00")

    def test_a_request_from_a_stale_copy_does_not_revive_a_cancelled_class(self, upcoming, manager_user):
        stale = TimetableEvent.objects.get(pk=upcoming.pk)
        TimetableEvent.objects.filter(pk=upcoming.pk).update(status=E.CANCELLED)
        with pytest.raises(ValueError):
            services.create_cover_request(stale, None, manager_user)
        upcoming.refresh_from_db()
        assert upcoming.status == E.CANCELLED

    def test_no_reminders_for_a_class_cancelled_before_this_release(self, upcoming, instructor_b, manager_user):
        _offered(upcoming, instructor_b, manager_user)
        TimetableEvent.objects.filter(pk=upcoming.pk).update(status=E.CANCELLED)
        Notification.objects.all().delete()
        assert send_cover_reminders() == 0


class TestWhatTheLinkSays:
    def _reason(self, api, offer):
        return api.post(
            "/api/v1/cover/offers/accept-by-code/", {"accept_code": offer.accept_code}, format="json"
        ).data["reason"]

    def test_that_the_class_is_already_theirs(self, manager_api, public_api, upcoming, instructor_b, manager_user):
        _, offer = _offered(upcoming, instructor_b, manager_user)
        _assign(manager_api, upcoming, instructor_b)
        assert self._reason(public_api, offer) == "yours"

    def test_that_a_class_they_accepted_was_cancelled(self, manager_api, public_api, upcoming, instructor_b, manager_user):
        _, offer = _offered(upcoming, instructor_b, manager_user)
        services.accept_cover_offer(offer, accepted_by=manager_user)
        manager_api.post(f"/api/v1/timetable/events/{upcoming.pk}/cancel/", {"reason": "Flood"}, format="json")
        assert self._reason(public_api, offer) == "cancelled"


class TestMoreFromOtherGyms:
    @pytest.fixture
    def theirs(self, other_tenant):
        return StaffProfileFactory(tenant=other_tenant, email="theirs@test.com")

    def test_an_invoice_cannot_be_moved_to_someone_else(self, tenant, theirs, instructor_b, rates):
        draft = _invoice(instructor_b)
        response = _api(instructor_b.user, tenant).patch(
            f"/api/v1/invoices/{draft.pk}/", {"instructor": theirs.pk, "period_end": "2020-01-01"}, format="json"
        )
        assert theirs.name not in str(response.data)
        before = draft.period_end
        draft.refresh_from_db()
        assert (draft.instructor_id, draft.period_end) == (instructor_b.pk, before)

    def test_their_staff_cannot_be_put_on_our_records(self, manager_api, tenant, upcoming, instructor, theirs):
        assert manager_api.patch(
            f"/api/v1/timetable/events/{upcoming.pk}/", {"instructor": theirs.pk}, format="json"
        ).status_code == 400
        absence = Absence.objects.create(tenant=tenant, staff=instructor, reason="Sick")
        assert manager_api.patch(
            f"/api/v1/cover/absences/{absence.pk}/", {"staff": theirs.pk}, format="json"
        ).status_code == 400

    def test_offers_only_change_by_accepting_them(self, manager_api, upcoming, instructor_b, theirs, manager_user):
        _, offer = _offered(upcoming, instructor_b, manager_user)
        url = f"/api/v1/cover/offers/{offer.pk}/"
        assert manager_api.patch(url, {"staff": theirs.pk}, format="json").status_code == 405
        assert manager_api.delete(url).status_code == 405

    def test_cover_for_their_class_is_refused(self, manager_api, other_tenant):
        event = TimetableEventFactory(tenant=other_tenant)
        response = manager_api.post("/api/v1/cover/requests/", {"timetable_event": event.pk}, format="json")
        assert response.status_code == 400


def test_why_someone_is_away_is_private(tenant, manager_api, upcoming, instructor, instructor_b, manager_user):
    absence = Absence.objects.create(tenant=tenant, staff=instructor, reason="Private medical")
    request = services.create_cover_request(upcoming, absence, manager_user, requested_by=instructor.user)
    url = f"/api/v1/cover/requests/{request.pk}/"
    assert "Private medical" in str(manager_api.get(url).data)
    assert "Private medical" in str(_api(instructor.user, tenant).get(url).data)
    assert "Private medical" not in str(_api(instructor_b.user, tenant).get(url).data)


def test_an_instructor_cannot_use_someone_elses_absence(tenant, upcoming, instructor, instructor_b):
    absence = Absence.objects.create(tenant=tenant, staff=instructor_b, reason="Private")
    response = _api(instructor.user, tenant).post(
        "/api/v1/cover/requests/", {"timetable_event": upcoming.pk, "absence": absence.pk}, format="json"
    )
    assert response.status_code == 403


class TestBonusOnceTheClassHasFinished:
    """The owner's rule: the bonus isn't automatic then. A manager can add it."""

    def test_it_is_not_paid_unless_added(self, manager_api, ended, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        expire_stale_cover_requests()
        row = manager_api.get("/api/v1/timetable/events/uncovered/").data["results"][0]
        assert Decimal(row["cover_bonus_available"]) == 20
        assert Decimal(manager_api.get(f"/api/v1/timetable/events/{ended.pk}/cover-bonus/").data["amount"]) == 20
        _attendance(manager_api, ended)

        _assign(manager_api, ended, instructor_b)

        assert _invoice(instructor_b).total_amount == Decimal("50.00")
        # Still there to add, in case the manager only forgot.
        assert Decimal(manager_api.get(f"/api/v1/timetable/events/{ended.pk}/cover-bonus/").data["amount"]) == 20

    @pytest.mark.parametrize("added, total", [(False, "50.00"), (True, "70.00")])
    def test_the_same_goes_for_accepting_on_the_board(self, manager_api, ended, instructor_b, manager_user, rates, added, total):
        request, offer = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        _attendance(manager_api, ended)
        response = manager_api.post(
            f"/api/v1/cover/requests/{request.pk}/accept/",
            {"offer_id": offer.pk, "include_cover_bonus": added}, format="json",
        )
        assert response.status_code == 200
        assert _invoice(instructor_b).total_amount == Decimal(total)

    def test_a_bonus_accepted_in_time_is_still_automatic(self, upcoming, instructor_b, manager_user, rates):
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.accept_cover_offer(offer, accepted_by=instructor_b.user)
        TestBonusGoesToTheRightPerson()._taught(upcoming)
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_instructors_cannot_add_it(self, tenant, ended, instructor_b, manager_user):
        request, offer = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        api = _api(instructor_b.user, tenant)
        assert _assign(api, ended, instructor_b, include_cover_bonus=True).status_code == 403
        assert api.get(f"/api/v1/timetable/events/{ended.pk}/cover-bonus/").status_code == 403
        assert api.post(
            f"/api/v1/cover/requests/{request.pk}/accept/",
            {"offer_id": offer.pk, "include_cover_bonus": True}, format="json",
        ).status_code == 403


def test_every_old_class_can_be_listed(tenant, class_type, manager_api):
    for day in range(1, 53):
        _class(tenant, class_type, None, starts_in=timedelta(days=-day), status=E.UNFILLED)
    url = "/api/v1/timetable/events/uncovered/"
    assert manager_api.get(url).data["count"] == 52
    assert len(manager_api.get(url).data["results"]) == 50
    assert len(manager_api.get(url, {"limit": 100}).data["results"]) == 52
    assert len(manager_api.get(url, {"limit": "x"}).data["results"]) == 50


class TestTheBonusChoice:
    def test_someone_else_teaching_in_the_end_is_the_managers_choice(self, manager_api, upcoming, instructor_b, manager_user, rates):
        """B took it on beforehand, but C is who turned up."""
        c = StaffProfileFactory(tenant=upcoming.tenant, email="c@test.com")
        StaffPayRateFactory(tenant=upcoming.tenant, staff=c, effective_from=timezone.localdate() - timedelta(days=60))
        base = Decimal("50.00")
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        TestBonusGoesToTheRightPerson()._taught(upcoming)
        _attendance(manager_api, upcoming)
        url = f"/api/v1/timetable/events/{upcoming.pk}/cover-bonus/"
        assert Decimal(manager_api.get(url).data["amount"]) == 20

        _assign(manager_api, upcoming, c)
        assert _invoice(c).total_amount == base

        # Forgotten the first time, so taken off and put on again.
        _assign(manager_api, upcoming, None)
        assert Decimal(manager_api.get("/api/v1/timetable/events/uncovered/").data["results"][0]["cover_bonus_available"]) == 20
        _assign(manager_api, upcoming, c, include_cover_bonus=True)
        assert _invoice(c).total_amount == base + 20

    def test_a_forgotten_bonus_can_still_be_added(self, manager_api, ended, instructor_b, manager_user, rates):
        _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        _attendance(manager_api, ended)
        _assign(manager_api, ended, instructor_b)
        assert _invoice(instructor_b).total_amount == Decimal("50.00")
        _assign(manager_api, ended, None)
        _assign(manager_api, ended, instructor_b, include_cover_bonus=True)
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_accepting_on_the_board_pays_what_that_request_shows(self, manager_api, ended, instructor_b, manager_user, rates):
        request, offer = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        services.create_cover_request(ended, None, manager_user, bonus_amount=Decimal("30"))
        _attendance(manager_api, ended)
        manager_api.post(
            f"/api/v1/cover/requests/{request.pk}/accept/",
            {"offer_id": offer.pk, "include_cover_bonus": True}, format="json",
        )
        assert _invoice(instructor_b).total_amount == Decimal("70.00")

    def test_a_team_leader_cannot_add_it_to_their_own_class(self, tenant, ended, instructor_b, manager_user):
        request, offer = _offered(ended, instructor_b, manager_user, bonus=Decimal("20"))
        type(instructor_b.user).objects.filter(pk=instructor_b.user_id).update(role="team_leader")
        instructor_b.user.refresh_from_db()
        api = _api(instructor_b.user, tenant)
        assert _assign(api, ended, instructor_b, include_cover_bonus=True).status_code == 400
        assert api.post(
            f"/api/v1/cover/requests/{request.pk}/accept/",
            {"offer_id": offer.pk, "include_cover_bonus": True}, format="json",
        ).status_code == 409
        ended.refresh_from_db()
        assert ended.instructor_id != instructor_b.pk
        assert _assign(api, ended, instructor_b).status_code == 200

    @pytest.mark.parametrize("by_mistake", ["someone else", "nobody"])
    def test_correcting_a_mistake_keeps_a_bonus_earned_beforehand(self, manager_api, upcoming, instructor_b, manager_user, rates, by_mistake):
        c = StaffProfileFactory(tenant=upcoming.tenant, email="c@test.com")
        _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
        services.accept_cover_offer(offer, accepted_by=manager_user)
        TestBonusGoesToTheRightPerson()._taught(upcoming)
        CoverRequest.objects.update(accepted_at=timezone.now() - timedelta(days=3))
        _attendance(manager_api, upcoming)
        _assign(manager_api, upcoming, c if by_mistake == "someone else" else None)
        # The screens don't ask about a bonus that is paid either way.
        offered = manager_api.get(f"/api/v1/timetable/events/{upcoming.pk}/cover-bonus/").data
        assert offered["earned_by"] == instructor_b.pk

        _assign(manager_api, upcoming, instructor_b)

        assert _invoice(instructor_b).total_amount == Decimal("70.00")


def test_renaming_a_bonus_line_does_not_add_it_again(tenant, manager_api, upcoming, instructor_b, manager_user, rates):
    _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
    services.accept_cover_offer(offer, accepted_by=manager_user)
    TestBonusGoesToTheRightPerson()._taught(upcoming)
    draft = _invoice(instructor_b)
    line = draft.line_items.get(is_bonus=True)
    _api(instructor_b.user, tenant).patch(
        f"/api/v1/invoices/{draft.pk}/line-items/{line.pk}/", {"description": "Thanks"}, format="json"
    )
    assert _invoice(instructor_b).total_amount == Decimal("70.00")


@pytest.mark.parametrize("changed, total", [("amount", "75.00"), ("removed", "50.00")])
def test_renaming_the_class_type_does_not_bring_a_changed_bonus_back(manager_api, upcoming, instructor_b, manager_user, rates, changed, total):
    _, offer = _offered(upcoming, instructor_b, manager_user, bonus=Decimal("20"))
    services.accept_cover_offer(offer, accepted_by=manager_user)
    TestBonusGoesToTheRightPerson()._taught(upcoming)
    draft = _invoice(instructor_b)
    url = f"/api/v1/invoices/{draft.pk}/line-items/{draft.line_items.get(is_bonus=True).pk}/"
    if changed == "amount":
        manager_api.patch(url, {"rate": "25.00"}, format="json")
    else:
        manager_api.delete(url)
    class_type = upcoming.class_type
    class_type.name = "Renamed"
    class_type.save()
    assert _invoice(instructor_b).total_amount == Decimal(total)
