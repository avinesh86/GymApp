"""A class on more than one invoice is shown to the manager, who has to
confirm it before the invoice goes to payroll."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.invoices.models import Invoice, InvoiceLineItem
from apps.users.models import Membership
from tests.factories import TimetableEventFactory

pytestmark = pytest.mark.django_db
S = Invoice.Status


def _api(user, tenant):
    Membership.objects.get_or_create(
        user=user, tenant=tenant, defaults={"role": user.role, "is_active": True}
    )
    client = APIClient()
    client.force_authenticate(user=user)
    client.defaults["HTTP_HOST"] = "test.localhost"
    return client


@pytest.fixture
def event(tenant, class_type, instructor):
    start = timezone.now() - timedelta(days=2)
    return TimetableEventFactory(
        tenant=tenant, class_type=class_type, instructor=instructor,
        start_datetime=start, end_datetime=start + timedelta(hours=1), status="completed",
    )


def _invoice(staff, event, status=S.SUBMITTED, **line):
    today = timezone.localdate()
    invoice = Invoice.objects.create(
        tenant=staff.tenant, instructor=staff, status=status,
        period_start=today - timedelta(days=13), period_end=today,
    )
    InvoiceLineItem.objects.create(
        tenant=staff.tenant, invoice=invoice, timetable_event=event, description="Class",
        quantity=1, rate=Decimal("50"), amount=Decimal("50"), **line,
    )
    return invoice


@pytest.fixture
def pair(event, instructor, instructor_b):
    return _invoice(instructor, event), _invoice(instructor_b, event, status=S.PAID)


def _approve(api, invoice, **data):
    return api.post(f"/api/v1/invoices/{invoice.pk}/approve/", data, format="json")


def test_the_manager_sees_who_else_has_the_class(tenant, manager_user, pair, instructor_b, class_type):
    mine, other = pair

    data = _api(manager_user, tenant).get(f"/api/v1/invoices/{mine.pk}/").data

    [row] = data["duplicate_classes"]
    assert row["class_name"] == class_type.name
    assert row["invoice"] == other.pk
    assert row["invoice_number"] == other.invoice_number
    assert row["instructor_name"] == instructor_b.name
    assert row["invoice_status"] == "paid"


def test_the_list_marks_the_invoice(tenant, manager_user, pair, instructor):
    clean = _invoice(instructor, None)
    data = _api(manager_user, tenant).get("/api/v1/invoices/").data
    marked = {row["id"]: row["has_duplicate_classes"] for row in data["results"]}
    assert marked == {pair[0].pk: True, pair[1].pk: True, clean.pk: False}


def test_approval_waits_for_the_manager_to_confirm(tenant, manager_user, pair):
    mine, _ = pair
    api = _api(manager_user, tenant)

    refused = _approve(api, mine)

    assert refused.status_code == 409
    assert refused.data["code"] == "duplicate_classes"
    mine.refresh_from_db()
    assert mine.status == S.SUBMITTED

    ids = [row["id"] for row in refused.data["duplicate_classes"]]
    assert _approve(api, mine, confirmed_duplicates=ids).status_code == 200
    mine.refresh_from_db()
    assert mine.status == S.MANAGER_APPROVED
    assert "also on another invoice" in mine.approvals.get().notes


def test_a_duplicate_that_appears_after_the_manager_looked_is_not_waved_through(tenant, manager_user, pair, event, instructor):
    mine, _ = pair
    api = _api(manager_user, tenant)
    seen = [row["id"] for row in api.get(f"/api/v1/invoices/{mine.pk}/").data["duplicate_classes"]]
    _invoice(instructor, event, status=S.DRAFT)

    assert _approve(api, mine, confirmed_duplicates=seen).status_code == 409


def test_nothing_extra_is_asked_when_there_is_no_duplicate(tenant, manager_user, event, instructor):
    assert _approve(_api(manager_user, tenant), _invoice(instructor, event)).status_code == 200


def test_cancelled_deleted_and_bonus_lines_do_not_count(tenant, manager_user, event, instructor, instructor_b):
    mine = _invoice(instructor, event)
    _invoice(instructor_b, event, status=S.CANCELLED)
    _invoice(instructor_b, event, is_bonus=True)
    _invoice(instructor_b, event).soft_delete()
    removed = _invoice(instructor_b, event)
    removed.line_items.get().soft_delete()

    data = _api(manager_user, tenant).get(f"/api/v1/invoices/{mine.pk}/").data
    assert data["duplicate_classes"] == []


def test_an_instructor_is_not_shown_other_peoples_invoices(tenant, pair, instructor, instructor_b):
    api = _api(instructor.user, tenant)

    detail = api.get(f"/api/v1/invoices/{pair[0].pk}/")
    listing = api.get("/api/v1/invoices/")

    assert detail.data["duplicate_classes"] == []
    assert "has_duplicate_classes" not in listing.data["results"][0]
    assert instructor_b.name not in str(detail.data)


def test_the_approval_note_does_not_name_the_other_instructor(tenant, manager_user, pair, instructor, instructor_b):
    mine, _ = pair
    api = _api(manager_user, tenant)
    ids = [row["id"] for row in _approve(api, mine).data["duplicate_classes"]]
    _approve(api, mine, confirmed_duplicates=ids)

    seen_by_instructor = _api(instructor.user, tenant).get(f"/api/v1/invoices/{mine.pk}/").data
    assert instructor_b.name not in str(seen_by_instructor)
