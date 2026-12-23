from decimal import Decimal

from rest_framework import serializers

from apps.core.serializers import SameTenantMixin
from apps.timetable.serializers import TimetableEventSerializer
from apps.users.constants import UserRole

from .models import Absence, CoverOffer, CoverRequest, CoverResponse


MANAGER_ROLES = (UserRole.OWNER, UserRole.ADMIN, UserRole.GYM_MANAGER, UserRole.TEAM_LEADER)


class AbsenceSerializer(SameTenantMixin, serializers.ModelSerializer):
    staff_name = serializers.CharField(source="staff.name", read_only=True)

    class Meta:
        model = Absence
        fields = ["id", "staff", "staff_name", "reported_at", "reason", "notes", "created_at"]
        read_only_fields = ["id", "reported_at", "created_at"]


class CoverOfferSerializer(serializers.ModelSerializer):
    staff_name = serializers.CharField(source="staff.name", read_only=True)
    instructor = serializers.IntegerField(source="staff_id", read_only=True)
    instructor_name = serializers.CharField(source="staff.name", read_only=True)

    class Meta:
        model = CoverOffer
        fields = [
            "id", "staff", "staff_name", "instructor", "instructor_name",
            "status", "offered_at", "responded_at",
        ]
        # Not accept_code: whoever holds it can accept as that instructor.
        read_only_fields = ["id", "offered_at"]


class CoverRequestSerializer(SameTenantMixin, serializers.ModelSerializer):
    offers = CoverOfferSerializer(many=True, read_only=True)
    event = serializers.IntegerField(source="timetable_event_id", read_only=True)
    event_detail = TimetableEventSerializer(source="timetable_event", read_only=True)
    original_instructor_name = serializers.SerializerMethodField()
    notes = serializers.SerializerMethodField()

    def get_original_instructor_name(self, obj):
        # Once someone else covers, or the class is left empty, the original is
        # kept separately.
        event = obj.timetable_event
        instructor = (event.original_instructor or event.instructor) if event else None
        return instructor.name if instructor else None

    def get_notes(self, obj):
        # Why someone is away can be private: only managers and whoever raised
        # the request see it.
        request = self.context.get("request")
        if request is None or not (
            request.user.role in MANAGER_ROLES or obj.requested_by_id == request.user.pk
        ):
            return ""
        # The reason typed when the request was raised, else the absence's.
        if obj.notes:
            return obj.notes
        if obj.absence:
            return obj.absence.notes or obj.absence.reason
        return ""

    # Only asked about before denying, so only looked up for those.
    already_covered = serializers.SerializerMethodField()

    def get_already_covered(self, obj) -> bool:
        from .services import is_already_covered

        return obj.status == CoverRequest.Status.PENDING_APPROVAL and is_already_covered(obj)

    cancelled_by_name = serializers.SerializerMethodField()
    accepted_by_name = serializers.CharField(source="accepted_by.name", read_only=True)

    def get_cancelled_by_name(self, obj):
        # users.User has a full_name property; it has neither Django's
        # get_full_name() nor a username field, since email is USERNAME_FIELD.
        if obj.cancelled_by:
            return obj.cancelled_by.full_name or obj.cancelled_by.email
        return None

    class Meta:
        model = CoverRequest
        fields = [
            "id", "timetable_event", "event", "event_detail",
            "absence", "status", "urgency", "bonus_amount", "bonus_approved", "already_covered",
            "original_instructor_name", "notes",
            "requested_by", "approved_by", "approved_at",
            "accepted_by", "accepted_by_name", "accepted_at",
            "cancellation_reason", "cancelled_at", "cancelled_by_name",
            "offers", "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "event", "event_detail", "original_instructor_name",
            "notes", "status", "bonus_approved",
            "requested_by", "approved_by", "approved_at",
            "accepted_by", "accepted_by_name", "accepted_at",
            "cancellation_reason", "cancelled_at", "cancelled_by_name",
            "created_at", "updated_at",
        ]
        extra_kwargs = {"bonus_amount": {"min_value": Decimal("0")}}


class CoverResponseSerializer(serializers.ModelSerializer):
    class Meta:
        model = CoverResponse
        fields = ["id", "cover_offer", "action", "responded_at", "ip_address"]
        read_only_fields = fields


class SendCoverOffersSerializer(serializers.Serializer):
    pass


class AcceptCodeSerializer(serializers.Serializer):
    accept_code = serializers.CharField()
