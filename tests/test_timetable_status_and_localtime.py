"""
Tests for the timetable "past class still Scheduled" bug fix:

  1. mark_past_events_completed task transitions finished, still-open events
     to COMPLETED (and leaves cancelled / completed / future events alone).
  2. Completed-but-unrecorded events still surface in awaiting-attendance,
     so the attendance prompt is not lost.
  3. TimetableEventSerializer renders date / start_time / end_time in the
     tenant's local timezone, not UTC (the "9:00pm – 10:00am" bug).
"""

from datetime import datetime, timedelta, timezone as dt_timezone

import pytest
from django.utils import timezone

from apps.attendance.views import AttendanceRecordViewSet
from apps.timetable.models import TimetableEvent
from apps.timetable.serializers import TimetableEventSerializer
from apps.timetable.tasks import mark_past_events_completed
from rest_framework.test import APIRequestFactory, force_authenticate
from tests.factories import (
    AttendanceRecordFactory,
    TenantSettingsFactory,
    TimetableEventFactory,
)


def _event(tenant, class_type, *, start, hours=1, status="scheduled"):
    return TimetableEventFactory(
        tenant=tenant,
        class_type=class_type,
        start_datetime=start,
        end_datetime=start + timedelta(hours=hours),
        status=status,
    )


@pytest.mark.django_db
class TestMarkPastEventsCompleted:
    def test_completes_past_scheduled_and_unfilled(self, tenant, class_type):
        past = timezone.now() - timedelta(hours=3)
        scheduled = _event(tenant, class_type, start=past, status="scheduled")
        unfilled = _event(tenant, class_type, start=past, status="unfilled")

        completed_count = mark_past_events_completed()

        assert completed_count == 2
        for event in (scheduled, unfilled):
            event.refresh_from_db()
            assert event.status == TimetableEvent.Status.COMPLETED

    def test_leaves_a_class_nobody_covered_for_a_manager(self, tenant, class_type):
        """Completing it would pay the instructor who was away."""
        past = timezone.now() - timedelta(hours=3)
        needs_cover = _event(tenant, class_type, start=past, status="needs_cover")

        assert mark_past_events_completed() == 0

        needs_cover.refresh_from_db()
        assert needs_cover.status == TimetableEvent.Status.NEEDS_COVER

    def test_leaves_cancelled_and_completed_untouched(self, tenant, class_type):
        past = timezone.now() - timedelta(hours=3)
        cancelled = _event(tenant, class_type, start=past, status="cancelled")
        completed = _event(tenant, class_type, start=past, status="completed")

        mark_past_events_completed()

        cancelled.refresh_from_db()
        completed.refresh_from_db()
        assert cancelled.status == TimetableEvent.Status.CANCELLED
        assert completed.status == TimetableEvent.Status.COMPLETED

    def test_leaves_future_events_scheduled(self, tenant, class_type):
        future = timezone.now() + timedelta(hours=3)
        upcoming = _event(tenant, class_type, start=future, status="scheduled")

        mark_past_events_completed()

        upcoming.refresh_from_db()
        assert upcoming.status == TimetableEvent.Status.SCHEDULED

    def test_completed_event_still_awaits_attendance(self, tenant, class_count_admin_user, class_type):
        """Regression: auto-completing must not drop the attendance prompt."""
        past = timezone.now() - timedelta(hours=3)
        event = _event(tenant, class_type, start=past, status="scheduled")
        mark_past_events_completed()
        event.refresh_from_db()
        assert event.status == TimetableEvent.Status.COMPLETED

        request = APIRequestFactory().get("/api/v1/attendance/records/?awaiting=true")
        force_authenticate(request, user=class_count_admin_user)
        request.tenant = tenant
        response = AttendanceRecordViewSet.as_view({"get": "list"})(request)

        event_ids = [item["event"] for item in response.data]
        assert event.pk in event_ids


