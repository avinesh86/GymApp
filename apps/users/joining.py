"""Links that let someone who already has a login join another gym.

One login opens every gym its owner belongs to, so a gym can't add an existing
login by itself: the person accepts from their own email. The link carries when
it was sent, so sending another replaces it, and accepting it uses it up.
"""

from urllib.parse import urlencode

from django.conf import settings
from django.core import signing

from .models import Membership, User

SALT = "users.join-gym"
LINK_LASTS = 14 * 24 * 60 * 60  # seconds


def build_join_url(membership: Membership) -> str:
    token = signing.dumps([membership.pk, membership.invited_at.isoformat()], salt=SALT)
    return f"{settings.FRONTEND_URL.rstrip('/')}/join?{urlencode({'token': token})}"


def get_invited_membership(token, *, lock: bool = False) -> Membership | None:
    """The invitation a link is for, or None if it can no longer be used."""
    if not isinstance(token, str):
        return None
    try:
        pk, invited_at = signing.loads(token, salt=SALT, max_age=LINK_LASTS)
    except signing.BadSignature:
        return None
    rows = Membership.objects.invited().select_related("user", "tenant")
    if lock:
        # The login first, so a password change under way can't undo this one,
        # and accepting two gyms at once waits its turn.
        User.objects.select_for_update(of=("self",)).filter(memberships__pk=pk).first()
        rows = rows.select_for_update(of=("self",))
    membership = rows.filter(pk=pk, tenant__is_active=True).first()
    if membership is None or membership.invited_at.isoformat() != invited_at:
        return None
    return membership


def needs_password(user) -> bool:
    """Until someone has chosen a password from an emailed link, whoever made
    the login may know the one it has."""
    return not (user.email_confirmed and user.has_usable_password())
