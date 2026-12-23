"""One gym's records can't be linked to another gym's.

DRF looks a submitted id up across every tenant, so each serializer that takes
an id has to refuse the ones from other gyms.
"""

import importlib
import pkgutil

import pytest
from rest_framework import serializers
from rest_framework.relations import ManyRelatedField, RelatedField
from rest_framework.test import APIClient

import apps
from apps.attendance.models import AttendanceRecord
from apps.core.serializers import SameTenantMixin
from apps.facilities.models import ChecklistTemplate, Equipment, FaultReport
from apps.notifications.models import NotificationPreference
from apps.staff.models import StaffAvailability, StaffClassTypeCapability, StaffPayRateOverride
from apps.whatsapp.models import StaffWhatsAppConsent
from tests.factories import (
    AttendanceRecordFactory,
    ClassTypeFactory,
    SiteFactory,
    StaffProfileFactory,
    TenantSettingsFactory,
    TimetableEventFactory,
)

NO_SUCH_ID = 999_999


@pytest.fixture
def api(admin_user):
    client = APIClient(HTTP_HOST="test.localhost")
    client.force_authenticate(admin_user)
    return client


@pytest.fixture
def theirs(other_tenant):
    class_type = ClassTypeFactory(tenant=other_tenant, name="Their Secret Class")
    return {
        "class_type": class_type,
        "site": SiteFactory(tenant=other_tenant, name="Their Secret Site"),
        "staff": StaffProfileFactory(tenant=other_tenant, name="Their Secret Person", email="theirs@test.com"),
        "event": TimetableEventFactory(tenant=other_tenant, class_type=class_type),
        "equipment": Equipment.objects.create(tenant=other_tenant, name="Their Secret Rower"),
    }


def assert_refused(response, field):
    """Refused because of `field`, saying nothing about the other gym."""
    assert response.status_code == 400, response.data
    assert field in response.data["detail"], response.data
    assert "Secret" not in str(response.data)


def assert_same_as_missing(send, field, their_id):
    """Another gym's id gets the answer an id that never existed gets, so
    the answer can't be used to find out what other gyms have."""
    refused = send(their_id)
    assert_refused(refused, field)
    missing = send(NO_SUCH_ID)
    assert str(refused.data).replace(str(their_id), "ID") == str(missing.data).replace(str(NO_SUCH_ID), "ID")


class TestAttendance:
    URL = "/api/v1/attendance/records/"

    def test_cannot_record_a_count_on_their_class(self, api, theirs):
        def send(pk):
            return api.post(self.URL, {"event": pk, "count": 5}, format="json")

        assert_same_as_missing(send, "event", theirs["event"].pk)
        assert not AttendanceRecord.objects.exists()

    def test_cannot_tell_whether_their_class_was_counted(self, api, theirs, other_tenant):
        AttendanceRecordFactory(tenant=other_tenant, timetable_event=theirs["event"], count=7)

        def send(pk):
            return api.post(self.URL, {"event": pk, "count": 5}, format="json")

        assert_same_as_missing(send, "event", theirs["event"].pk)

    def test_cannot_move_a_count_to_their_class(self, api, theirs, tenant, past_event):
        record = AttendanceRecordFactory(tenant=tenant, timetable_event=past_event, count=7)
        response = api.patch(f"{self.URL}{record.pk}/", {"event": theirs["event"].pk}, format="json")
        assert_refused(response, "event")
        record.refresh_from_db()
        assert record.timetable_event_id == past_event.pk

    def test_our_own_class_still_works(self, api, past_event):
        assert api.post(self.URL, {"event": past_event.pk, "count": 5}, format="json").status_code == 201