@pytest.mark.django_db
class TestSerializerLocalTime:
    def test_renders_times_in_tenant_timezone(self, tenant, class_type):
        TenantSettingsFactory(tenant=tenant, timezone="Pacific/Auckland")
        # 2026-06-08 21:00 UTC == 2026-06-09 09:00 NZST (UTC+12, winter).
        start_utc = datetime(2026, 6, 8, 21, 0, tzinfo=dt_timezone.utc)
        event = _event(tenant, class_type, start=start_utc, hours=1)

        data = TimetableEventSerializer(event).data

        assert data["start_time"] == "09:00"
        assert data["end_time"] == "10:00"
        assert data["date"] == "2026-06-09"

    def test_no_overnight_inversion(self, tenant, class_type):
        """The reported bug: a 9am class showing as "9:00pm – 10:00am"."""
        TenantSettingsFactory(tenant=tenant, timezone="Pacific/Auckland")
        start_utc = datetime(2026, 6, 8, 21, 0, tzinfo=dt_timezone.utc)
        event = _event(tenant, class_type, start=start_utc, hours=1)

        data = TimetableEventSerializer(event).data

        assert data["start_time"] < data["end_time"]

    def test_falls_back_when_no_settings(self, tenant, class_type):
        """No TenantSettings row → uses project default tz, never crashes."""
        start_utc = datetime(2026, 6, 8, 21, 0, tzinfo=dt_timezone.utc)
        event = _event(tenant, class_type, start=start_utc, hours=1)

        data = TimetableEventSerializer(event).data

        # UTC project default → unchanged wall-clock time.
        assert data["start_time"] == "21:00"
        assert data["end_time"] == "22:00"


@pytest.mark.django_db
class TestSerializerDisplayStatus:
    """The serialized `status` is derived from ground truth (time + attendance),
    not the stored field, so the timetable shows the right label regardless of
    whether the hourly sweep tasks have run. Guards the reported bugs:
    future classes shown 'Awaiting Attendance', past classes still 'Scheduled',
    and recorded classes still 'Awaiting Attendance'."""

    def _status(self, event):
        return TimetableEventSerializer(event).data["status"]

    def test_future_without_instructor_is_unfilled(self, tenant, class_type):
        future = timezone.now() + timedelta(hours=3)
        event = TimetableEventFactory(
            tenant=tenant, class_type=class_type, instructor=None,
            start_datetime=future, end_datetime=future + timedelta(hours=1),
            status="scheduled",
        )
        assert self._status(event) == "unfilled"

    def test_future_with_instructor_is_scheduled(self, tenant, class_type, instructor):
        future = timezone.now() + timedelta(hours=3)
        event = TimetableEventFactory(
            tenant=tenant, class_type=class_type, instructor=instructor,
            start_datetime=future, end_datetime=future + timedelta(hours=1),
            status="scheduled",
        )
        assert self._status(event) == "scheduled"

    def test_past_without_attendance_is_awaiting(self, tenant, class_type, instructor):
        past = timezone.now() - timedelta(hours=3)
        # Stored status is stale ('scheduled'); derived must be awaiting.
        event = TimetableEventFactory(
            tenant=tenant, class_type=class_type, instructor=instructor,
            start_datetime=past, end_datetime=past + timedelta(hours=1),
            status="scheduled",
        )
        assert self._status(event) == "awaiting_attendance"

    def test_with_attendance_is_completed(self, tenant, class_type, instructor):
        past = timezone.now() - timedelta(hours=3)
        # Stored status left at the no-instructor flag; a recorded count wins.
        event = TimetableEventFactory(
            tenant=tenant, class_type=class_type, instructor=instructor,
            start_datetime=past, end_datetime=past + timedelta(hours=1),
            status="unfilled",
        )
        AttendanceRecordFactory(tenant=tenant, timetable_event=event, count=12)
        assert self._status(event) == "completed"

    def test_cancelled_stays_cancelled(self, tenant, class_type):
        past = timezone.now() - timedelta(hours=3)
        event = TimetableEventFactory(
            tenant=tenant, class_type=class_type,
            start_datetime=past, end_datetime=past + timedelta(hours=1),
            status="cancelled",
        )
        assert self._status(event) == "cancelled"
