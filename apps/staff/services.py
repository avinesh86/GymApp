"""Staff-related domain services."""

import logging
from typing import TYPE_CHECKING

from django.db import transaction
from django.utils import timezone

from apps.users.addresses import find_login
from apps.users.constants import UserRole
from apps.users.emails import send_invite_email, send_join_email
from apps.users.models import Membership, User

if TYPE_CHECKING:
    # Imported lazily inside the functions at runtime — apps.staff.models
    # imports from users, so a module-level import would be circular.
    from apps.staff.models import StaffProfile

logger = logging.getLogger(__name__)


def _split_name(name: str) -> tuple[str, str]:
    parts = (name or "").split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


@transaction.atomic
def _ensure_membership(user: User, tenant, role: str) -> Membership:
    """Give the user a place in this gym.

    A login from another gym is only invited: it opens this gym once its owner
    accepts from their own email (apps/users/joining.py).
    """
    at_home = user.tenant_id == tenant.id
    # Locked, so that accepting at the same moment isn't undone.
    membership, created = Membership.objects.select_for_update().get_or_create(
        user=user,
        tenant=tenant,
        # An old login may have no membership at its home gym yet. Its own role
        # is what it has there.
        defaults={
            "role": user.role if at_home else role,
            "is_active": at_home,
            "invited_at": None if at_home else timezone.now(),
        },
    )
    if not created and not membership.is_active:
        # They come back with the access asked for now, not what they had.
        # Someone still to accept stays that way, and only the Access screen
        # changes an invited owner or gym manager: it checks who is asking.
        if not (membership.is_invited and membership.role in UserRole.FULL_ACCESS_ROLES):
            membership.role = role
        membership.is_active = not membership.is_invited
        membership.save(update_fields=["role", "is_active"])
    return membership


def send_invitation(user: User, tenant, *, created: bool) -> bool | None:
    """Email someone just added to a gym: to choose a password if their login
    is new, or to accept if they have one from another gym. Returns whether it
    was sent, or None if there was nothing to send."""
    if created:
        return send_invite_email(user)
    membership = user.memberships.invited().filter(tenant=tenant).first()
    return send_join_email(membership) if membership else None


def invite_existing_login(user: User, tenant, role: str, name: str) -> bool | None:
    """Ask someone from another gym to join, with a staff profile ready if the
    role needs one. Returns whether the email was sent."""
    from apps.staff.models import StaffProfile

    with transaction.atomic():
        _ensure_membership(user, tenant, role)
        profiles = StaffProfile.objects.filter(tenant=tenant, email=user.email)
        if profiles.exists():
            # Cancelling an earlier invite made it inactive, and it may have
            # been deleted since.
            profiles.update(user=user, role=role, status=StaffProfile.Status.ACTIVE, is_deleted=False)
        elif role in UserRole.STAFF_ROLES:
            StaffProfile.objects.create(tenant=tenant, user=user, name=name or user.email, email=user.email, role=role)
    return send_invitation(user, tenant, created=False)


def cancel_invitation(user: User, tenant) -> bool:
    """Withdraw an invite nobody has accepted. False if they just did."""
    from apps.staff.models import StaffProfile

    with transaction.atomic():
        cancelled, _ = user.memberships.invited().filter(tenant=tenant).delete()
        if cancelled:
            StaffProfile.objects.filter(user=user, tenant=tenant).update(status=StaffProfile.Status.INACTIVE)
    return bool(cancelled)


def sync_membership_role(user: User, tenant, role: str) -> None:
    """Carry a staff profile's role through to the person's access in this gym.

    Permissions are checked against the Membership for the active gym (copied
    onto the user per request), so that is what has to change. User.role is the
    person's default and only follows when this gym is their home gym.
    """
    mapped_role = UserRole.from_staff_role(role)
    Membership.objects.filter(user=user, tenant=tenant).update(role=mapped_role)
    if user.tenant_id == tenant.id and user.role != mapped_role:
        user.role = mapped_role
        user.save(update_fields=["role"])


def provision_user(*, email, name, tenant, role, send_invite=False) -> tuple[User, bool]:
    """Find-or-create the global login User for a staff member and gym membership.

    One global User per person (keyed by email). A person at several gyms keeps
    one login and gains a Membership per gym:

    - A User with this email exists: reuse it. If it's from another gym, they
      are invited and join once they accept. created=False.
    - No such User: create one with an unusable password (login blocked until
      the invite is accepted). created=True.

    With send_invite, emails them the link to do so.

    Does NOT touch StaffProfile — call before creating/saving the profile, since
    StaffProfile.user is required. Returns (user, created).
    """
    email = (email or "").strip().lower()
    if not email:
        raise ValueError("A staff email is required to provision a user.")

    mapped_role = UserRole.from_staff_role(role)

    user = find_login(email)
    created = False
    if user is None:
        first_name, last_name = _split_name(name)
        # create_user calls set_password(None) -> unusable password.
        user = User.objects.create_user(
            email=email,
            tenant=tenant,
            first_name=first_name,
            last_name=last_name,
            role=mapped_role,
            is_active=True,
            password=None,
        )
        created = True

    already_invited = user.memberships.invited().filter(tenant=tenant).exists()
    _ensure_membership(user, tenant, mapped_role)

    # Importing the same file twice shouldn't email people twice.
    if send_invite and not already_invited:
        send_invitation(user, tenant, created=created)

    return user, created


def provision_user_for_staff(staff, *, send_invite: bool = False) -> tuple[User, bool]:
    """Ensure an already-saved StaffProfile has a linked login User + membership.

    Used by the backfill command for legacy profiles. New profiles should set
    their user at creation time via provision_user(). Returns (user, created).
    """
    if staff.user_id:
        _ensure_membership(staff.user, staff.tenant, UserRole.from_staff_role(staff.role))
        return staff.user, False

    user, created = provision_user(
        email=staff.email,
        name=staff.name,
        tenant=staff.tenant,
        role=staff.role,
        send_invite=send_invite,
    )
    staff.user = user
    staff.save(update_fields=["user", "updated_at"])
    return user, created


def provision_staff_for_user(user, tenant) -> tuple["StaffProfile | None", bool]:
    """Ensure an instructor-level user has a StaffProfile in `tenant`.

    The Access screen creates a login; scheduling, class assignment and the
    whole cover system work on StaffProfile. Without this, someone added there
    as an Instructor has an account but is invisible to the roster and can
    never be offered cover.

    Only instructor-level roles get a profile — an owner or payroll user is not
    someone you put on the timetable. Returns (profile, created); profile is
    None when the role does not warrant one.
    """
    from apps.staff.models import StaffProfile

    if user.role not in UserRole.STAFF_ROLES:
        return None, False

    existing = StaffProfile.objects.filter(
        tenant=tenant, user=user, is_deleted=False
    ).first()
    if existing:
        return existing, False

    profile = StaffProfile.objects.create(
        tenant=tenant,
        user=user,
        name=user.full_name or user.email,
        email=user.email,
        role=user.role,
        status=StaffProfile.Status.ACTIVE,
    )
    return profile, True
