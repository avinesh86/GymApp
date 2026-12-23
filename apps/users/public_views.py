"""
Public (unauthenticated) endpoints for staff invite acceptance.

Mounted under /api/v1/public/, which the tenant middleware exempts — these
views resolve the user from the signed invite token, not from a tenant host.
"""

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .emails import send_password_reset_email
from .invites import get_user_from_invite
from .joining import get_invited_membership, needs_password
from .models import User


class RequestPasswordResetView(APIView):
    """POST /api/v1/public/password-reset/ {email} — email a reset link.

    Always returns 200 regardless of whether the email exists, to avoid
    leaking which addresses have accounts (no user enumeration).
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if email:
            user = User.objects.filter(email=email, is_active=True).first()
            if user is not None:
                send_password_reset_email(user)
        return Response(
            {"detail": "If that email has an account, a reset link is on its way."}
        )


class ValidateInviteView(APIView):
    """GET /api/v1/public/set-password/?uid=&token= — check a link before showing the form."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        user = get_user_from_invite(
            request.query_params.get("uid", ""),
            request.query_params.get("token", ""),
        )
        if user is None:
            return Response({"valid": False}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {"valid": True, "email": user.email, "name": user.full_name}
        )


class SetPasswordView(APIView):
    """POST /api/v1/public/set-password/ {uid, token, password} — accept invite."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        uid = request.data.get("uid", "")
        token = request.data.get("token", "")
        password = request.data.get("password", "")

        user = get_user_from_invite(uid, token)
        if user is None:
            return Response(
                {"detail": "This link is invalid or has expired."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_password(password, user=user)
        except DjangoValidationError as exc:
            return Response({"password": exc.messages}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(password)
        user.email_confirmed = True
        user.save(update_fields=["password", "email_confirmed"])
        # Setting the password changes the hash, so the invite token is now spent.
        return Response({"detail": "Password set. You can now log in."})


class JoinGymView(APIView):
    """/api/v1/public/join/ — someone with a login accepts a gym's invite.

    GET ?token= says which gym it is; POST {token, password?} accepts.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        membership = get_invited_membership(request.query_params.get("token", ""))
        if membership is None:
            return Response({"valid": False}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "valid": True,
                "gym": membership.tenant.name,
                "email": membership.user.email,
                "needs_password": needs_password(membership.user),
            }
        )

    @transaction.atomic
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        membership = get_invited_membership(data.get("token", ""), lock=True)
        if membership is None:
            return Response(
                {"detail": "This link is invalid or has expired."}, status=status.HTTP_400_BAD_REQUEST
            )
        user = membership.user

        if needs_password(user):
            password = data.get("password", "")
            if not isinstance(password, str) or not password:
                return Response({"password": ["Choose a password."]}, status=status.HTTP_400_BAD_REQUEST)
            try:
                validate_password(password, user=user)
            except DjangoValidationError as exc:
                return Response({"password": exc.messages}, status=status.HTTP_400_BAD_REQUEST)
            user.set_password(password)
            user.email_confirmed = True

        if not user.is_active:
            # The gym that turned the login off stays closed to them, but it
            # can't keep them out of this one.
            user.memberships.filter(is_active=True).update(is_active=False)
            user.is_active = True
        user.save(update_fields=["password", "email_confirmed", "is_active"])
        membership.is_active = True
        membership.invited_at = None
        membership.save(update_fields=["is_active", "invited_at"])
        return Response({"detail": f"You've joined {membership.tenant.name}."})
