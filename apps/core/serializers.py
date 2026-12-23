from rest_framework import serializers


class SameTenantMixin:
    """
    For ModelSerializers: refuses links to another gym's records.

    DRF looks a submitted id up across every tenant, so without this a class,
    invoice or absence could be pointed at another gym's staff.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get("request")
        if request is None:
            return attrs
        errors = {}
        for field, value in attrs.items():
            for linked in value if isinstance(value, (list, tuple)) else (value,):
                if getattr(linked, "tenant_id", request.tenant.pk) != request.tenant.pk:
                    errors[field] = "Not found."
        if errors:
            raise serializers.ValidationError(errors)
        return attrs
