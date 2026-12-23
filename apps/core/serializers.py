from rest_framework.relations import ManyRelatedField, RelatedField


class SameTenantMixin:
    """
    For ModelSerializers: refuses links to another gym's records.

    DRF looks a submitted id up across every tenant, so without this a class,
    invoice or absence could be pointed at another gym's staff. The lookup
    itself is narrowed to this gym, so another gym's id gets the same answer
    as one that doesn't exist, and "already taken" checks can't give it away.

    Without a request in the context no id is accepted: pass
    ``context={"request": request}`` when building one of these by hand.

    Links to a User are matched on their home gym, which is wrong for someone
    who belongs to several: check their membership instead.
    """

    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            relation = field.child_relation if isinstance(field, ManyRelatedField) else field
            if not isinstance(relation, RelatedField) or relation.queryset is None:
                continue
            if any(f.name == "tenant" for f in relation.queryset.model._meta.get_fields()):
                # tenant is None matches nothing, as the column is required.
                relation.queryset = relation.queryset.filter(tenant=tenant)
        return fields
