"""Transactional emails for the users app (invite + password reset).

Sent from the shared FitOps address, not a gym's own mailbox: these links open
someone's login. Each message carries a single action link, so they share one
HTML shell — users/account_action_email.html — with a plain-text
alternative for clients that will not render it.
"""

import logging

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from apps.tenants.email import get_account_email_sender

from .invites import build_invite_url
from .joining import build_join_url, needs_password
from .models import Membership, User

logger = logging.getLogger(__name__)


def _send(
    user: User,
    subject: str,
    *,
    kind: str,
    heading: str,
    intro: str,
    action_label: str,
    action_url: str,
    footer_note: str,
    plain_body: str,
    tenant=None,
) -> bool:
    """Send one account email. Failures are logged, never raised."""
    sender = get_account_email_sender(tenant or user.tenant)

    html_body = render_to_string(
        "users/account_action_email.html",
        {
            "heading": heading,
            "greeting_name": user.first_name or "there",
            "intro": intro,
            "action_label": action_label,
            "action_url": action_url,
            "footer_note": footer_note,
        },
    )

    message = EmailMultiAlternatives(
        subject=subject,
        body=plain_body,
        from_email=sender.from_email,
        to=[user.email],
        reply_to=[sender.reply_to] if sender.reply_to else None,
        connection=sender.connection,
    )
    message.attach_alternative(html_body, "text/html")

    try:
        message.send()
        return True
    except Exception:
        logger.exception("Failed to send %s email to %s", kind, user.email)
        return False


def send_invite_email(user: User) -> bool:
    """Email a staff member their set-password link."""
    gym_name = user.tenant.name
    url = build_invite_url(user)
    return _send(
        user,
        f"You've been added to {gym_name} on FitOps",
        kind="invite",
        heading="Welcome to FitOps",
        intro=(
            f"{gym_name} has set up a FitOps account for you. "
            "Set your password to log in."
        ),
        action_label="Set your password",
        action_url=url,
        footer_note="This link expires once you set your password.",
        plain_body=(
            f"Hi {user.first_name or 'there'},\n\n"
            f"{gym_name} has set up a FitOps account for you. "
            "Set your password to log in:\n\n"
            f"{url}\n\n"
            "This link expires once you set your password.\n"
        ),
    )


def send_join_email(membership: Membership) -> bool:
    """Ask someone who already has a login to join another gym."""
    user, gym_name = membership.user, membership.tenant.name
    url = build_join_url(membership)
    ask = f"{gym_name} would like to add you on FitOps. You already have a login, so accept to add this gym to it."
    if needs_password(user):
        ask += (
            " We haven't confirmed yet that this email is yours, so you'll choose a new password to keep your login"
            " safe. Your old password will stop working at every gym."
        )
    note = "This link works once, for 14 days. If you don't know this gym, ignore this email and nothing changes."
    return _send(
        user,
        f"Join {gym_name} on FitOps",
        kind="join",
        heading=f"Join {gym_name}",
        intro=ask,
        action_label="Accept",
        action_url=url,
        footer_note=note,
        plain_body=f"Hi {user.first_name or 'there'},\n\n{ask}\n\n{url}\n\n{note}\n",
        tenant=membership.tenant,
    )


def send_password_reset_email(user: User) -> bool:
    """Email a user a password-reset link (single-use token)."""
    url = build_invite_url(user)
    return _send(
        user,
        "Reset your FitOps password",
        kind="password reset",
        heading="Reset your password",
        intro=(
            "We received a request to reset your FitOps password. "
            "Choose a new one using the button below."
        ),
        action_label="Reset password",
        action_url=url,
        footer_note=(
            "This link expires after use, or in a few days. "
            "If you didn't request this, you can ignore this email."
        ),
        plain_body=(
            f"Hi {user.first_name or 'there'},\n\n"
            "We received a request to reset your FitOps password. "
            "Set a new password here:\n\n"
            f"{url}\n\n"
            "This link expires after use, or in a few days. "
            "If you didn't request this, you can ignore this email.\n"
        ),
    )
