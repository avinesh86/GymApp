"""
The search boxes on the Staff and Invoices pages.

Both send `?search=`, which the server used to ignore: the list came back
unfiltered whatever was typed.
"""

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.invoices.views import InvoiceViewSet
from apps.staff.models import StaffProfile
from apps.staff.views import StaffProfileViewSet
from tests.factories import InvoiceFactory, StaffProfileFactory

pytestmark = pytest.mark.django_db


def _list(viewset, tenant, user, **params):
    request = APIRequestFactory().get("/", params)
    request.tenant = tenant
    force_authenticate(request, user=user)
    response = viewset.as_view({"get": "list"})(request)
    assert response.status_code == 200, response.data
    return response.data["results"]


def _staff_names(tenant, user, **params):
    return [row["name"] for row in _list(StaffProfileViewSet, tenant, user, **params)]


def _invoice_numbers(tenant, user, **params):
    return {row["invoice_number"] for row in _list(InvoiceViewSet, tenant, user, **params)}


# ─── Staff ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("typed", ["Aroha", "aroha", "roh", "Ngata", "ngata aroha", "  Aroha "])
def test_staff_search_matches_part_of_the_name(tenant, manager_user, typed):
    StaffProfileFactory(tenant=tenant, name="Aroha Ngata")
    StaffProfileFactory(tenant=tenant, name="Ben Smith")

    assert _staff_names(tenant, manager_user, search=typed) == ["Aroha Ngata"]


def test_staff_search_with_no_match_is_empty(tenant, manager_user):
    StaffProfileFactory(tenant=tenant, name="Aroha Ngata")

    assert _staff_names(tenant, manager_user, search="zzz") == []


def test_staff_search_combines_with_filters_and_sort(tenant, manager_user):
    StaffProfileFactory(tenant=tenant, name="Sam A")
    StaffProfileFactory(tenant=tenant, name="Sam B")
    StaffProfileFactory(tenant=tenant, name="Sam C", status=StaffProfile.Status.INACTIVE)
    StaffProfileFactory(tenant=tenant, name="Zoe")

    names = _staff_names(tenant, manager_user, search="sam", status="active", ordering="-name")

    assert names == ["Sam B", "Sam A"]


def test_staff_search_stays_inside_the_gym(tenant, other_tenant, manager_user):
    StaffProfileFactory(tenant=tenant, name="Aroha Here")
    StaffProfileFactory(tenant=other_tenant, name="Aroha Elsewhere")

    assert _staff_names(tenant, manager_user, search="aroha") == ["Aroha Here"]


def test_staff_search_leaves_out_deleted_staff(tenant, manager_user):
    StaffProfileFactory(tenant=tenant, name="Aroha Gone", is_deleted=True)

    assert _staff_names(tenant, manager_user, search="aroha") == []


# ─── Invoices ────────────────────────────────────────────────────────────────

@pytest.fixture
def invoices(tenant):
    aroha = StaffProfileFactory(tenant=tenant, name="Aroha Ngata")
    ben = StaffProfileFactory(tenant=tenant, name="Ben Smith")
    InvoiceFactory(tenant=tenant, instructor=aroha, invoice_number="INV-20260601-ABCD")
    InvoiceFactory(
        tenant=tenant, instructor=ben, invoice_number="INV-20260701-WXYZ", status="submitted"
    )


@pytest.mark.parametrize(
    "typed", ["aroha", "Ngata", "INV-20260601-ABCD", "inv-20260601-abcd", "abcd", "20260601"]
)
def test_invoice_search_matches_name_or_number(tenant, manager_user, invoices, typed):
    assert _invoice_numbers(tenant, manager_user, search=typed) == {"INV-20260601-ABCD"}


def test_invoice_search_combines_with_status(tenant, manager_user, invoices):
    assert _invoice_numbers(tenant, manager_user, search="INV", status="submitted") == {
        "INV-20260701-WXYZ"
    }


def test_invoice_search_works_for_payroll(tenant, payroll_user, invoices):
    assert _invoice_numbers(tenant, payroll_user, search="ben") == {"INV-20260701-WXYZ"}


def test_invoice_search_stays_inside_the_gym(tenant, other_tenant, manager_user, invoices):
    elsewhere = StaffProfileFactory(tenant=other_tenant, name="Aroha Elsewhere")
    InvoiceFactory(tenant=other_tenant, instructor=elsewhere, invoice_number="INV-20260601-ABCE")

    assert _invoice_numbers(tenant, manager_user, search="aroha") == {"INV-20260601-ABCD"}
    assert _invoice_numbers(tenant, manager_user, search="INV-20260601") == {"INV-20260601-ABCD"}


def test_instructor_search_only_finds_their_own_invoices(tenant, instructor_user, invoices):
    me = StaffProfileFactory(tenant=tenant, user=instructor_user, name="Mia Own")
    InvoiceFactory(tenant=tenant, instructor=me, invoice_number="INV-20260601-MINE")

    # Neither someone else's name nor their invoice number gives anything away.
    assert _invoice_numbers(tenant, instructor_user, search="aroha") == set()
    assert _invoice_numbers(tenant, instructor_user, search="ABCD") == set()
    assert _invoice_numbers(tenant, instructor_user, search="INV-20260601") == {"INV-20260601-MINE"}
