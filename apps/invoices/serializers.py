from rest_framework import serializers

from apps.core.serializers import SameTenantMixin
from apps.core.timezones import format_datetime, local_date

from .models import Invoice, InvoiceApproval, InvoiceLineItem, PayrollBatch, PayRun


class InvoiceLineItemSerializer(SameTenantMixin, serializers.ModelSerializer):
    class_name = serializers.SerializerMethodField()
    event_date = serializers.SerializerMethodField()
    duration_minutes = serializers.SerializerMethodField()
    rate_per_hour = serializers.DecimalField(source="rate", max_digits=10, decimal_places=2, read_only=True)
    has_bonus = serializers.BooleanField(source="is_bonus", read_only=True)
    has_adjustment = serializers.BooleanField(source="is_manual_adjustment", read_only=True)

    def get_class_name(self, obj):
        if obj.timetable_event and obj.timetable_event.class_type:
            return obj.timetable_event.class_type.name
        return obj.description

    def get_event_date(self, obj):
        if obj.timetable_event:
            # The gym's day, not UTC's — a 9am Auckland class is the evening
            # before in UTC and was invoiced under the wrong date.
            event = obj.timetable_event
            return local_date(event.start_datetime, event.tenant).isoformat()
        return None

    def get_duration_minutes(self, obj):
        if obj.timetable_event:
            delta = obj.timetable_event.end_datetime - obj.timetable_event.start_datetime
            return int(delta.total_seconds() / 60)
        return None

    class Meta:
        model = InvoiceLineItem
        fields = [
            "id", "timetable_event", "description", "quantity", "rate", "amount",
            "class_name", "event_date", "duration_minutes", "rate_per_hour",
            "is_bonus", "is_manual_adjustment", "is_flagged", "flag_reason",
            "has_bonus", "has_adjustment",
        ]
        read_only_fields = ["id", "amount", "class_name", "event_date", "duration_minutes",
                            "rate_per_hour", "has_bonus", "has_adjustment",
                            # Set by the system. They decide what a manager is
                            # warned about, so nobody edits them directly.
                            "is_bonus", "is_manual_adjustment", "is_flagged", "flag_reason"]

    def update(self, instance, validated_data):
        # Which class a line pays for is fixed once it is added.
        validated_data.pop("timetable_event", None)
        # So is what a line the system added is for: it tells a class's bonuses
        # apart by name, and would add one again if it were renamed.
        if not instance.is_manual_adjustment:
            validated_data.pop("description", None)
        return super().update(instance, validated_data)


class InvoiceApprovalSerializer(serializers.ModelSerializer):
    approved_by_email = serializers.CharField(source="approved_by.email", read_only=True)
    actor_name = serializers.SerializerMethodField()
    timestamp = serializers.DateTimeField(source="approved_at", read_only=True)
    # The same moment, written out in the gym's timezone. The page otherwise
    # formats `timestamp` in whatever timezone the viewer's browser is set to.
    timestamp_display = serializers.SerializerMethodField()

    def get_timestamp_display(self, obj):
        return format_datetime(obj.approved_at, obj.invoice.tenant) if obj.approved_at else ""

    def get_actor_name(self, obj):
        if obj.approved_by:
            name = f"{obj.approved_by.first_name} {obj.approved_by.last_name}".strip()
            return name or obj.approved_by.email
        return "Unknown"

    class Meta:
        model = InvoiceApproval
        fields = [
            "id", "approved_by", "approved_by_email", "actor_name",
            "role", "action", "notes", "approved_at", "timestamp", "timestamp_display",
        ]
        read_only_fields = fields


class DuplicateClassSerializer(serializers.ModelSerializer):
    """A line on another invoice that pays for the same class. For managers and
    payroll only: it names another instructor and their invoice."""

    class_name = serializers.CharField(source="timetable_event.class_type.name")
    class_time = serializers.SerializerMethodField()
    invoice_number = serializers.CharField(source="invoice.invoice_number")
    invoice_status = serializers.CharField(source="invoice.status")
    instructor_name = serializers.CharField(source="invoice.instructor.name")

    def get_class_time(self, obj):
        return format_datetime(obj.timetable_event.start_datetime, obj.timetable_event.tenant)

    class Meta:
        model = InvoiceLineItem
        fields = [
            "id", "timetable_event", "class_name", "class_time",
            "invoice", "invoice_number", "invoice_status", "instructor_name",
        ]
        read_only_fields = fields


