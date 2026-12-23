"""
Create the account the end-to-end tests sign in as.

The tests drive the app through its interface, but they still need one account
to start from — signing up creates a gym through Stripe, which is not
something to run on every test pass. Everything after signing in is done by
clicking.

    python manage.py seed_e2e_owner --domain localhost

Idempotent: running it again resets the password rather than failing.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.tenants.models import TenantDomain
from apps.users.constants import UserRole
from apps.users.models import Membership, User

DEFAULT_EMAIL = "e2e-owner@example.com"
DEFAULT_PASSWORD = "e2e-password-123"
# A second, instructor-level login (same password) for journeys that must be
# checked from an instructor's seat, such as reporting an equipment fault.
INSTRUCTOR_EMAIL = "e2e-instructor@example.com"


class Command(BaseCommand):
    help = "Create or reset the owner account used by the end-to-end tests."

    def add_arguments(self, parser):
        parser.add_argument(
            "--domain",
            default="localhost",
            help="Host the tests run against. The account is created in whichever "
            "gym that host resolves to, because tenant is resolved from it.",
        )
        parser.add_argument("--email", default=DEFAULT_EMAIL)
        parser.add_argument("--password", default=DEFAULT_PASSWORD)
        parser.add_argument(
            "--create-missing",
            action="store_true",
            help="Create the gym and its host if they do not exist. For a fresh "
            "database, such as CI's.",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Also delete records left behind by previous runs. Only touches "
            "rows whose name starts with 'E2E ', so hand-made data is left alone.",
        )

    def handle(self, *args, **options):
        domain = options["domain"].strip().lower()

        tenant_domain = (
            TenantDomain.objects.select_related("tenant").filter(domain=domain).first()
        )
        if tenant_domain is None and options["create_missing"]:
            from apps.tenants.models import Tenant, TenantSettings

            tenant, _ = Tenant.objects.get_or_create(
                slug="e2e-gym",
                defaults={"name": "E2E Gym", "is_active": True},
            )
            TenantSettings.objects.get_or_create(
                tenant=tenant, defaults={"timezone": "Pacific/Auckland"}
            )
            tenant_domain = TenantDomain.objects.create(
                tenant=tenant, domain=domain, is_primary=True
            )
            self.stdout.write(f"  Created gym '{tenant.slug}' for host {domain}")

        if tenant_domain is None:
            known = ", ".join(TenantDomain.objects.values_list("domain", flat=True)) or "none"
            raise CommandError(
                f"No gym is registered against '{domain}'. Known hosts: {known}. "
                f"Add one with add_tenant_domain, or pass --create-missing."
            )

        tenant = tenant_domain.tenant
        if not tenant.is_active:
            raise CommandError(
                f"Gym '{tenant.slug}' is inactive, so requests to {domain} resolve to "
                f"no tenant and the tests would fail on every page."
            )

        with transaction.atomic():
            user, created = User.objects.get_or_create(
                email=options["email"],
                defaults={
                    "tenant": tenant,
                    "first_name": "E2E",
                    "last_name": "Owner",
                    "role": UserRole.OWNER,
                    "is_active": True,
                },
            )
            # Reset on every run: a half-finished previous run may have left the
            # account deactivated, and a stale password is a confusing failure.
            user.tenant = tenant
            user.role = UserRole.OWNER
            user.is_active = True
            user.set_password(options["password"])
            user.save()

            Membership.objects.update_or_create(
                user=user,
                tenant=tenant,
                defaults={"role": UserRole.OWNER, "is_active": True},
            )

            self._ensure_instructor(tenant, options["password"])

        if options["reset"]:
            self._clear_previous_runs(tenant)

        # Only where the tests run: these are invoices waiting for approval.
        if options["reset"] or options["create_missing"]:
            with transaction.atomic():
                self._ensure_duplicate_invoices(tenant)

        self.stdout.write(
            self.style.SUCCESS(
                f"{'Created' if created else 'Reset'} {user.email} as owner of "
                f"'{tenant.slug}' (host {domain})"
            )
        )

    def _ensure_instructor(self, tenant, password):
        """A login with no StaffProfile, so it never appears as a cover
        candidate or on the staff list the other tests count."""
        user, _ = User.objects.get_or_create(
            email=INSTRUCTOR_EMAIL,
            defaults={"tenant": tenant, "first_name": "E2E", "last_name": "Instructor"},
        )
        user.tenant = tenant
        user.role = UserRole.INSTRUCTOR
        user.is_active = True
        user.set_password(password)
        user.save()
        Membership.objects.update_or_create(
            user=user, tenant=tenant, defaults={"role": UserRole.INSTRUCTOR, "is_active": True}
        )

    def _ensure_duplicate_invoices(self, tenant):
        """One class on two people's submitted invoices, for the approval journey.

        Only an instructor can generate an invoice, and only from their own
        login, so two of them can't be made by clicking as the owner. The
        class is two months back and everything it hangs off is inactive, so
        nothing here shows up in the lists the other tests pick from.
        """
        from datetime import timedelta
        from decimal import Decimal

        from django.utils import timezone

        from apps.invoices.models import Invoice, InvoiceLineItem
        from apps.staff.models import StaffProfile
        from apps.tenants.models import Site
        from apps.timetable.models import ClassType, TimetableEvent

        if ClassType.objects.filter(tenant=tenant, name="E2E ZZ Double Billed").exists():
            return
        class_type = ClassType.objects.create(
            tenant=tenant, name="E2E ZZ Double Billed", is_active=False
        )
        site, _ = Site.objects.get_or_create(
            tenant=tenant, name="E2E ZZ Studio", defaults={"is_active": False}
        )
        start = timezone.now() - timedelta(days=60)
        event = TimetableEvent.objects.create(
            tenant=tenant, class_type=class_type, site=site, capacity=20,
            start_datetime=start, end_datetime=start + timedelta(hours=1),
            status=TimetableEvent.Status.COMPLETED,
        )
        for index, name in enumerate(("E2E ZZ First Biller", "E2E ZZ Second Biller")):
            email = f"e2e-biller-{index}@example.com"
            user, _ = User.objects.get_or_create(
                email=email, defaults={"tenant": tenant, "role": UserRole.INSTRUCTOR, "is_active": False}
            )
            staff = StaffProfile.objects.create(
                tenant=tenant, user=user, name=name, email=email,
                role=UserRole.INSTRUCTOR, status=StaffProfile.Status.SUSPENDED,
            )
            if index == 0:
                event.instructor = staff
                event.save(update_fields=["instructor"])
            invoice = Invoice.objects.create(
                tenant=tenant, instructor=staff, status=Invoice.Status.SUBMITTED,
                submitted_at=timezone.now(),
                period_start=start.date(), period_end=start.date() + timedelta(days=13),
            )
            InvoiceLineItem.objects.create(
                tenant=tenant, invoice=invoice, timetable_event=event,
                description=class_type.name, quantity=1, rate=Decimal("50"),
            )
            invoice.recalculate_total()

    def _clear_previous_runs(self, tenant):
        """Remove what earlier runs created, so a run starts from a known state.

        Without this the suite is not repeatable: the second run finds the
        class it meant to assign an instructor to already assigned, and fails
        for a reason that has nothing to do with the code.

        Everything the tests make is prefixed "E2E ", and only that prefix is
        matched — anything created by hand in the same gym survives.
        """
        from apps.cover.models import CoverOffer, CoverRequest
        from apps.staff.models import StaffProfile
        from apps.timetable.models import ClassType, TimetableEvent

        events = TimetableEvent.objects.filter(
            tenant=tenant, class_type__name__startswith="E2E "
        )
        offers = CoverOffer.objects.filter(cover_request__timetable_event__in=events)
        requests = CoverRequest.objects.filter(timetable_event__in=events)

        counts = {
            "cover offers": offers.count(),
            "cover requests": requests.count(),
            "classes": events.count(),
        }
        offers.delete()
        requests.delete()
        # Before the classes: a line's class is cleared, not deleted, with it.
        from apps.invoices.models import Invoice

        Invoice.objects.filter(tenant=tenant, instructor__name__startswith="E2E ").delete()
        events.delete()

        for model, label in (
            (ClassType, "class types"),
            (StaffProfile, "staff"),
        ):
            qs = model.objects.filter(tenant=tenant, name__startswith="E2E ")
            counts[label] = qs.count()
            qs.delete()

        # Sites are named separately from the rest.
        from apps.tenants.models import Site

        sites = Site.objects.filter(tenant=tenant, name__startswith="E2E ")
        counts["locations"] = sites.count()
        sites.delete()

        # Facilities: equipment and faults the tests made, and the switches put
        # back on so the menu items the tests click are there.
        from apps.facilities.models import Equipment, FaultReport
        from apps.tenants.models import TenantSettings

        from apps.facilities.models import ChecklistTemplate

        checklists = ChecklistTemplate.objects.filter(tenant=tenant, name__startswith="E2E ")
        counts["checklists"] = checklists.count()
        checklists.delete()  # their due checks and answers go with them
        faults = FaultReport.objects.filter(tenant=tenant, title__startswith="E2E ")
        counts["faults"] = faults.count()
        faults.delete()
        equipment = Equipment.objects.filter(tenant=tenant, name__startswith="E2E ")
        counts["equipment"] = equipment.count()
        equipment.delete()
        TenantSettings.objects.filter(tenant=tenant).update(
            facilities_equipment_enabled=True,
            facilities_maintenance_enabled=True,
            fault_reporting_enabled=True,
            facilities_checklists_enabled=True,
            checklist_roles=["owner", "admin", "gym_manager", "team_leader"],
        )

        removed = ", ".join(f"{n} {label}" for label, n in counts.items() if n)
        self.stdout.write(f"  Cleared from earlier runs: {removed or 'nothing'}")
