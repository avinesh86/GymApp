"""Finding a login by email address, exactly.

MySQL's collation treats accented letters as plain ones, so a plain filter()
can return the login of a different, lookalike address.
"""

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .models import User


class EmailRefused(ValueError):
    """The address can't be used. The message says why."""


def find_login(email) -> User | None:
    """The login with exactly this address, or None."""
    email = str(email or "").strip()
    if not email:
        return None
    if not email.isascii():
        raise EmailRefused("Use an email address without accents or special letters.")
    try:
        validate_email(email)
    except ValidationError as exc:
        raise EmailRefused("Enter a valid email address.") from exc
    email = email.lower()
    user = User.objects.filter(email=email).first()
    if user and user.email.lower() != email:
        raise EmailRefused("This address is too similar to one already in use. Please contact FitOps.")
    return user
