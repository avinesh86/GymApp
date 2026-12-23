import uuid
from datetime import date

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from apps.core.mixins import TenantScopedMixin
from apps.core.timezones import local_day_bounds, local_today
from apps.core.permissions import IsGymManager, IsInstructorOrAbove, IsTeamLeader
from apps.staff.models import StaffProfile
from apps.users.constants import UserRole

from .models import ClassBonus, ClassType, RecurringTimetableRule, TimetableEvent
from .serializers import (
    AssignInstructorSerializer,
    CancelEventSerializer,
    ClassBonusSerializer,
    ClassTypeSerializer,
    RecurringTimetableRuleSerializer,
    SeriesScopeSerializer,
    TimetableEventSerializer,
    UncoveredClassSerializer,
    UpdateSeriesSerializer,
)
from .services import (
    assign_instructor,
    cancel_event,
    delete_series,
    get_week_events,
    is_in_series,
    lock_event,
    update_series,
)


class ClassTypeViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = ClassTypeSerializer
    permission_classes = [IsGymManager]

    def get_queryset(self):
        return (
            ClassType.objects.filter(tenant=self.request.tenant, is_deleted=False)
            .prefetch_related("bonuses")
            .order_by("name")
        )


class ClassBonusViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = ClassBonusSerializer
    permission_classes = [IsGymManager]

    def get_queryset(self):
        return ClassBonus.objects.filter(
            tenant=self.request.tenant,
            is_deleted=False,
            class_type_id=self.kwargs.get("class_type_pk"),
        )

    def perform_create(self, serializer):
        class_type = ClassType.objects.get(
            pk=self.kwargs["class_type_pk"], tenant=self.request.tenant
        )
        serializer.save(
            tenant=self.request.tenant,
            class_type=class_type,
            created_by=self.request.user,
            updated_by=self.request.user,
        )


class RecurringTimetableRuleViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = RecurringTimetableRuleSerializer
    permission_classes = [IsGymManager]

    def get_queryset(self):
        return RecurringTimetableRule.objects.filter(
            tenant=self.request.tenant, is_deleted=False
        ).select_related("class_type", "site", "instructor").order_by("day_of_week", "start_time")

    def perform_create(self, serializer):
        # Rules for the other days of the same class pass the first rule's
        # series_id back, so the whole set edits and deletes as one series.
        serializer.save(
            tenant=self.request.tenant,
            created_by=self.request.user,
            updated_by=self.request.user,
            series_id=serializer.validated_data.get("series_id") or uuid.uuid4(),
        )

    @action(detail=True, methods=["post"], url_path="generate")
    def generate(self, request, pk=None):
        """Immediately generate TimetableEvent rows for this rule.

        Generates from the rule's valid_from up to valid_to (or 12 weeks out if
        no end date was set). A valid_from in the past backfills classes that
        already happened, so they show on the timetable and in reports.
        """
        from datetime import timedelta

        from .services import generate_recurring_events

        rule = self.get_object()
        today = local_today(request.tenant)
        to_date = rule.valid_to or (today + timedelta(weeks=12))

        created = generate_recurring_events(rule, rule.valid_from, to_date)
        return Response({"created": len(created)}, status=status.HTTP_200_OK)


# The newest finished classes shown at once; the rest follow as these are settled.
UNCOVERED_LIMIT = 50


class TimetableEventViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = TimetableEventSerializer
    permission_classes = [IsTeamLeader]
    filterset_fields = ["status", "class_type", "site", "instructor"]

    # Read-only actions instructors may use (their own classes + cover
    # opportunities power My Calendar). Writes stay team-leader+.
    READ_ACTIONS = {"list", "retrieve", "week"}

    def get_permissions(self):
        if getattr(self, "action", None) in self.READ_ACTIONS:
            return [IsInstructorOrAbove()]
        return [IsTeamLeader()]

    def _is_manager(self) -> bool:
        return self.request.user.role in (
            UserRole.OWNER, UserRole.ADMIN, UserRole.GYM_MANAGER, UserRole.TEAM_LEADER,
        )

    def _scope_for_instructor(self, qs):
        """Instructors see only their own classes plus open cover opportunities."""
        if self._is_manager():
            return qs
        own_staff_ids = list(
            StaffProfile.objects.filter(
                user=self.request.user, tenant=self.request.tenant, is_deleted=False
            ).values_list("pk", flat=True)
        )
        from django.db.models import Q

        return qs.filter(
            Q(instructor_id__in=own_staff_ids) | Q(status=TimetableEvent.Status.NEEDS_COVER)
        )

    @staticmethod
    def _filter_awaiting_attendance(qs):
        """Past, non-cancelled events with no attendance record yet — i.e. the
        classes still awaiting an attendance count. Mirrors the definition used
        by the attendance awaiting-list endpoint."""
        return qs.filter(
            end_datetime__lt=timezone.now(),
            attendance_record__isnull=True,
        ).exclude(status=TimetableEvent.Status.CANCELLED)

    def get_queryset(self):
        qs = (
            TimetableEvent.objects.filter(tenant=self.request.tenant, is_deleted=False)
            .select_related("class_type", "site", "instructor", "attendance_record")
            .order_by("start_datetime")
        )
        params = self.request.query_params
        from_str = params.get("from")
        to_str = params.get("to")
        # from/to are calendar days in the gym's local time, not UTC.
        try:
            if from_str:
                day = date.fromisoformat(from_str)
                qs = qs.filter(start_datetime__gte=local_day_bounds(self.request.tenant, day, day)[0])
            if to_str:
                day = date.fromisoformat(to_str)
                qs = qs.filter(start_datetime__lt=local_day_bounds(self.request.tenant, day, day)[1])
        except ValueError:
            pass
        if params.get("awaiting") == "true":
            qs = self._filter_awaiting_attendance(qs)
        return self._scope_for_instructor(qs)

    @transaction.atomic
    def perform_update(self, serializer):
        event = serializer.instance
        # Someone may have accepted cover since this was loaded; saving the old
        # copy over that would put the absent instructor back on the class.
        lock_event(event)
        changes = serializer.validated_data
        # Status follows from assigning, cancelling and attendance. Setting it
        # here could mark an uncovered class completed, and so pay for it.
        changes.pop("status", None)
        if event.status != TimetableEvent.Status.CANCELLED and "instructor" in changes:
            # Assigned the same way as the Assign button, so the class's cover
            # request is settled too.
            instructor = changes.pop("instructor")
            if instructor != event.instructor:
                assign_instructor(event, instructor, self.request.user)
        super().perform_update(serializer)

    @action(detail=False, methods=["get"], url_path="week")
    def week(self, request):
        from_date_str = request.query_params.get("from")
        try:
            from_date = date.fromisoformat(from_date_str) if from_date_str else local_today(request.tenant)
        except ValueError:
            return Response({"detail": "Invalid date format. Use YYYY-MM-DD."}, status=400)
        events = get_week_events(request.tenant, from_date)

        # Mirror the list view's filters so the calendar can filter too.
        params = request.query_params
        if params.get("status"):
            events = events.filter(status=params["status"])
        if params.get("site"):
            events = events.filter(site_id=params["site"])
        if params.get("instructor"):
            events = events.filter(instructor_id=params["instructor"])
        if params.get("class_type"):
            events = events.filter(class_type_id=params["class_type"])
        if params.get("search"):
            events = events.filter(class_type__name__icontains=params["search"])
        if params.get("awaiting") == "true":
            events = self._filter_awaiting_attendance(events)

        events = self._scope_for_instructor(events)
        serializer = self.get_serializer(events, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=["get"], url_path="uncovered")
    def uncovered(self, request):
        """Finished classes nobody is confirmed as having taught. Managers name
        who taught, or cancel the class; until then it is on nobody's invoice."""
        from apps.cover.services import uncovered_classes, who_could_have_taught

        # The first page, unless the manager asked to see further back.
        try:
            limit = max(int(request.query_params.get("limit", 0)), UNCOVERED_LIMIT)
        except ValueError:
            limit = UNCOVERED_LIMIT
        classes = uncovered_classes(request.tenant)
        return Response({
            "count": classes.count(),
            "results": UncoveredClassSerializer(
                classes[:limit], many=True, context=self.get_serializer_context()
            ).data,
            # Who could have taught them. Sent here because team leaders settle
            # these too, and they can't open the staff list.
            "teachers": [
                {"id": s.pk, "name": s.name, "active": s.status == StaffProfile.Status.ACTIVE}
                for s in who_could_have_taught(request.tenant)
            ],
        })

    @action(detail=True, methods=["get"], url_path="cover-bonus")
    def cover_bonus(self, request, pk=None):
        """The bonus a manager can add when recording who covered this class."""
        from apps.cover.services import cover_bonus_available

        return Response({"amount": cover_bonus_available(self.get_object())})

    @action(detail=True, methods=["post"], url_path="assign-instructor")
    def assign_instructor_action(self, request, pk=None):
        event = self.get_object()
        serializer = AssignInstructorSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instructor_id = serializer.validated_data.get("instructor_id")

        instructor = None
        if instructor_id is not None:
            try:
                instructor = StaffProfile.objects.get(
                    pk=instructor_id,
                    tenant=request.tenant,
                )
            except StaffProfile.DoesNotExist:
                return Response({"detail": "Instructor not found."}, status=404)

        try:
            updated = assign_instructor(
                event, instructor, request.user,
                include_cover_bonus=serializer.validated_data["include_cover_bonus"],
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(TimetableEventSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel_action(self, request, pk=None):
        event = self.get_object()
        serializer = CancelEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = cancel_event(event, request.user, serializer.validated_data.get("reason", ""))
        return Response(TimetableEventSerializer(updated).data)

    @action(detail=True, methods=["post"], url_path="update-series")
    def update_series_action(self, request, pk=None):
        """Edit this class and the rest of its recurring series.

        scope "following" = this class and later ones; "all" = the whole
        series. Editing just this class is a normal PATCH.
        """
        event = self.get_object()
        if not is_in_series(event):
            return Response({"detail": "This class is not part of a recurring series."}, status=400)
        serializer = UpdateSeriesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        scope = changes.pop("scope")
        if "site" in changes and changes["site"] is not None:
            from apps.tenants.models import Site

            site = Site.objects.filter(pk=changes["site"], tenant=request.tenant).first()
            if site is None:
                return Response({"detail": "Location not found."}, status=404)
            changes["site"] = site
        updated = update_series(event, scope, changes, request.user)
        return Response({"updated": updated})

    @action(detail=True, methods=["post"], url_path="delete-series")
    def delete_series_action(self, request, pk=None):
        """Delete this class and the rest of its recurring series, and stop
        the series generating more. Deleting just this class is a DELETE."""
        event = self.get_object()
        if not is_in_series(event):
            return Response({"detail": "This class is not part of a recurring series."}, status=400)
        serializer = SeriesScopeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        deleted = delete_series(event, serializer.validated_data["scope"], request.user)
        return Response({"deleted": deleted})