class TestStaff:
    def test_capability_class_type(self, api, theirs, instructor, class_type):
        url = f"/api/v1/staff/{instructor.pk}/capabilities/"
        assert_same_as_missing(
            lambda pk: api.post(url, {"class_type": pk}, format="json"), "class_type", theirs["class_type"].pk
        )
        ours = api.post(url, {"class_type": class_type.pk}, format="json")
        assert ours.status_code == 201
        assert_refused(
            api.patch(f"{url}{ours.data['id']}/", {"class_type": theirs["class_type"].pk}, format="json"),
            "class_type",
        )
        assert StaffClassTypeCapability.objects.get().class_type_id == class_type.pk

    def test_an_instructor_cannot_claim_their_class_type(self, theirs, tenant, instructor):
        client = APIClient(HTTP_HOST="test.localhost")
        user = instructor.user
        user.tenant, user.role = tenant, "instructor"
        user.save()
        client.force_authenticate(user)
        response = client.post(
            f"/api/v1/staff/{instructor.pk}/capabilities/", {"class_type": theirs["class_type"].pk}, format="json"
        )
        assert_refused(response, "class_type")

    def test_availability_site(self, api, theirs, tenant, instructor):
        url = f"/api/v1/staff/{instructor.pk}/availability/"
        body = {"day_of_week": 1, "start_time": "09:00", "end_time": "12:00"}
        assert_same_as_missing(
            lambda pk: api.post(url, {**body, "site": pk}, format="json"), "site", theirs["site"].pk
        )
        ours = SiteFactory(tenant=tenant)
        created = api.post(url, {**body, "site": ours.pk}, format="json")
        assert created.status_code == 201
        assert_refused(
            api.patch(f"{url}{created.data['id']}/", {"site": theirs["site"].pk}, format="json"), "site"
        )
        assert StaffAvailability.objects.get().site_id == ours.pk
        assert api.post(url, {**body, "day_of_week": 2, "site": None}, format="json").status_code == 201

    @pytest.mark.parametrize("field", ["class_type", "site"])
    def test_pay_rate_override(self, api, theirs, tenant, instructor, class_type, field):
        url = f"/api/v1/staff/{instructor.pk}/pay-rate-overrides/"
        body = {
            "class_type": class_type.pk,
            "site": SiteFactory(tenant=tenant).pk,
            "rate_type": "per_class",
            "amount": "50.00",
            "effective_from": "2026-01-01",
        }
        assert_same_as_missing(
            lambda pk: api.post(url, {**body, field: pk}, format="json"), field, theirs[field].pk
        )
        created = api.post(url, body, format="json")
        assert created.status_code == 201, created.data
        assert_refused(
            api.patch(f"{url}{created.data['id']}/", {field: theirs[field].pk}, format="json"), field
        )
        assert getattr(StaffPayRateOverride.objects.get(), f"{field}_id") == body[field]


def test_notification_preference_staff(api, theirs, tenant, instructor):
    # Edited, not created: /notifications/preferences/ is shadowed by the
    # notifications route, so only the detail address is reachable.
    preference = NotificationPreference.objects.create(
        tenant=tenant, staff=instructor, notification_type="cover_offer"
    )
    url = f"/api/v1/notifications/preferences/{preference.pk}/"
    assert_same_as_missing(
        lambda pk: api.patch(url, {"staff": pk}, format="json"), "staff", theirs["staff"].pk
    )
    preference.refresh_from_db()
    assert preference.staff_id == instructor.pk
    assert api.patch(url, {"staff": instructor.pk, "email": False}, format="json").status_code == 200


