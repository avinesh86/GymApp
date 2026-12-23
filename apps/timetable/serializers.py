from django.utils import timezone as djtz
from rest_framework import serializers

from apps.core.serializers import SameTenantMixin
from apps.core.timezones import tenant_timezone

from .models import ClassBonus, ClassType, RecurringTimetableRule, TimetableEvent
from .viability import event_viability_colour


def _tenant_timezone(event):
    """The tenant's timezone for an event. Times are stored as UTC; the
    timetable must show the gym's local time, or a 9am NZ class renders as
    9pm the day before."""
    return tenant_timezone(event.tenant)


class ClassBonusSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClassBonus
        fields = ["id", "name", "bonus_type", "threshold", "bonus_amount", "description"]
        read_only_fields = ["id"]


class ClassTypeSerializer(SameTenantMixin, serializers.ModelSerializer):
    bonuses = ClassBonusSerializer(many=True, read_only=True)

    class Meta:
        model = ClassType
        fields = [
            "id", "name", "color", "description", "duration_minutes", "default_location",
            "required_qualifications", "amber_threshold",
            "green_threshold", "purple_threshold", "is_active",
            "bonuses", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # Each threshold is where a colour starts, so they must climb. Amber
        # starts at 1 or more so that nobody turning up is always red.
        def current(field):
            if field in attrs:
                return attrs[field]
            if self.instance is not None:
                return getattr(self.instance, field)
            return ClassType._meta.get_field(field).default

        amber, green, purple = (current(f) for f in ("amber_threshold", "green_threshold", "purple_threshold"))
        if amber < 1:
            raise serializers.ValidationError({"amber_threshold": "Amber must start at 1 or more."})
        if green < amber:
            raise serializers.ValidationError({"green_threshold": "Green must start at or above where amber starts."})
        if purple < green:
            raise serializers.ValidationError({"purple_threshold": "Purple must start at or above where green starts."})
        return attrs


class RecurringTimetableRuleSerializer(SameTenantMixin, serializers.ModelSerializer):
    class Meta:
        model = RecurringTimetableRule
        fields = [
            "id", "class_type", "site", "day_of_week", "start_time", "end_time",
            "instructor", "capacity", "valid_from", "valid_to", "is_active", "series_id",
        ]
        read_only_fields = ["id"]
        extra_kwargs = {"series_id": {"required": False}}


class TimetableEventSerializer(SameTenantMixin, serializers.ModelSerializer):
    class_type_name = serializers.CharField(source="class_type.name", read_only=True)
    class_type_color = serializers.CharField(source="class_type.color", read_only=True)
    instructor_name = serializers.CharField(source="instructor.name", read_only=True)
    site_name = serializers.CharField(source="site.name", read_only=True)
    date = serializers.SerializerMethodField()
    start_time = serializers.SerializerMethodField()
    end_time = serializers.SerializerMethodField()

    def get_date(self, obj):
        tz = _tenant_timezone(obj)
        return djtz.localtime(obj.start_datetime, tz).date().isoformat()

    def get_start_time(self, obj):
        tz = _tenant_timezone(obj)
        return djtz.localtime(obj.start_datetime, tz).strftime("%H:%M")

    def get_end_time(self, obj):
        tz = _tenant_timezone(obj)
        return djtz.localtime(obj.end_datetime, tz).strftime("%H:%M")

    def _input_tenant(self):
        if self.instance is not None and not isinstance(self.instance, (list, tuple)):
            return self.instance.tenant
        request = self.context.get("request")
        return getattr(request, "tenant", None)

    def to_internal_value(self, data):
        # The Add Class form sends wall-clock times with no offset
        # ("2026-10-06T05:15:00"). DRF makes naive datetimes aware in the
        # *current* timezone — UTC — so a 5:15am Auckland class was stored as
        # 05:15 UTC and shown as 6:15pm. Read them as the gym's local time.
        # Values with an explicit offset are unaffected.
        tenant = self._input_tenant()
        if tenant is None:
            return super().to_internal_value(data)
        with djtz.override(tenant_timezone(tenant)):
            return super().to_internal_value(data)

    attendance_count = serializers.SerializerMethodField()
    viability_color = serializers.SerializerMethodField()
    original_instructor_name = serializers.CharField(source="original_instructor.name", read_only=True)

    def get_attendance_count(self, obj):
        try:
            return obj.attendance_record.count
        except Exception:
            return None

    def get_viability_color(self, obj):
        # Viability is known the moment a count is recorded — don't gate on the
        # stored `status` field, which can lag behind reality (e.g. a count
        # recorded against a still-'unfilled' class).
        return event_viability_colour(obj, self.get_attendance_count(obj))

    def _display_status(self, obj):
        """Lifecycle status derived from ground truth (time + attendance), not
        the stored ``status`` field alone.

        The stored field drifts: it depends on hourly sweep tasks running and on
        every write path remembering to transition it. That produced the
        reported bugs — future classes shown as 'Awaiting Attendance', finished
        classes still 'Scheduled', and recorded classes still 'Awaiting'.

        We trust the stored field only for the explicit operational states
        (cancelled, needs_cover) and derive the rest:
          - counted, but still needs cover     -> needs_cover (nobody is
                                                  confirmed as having taught it)
          - has an attendance count            -> completed
          - in the past, no count yet          -> awaiting_attendance
          - in the future, no instructor       -> unfilled
          - otherwise                          -> scheduled
        """
        s = TimetableEvent.Status
        if obj.status == s.CANCELLED:
            return s.CANCELLED.value
        if self.get_attendance_count(obj) is not None:
            return (s.NEEDS_COVER if obj.status == s.NEEDS_COVER else s.COMPLETED).value
        if obj.end_datetime and obj.end_datetime < djtz.now():
            # Display-only status — past class still owed an attendance count.
            return "awaiting_attendance"
        if obj.status == s.NEEDS_COVER:
            return s.NEEDS_COVER.value
        if obj.instructor_id is None:
            return s.UNFILLED.value
        return s.SCHEDULED.value

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # Override the stored field with the derived lifecycle status for display.
        # Writes still go through the real `status` model field.
        data["status"] = self._display_status(obj)
        return data

    class Meta:
        model = TimetableEvent
        fields = [
            "id", "class_type", "class_type_name", "class_type_color", "site", "site_name",
            "instructor", "instructor_name", "original_instructor", "original_instructor_name",
            "start_datetime", "end_datetime",
            "date", "start_time", "end_time",
            "capacity", "status", "archive_status", "notes", "internal_notes", "cancellation_reason",
            "recurring_rule", "recurring_pattern_id",
            "amber_threshold_override", "green_threshold_override", "purple_threshold_override",
            "attendance_count", "viability_color",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "date", "start_time", "end_time",
            "attendance_count", "viability_color",
            "original_instructor_name", "class_type_name", "class_type_color", "site_name", "instructor_name",
            "created_at", "updated_at",
        ]


class AssignInstructorSerializer(serializers.Serializer):
    # Null / omitted unassigns the instructor.
    instructor_id = serializers.IntegerField(required=False, allow_null=True)
    # Pay the cover bonus for a class that has already finished.
    include_cover_bonus = serializers.BooleanField(required=False, default=False)


class UncoveredClassSerializer(TimetableEventSerializer):
    """Needs the queryset from cover.services.uncovered_classes()."""

    cover_bonus_available = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    cover_bonus_earned_by = serializers.IntegerField(read_only=True)

    class Meta(TimetableEventSerializer.Meta):
        fields = [*TimetableEventSerializer.Meta.fields, "cover_bonus_available", "cover_bonus_earned_by"]


class SeriesScopeSerializer(serializers.Serializer):
    scope = serializers.ChoiceField(choices=["following", "all"])


class UpdateSeriesSerializer(SeriesScopeSerializer):
    """Fields an edit can apply across a series. Only the fields sent are
    changed, so editing the notes doesn't reset a class that was moved on its
    own. Times are the gym's wall-clock times."""

    start_time = serializers.TimeField(required=False)
    end_time = serializers.TimeField(required=False)
    site = serializers.IntegerField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    internal_notes = serializers.CharField(required=False, allow_blank=True)


class CancelEventSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, default="", allow_blank=True)