class InvoiceSerializer(SameTenantMixin, serializers.ModelSerializer):
    line_items = InvoiceLineItemSerializer(many=True, read_only=True)
    approvals = InvoiceApprovalSerializer(many=True, read_only=True)
    approval_history = InvoiceApprovalSerializer(source="approvals", many=True, read_only=True)
    instructor_name = serializers.CharField(source="instructor.name", read_only=True)
    class_count = serializers.SerializerMethodField()
    has_flagged_items = serializers.SerializerMethodField()
    duplicate_classes = serializers.SerializerMethodField()

    def get_duplicate_classes(self, obj):
        # Off unless the view says the reader may see other people's invoices.
        if not self.context.get("show_other_invoices"):
            return []
        from .services import duplicate_class_lines

        return DuplicateClassSerializer(duplicate_class_lines(obj), many=True).data

    def get_class_count(self, obj):
        return obj.line_items.filter(is_deleted=False).count()

    def get_has_flagged_items(self, obj):
        return obj.line_items.filter(is_deleted=False, is_flagged=True).exists()

    class Meta:
        model = Invoice
        fields = [
            "id", "invoice_number", "instructor", "instructor_name",
            "period_start", "period_end", "status", "submitted_at",
            "total_amount", "notes", "pdf_file", "class_count", "has_flagged_items",
            "duplicate_classes",
            "manager_approved_at", "payroll_approved_at",
            "payment_date", "payment_reference", "rejection_reason",
            "line_items", "approvals", "approval_history",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "invoice_number", "status", "submitted_at",
            "total_amount", "pdf_file", "class_count", "has_flagged_items",
            "manager_approved_at", "payroll_approved_at",
            "payment_date", "payment_reference", "rejection_reason",
            "approvals", "approval_history", "created_at", "updated_at",
        ]

    def update(self, instance, validated_data):
        # Whose invoice it is and what it covers are fixed once it exists.
        for field in ("instructor", "period_start", "period_end"):
            validated_data.pop(field, None)
        return super().update(instance, validated_data)


class InvoiceListSerializer(serializers.ModelSerializer):
    instructor_name = serializers.CharField(source="instructor.name", read_only=True)
    has_flagged_items = serializers.SerializerMethodField()

    def get_has_flagged_items(self, obj):
        return obj.line_items.filter(is_deleted=False, is_flagged=True).exists()

    class Meta:
        model = Invoice
        fields = [
            "id", "invoice_number", "instructor", "instructor_name",
            "period_start", "period_end", "status", "total_amount", "submitted_at",
            "has_flagged_items",
        ]
        read_only_fields = fields


class ManagerInvoiceListSerializer(InvoiceListSerializer):
    """Needs the queryset annotated with services.has_duplicate_classes()."""

    has_duplicate_classes = serializers.BooleanField(read_only=True)

    class Meta(InvoiceListSerializer.Meta):
        fields = [*InvoiceListSerializer.Meta.fields, "has_duplicate_classes"]
        read_only_fields = fields


class InvoiceActionSerializer(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    # Approving: ids of the duplicate_classes rows the manager confirmed.
    confirmed_duplicates = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )


class PayrollBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayrollBatch
        fields = [
            "id", "period_start", "period_end", "status", "completed_at", "created_at",
        ]
        read_only_fields = fields


class PayRunSerializer(serializers.ModelSerializer):
    invoice_number = serializers.CharField(source="invoice.invoice_number", read_only=True)

    class Meta:
        model = PayRun
        fields = [
            "id", "payroll_batch", "invoice", "invoice_number",
            "amount_paid", "payment_date", "payment_reference",
        ]
        read_only_fields = fields