class TestWhatsAppConsent:
    URL = "/api/v1/whatsapp/consents/"

    def test_cannot_consent_for_their_staff(self, api, theirs, instructor):
        def send(pk):
            return api.post(
                self.URL, {"staff": pk, "phone_number": "+6421000000", "consent_given": True}, format="json"
            )

        assert_same_as_missing(send, "staff", theirs["staff"].pk)
        assert not StaffWhatsAppConsent.objects.exists()
        created = send(instructor.pk)
        assert created.status_code == 201
        assert_refused(
            api.patch(f"{self.URL}{created.data['id']}/", {"staff": theirs["staff"].pk}, format="json"), "staff"
        )

    def test_cannot_tell_whether_their_staff_consented(self, api, theirs, other_tenant):
        StaffWhatsAppConsent.objects.create(
            tenant=other_tenant, staff=theirs["staff"], phone_number="+6421111111", consent_given=True
        )
        assert_same_as_missing(
            lambda pk: api.post(self.URL, {"staff": pk, "phone_number": "+6421000000"}, format="json"),
            "staff",
            theirs["staff"].pk,
        )


class TestFacilities:
    """Already refused by Facilities' own checks; kept refused here."""

    @pytest.fixture(autouse=True)
    def switched_on(self, tenant):
        TenantSettingsFactory(
            tenant=tenant,
            facilities_equipment_enabled=True,
            facilities_maintenance_enabled=True,
            fault_reporting_enabled=True,
            facilities_checklists_enabled=True,
        )

    CHECKLIST = {
        "name": "Opening", "category": "opening", "frequency": "daily",
        "due_time": "09:00", "start_date": "2026-01-01", "items": [{"text": "Lights"}],
    }

    @pytest.mark.parametrize("path, body, field, record", [
        ("equipment", {"name": "Bike"}, "site", "site"),
        ("faults", {"title": "Broken"}, "site", "site"),
        ("faults", {"title": "Broken"}, "equipment", "equipment"),
        ("fault-board", {"title": "Broken", "location": "Gym"}, "site", "site"),
        ("fault-board", {"title": "Broken", "location": "Gym"}, "equipment", "equipment"),
        ("checklists", CHECKLIST, "site", "site"),
        ("checklists", CHECKLIST, "equipment", "equipment"),
    ])
    def test_refused(self, api, theirs, path, body, field, record):
        response = api.post(
            f"/api/v1/facilities/{path}/", {**body, field: theirs[record].pk}, format="json"
        )
        assert_refused(response, field)

    def test_checklist_item_equipment(self, api, theirs):
        items = [{"text": "Lights", "equipment": theirs["equipment"].pk}]
        response = api.post("/api/v1/facilities/checklists/", {**self.CHECKLIST, "items": items}, format="json")
        assert_refused(response, "items")
        assert not ChecklistTemplate.objects.exists()
        assert not FaultReport.objects.exists()


# ─── Every serializer, including ones not written yet ────────────────────────

# Serializers that refuse other gyms' ids their own way, each covered above.
OWN_CHECK = {
    "EquipmentSerializer",
    "FaultReportSerializer",
    "FaultBoardSerializer",
    "ChecklistTemplateSerializer",
    "ChecklistItemSerializer",  # checked by ChecklistTemplateSerializer.validate_items
}


def _all_serializers():
    for module in pkgutil.walk_packages(apps.__path__, "apps."):
        if ".migrations" not in module.name and ".management" not in module.name:
            importlib.import_module(module.name)

    def below(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from below(sub)

    return {c for c in below(serializers.ModelSerializer) if c.__module__.startswith("apps.")}


def _writable_links(cls):
    """Names of the fields that take the id of a record belonging to a gym."""
    for name, field in cls().fields.items():
        relation = field.child_relation if isinstance(field, ManyRelatedField) else field
        if field.read_only or not isinstance(relation, RelatedField):
            continue
        if any(f.name == "tenant" for f in relation.queryset.model._meta.get_fields()):
            yield name


def test_every_serializer_that_takes_an_id_checks_its_gym():
    unchecked = {
        f"{cls.__module__}.{cls.__name__}": links
        for cls in _all_serializers()
        if not issubclass(cls, SameTenantMixin)
        and cls.__name__ not in OWN_CHECK
        and (links := list(_writable_links(cls)))
    }
    assert not unchecked, f"Add SameTenantMixin (apps/core/serializers.py) to: {unchecked}"
