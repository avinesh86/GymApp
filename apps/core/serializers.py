from django.contrib.auth import get_user_model
from rest_framework.relations import ManyRelatedField, RelatedField


# Refuses links to another gym's records. Goes before the serializer class:
# ``class ThingSerializer(SameTenantMixin, serializers.ModelSerializer)``.
#
# DRF looks a submitted id up across every tenant, so without this a class,
# invoice or absence could be pointed at another gym's staff. The lookup
# itself is narrowed to this gym, so another gym's id gets the same answer
# as one that doesn't exist, and "already taken" checks can't give it away.
#
# Without a request in the context no id is accepted: pass
# ``context={"request": request}`` when building one of these by hand.
#
# A person can belong to several gyms, so users are matched on membership.
# Models with no gym of their own (e.g. ChecklistItem) aren't covered.
#
# Comments, not a docstring: the public API docs show a serializer's docstring,
# inherited ones too.
class SameTenantMixin:
    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            relation = field.child_relation if isinstance(field, ManyRelatedField) else field
            if not isinstance(relation, RelatedField) or relation.queryset is None:
                continue
            if relation.queryset.model is get_user_model():
                relation.queryset = relation.queryset.filter(
                    memberships__tenant=tenant, memberships__is_active=True
                )
            elif any(f.name == "tenant" for f in relation.queryset.model._meta.get_fields()):
                # tenant is None matches nothing, as the column is required.
                relation.queryset = relation.queryset.filter(tenant=tenant)
        return fields
