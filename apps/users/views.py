from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from apps.core.audit import log_audit
from apps.core.permissions import IsAdmin

from .addresses import EmailRefused, find_login
from .constants import UserRole
from .emails import send_invite_email, send_join_email, send_password_reset_email
from .models import Membership, User
from .serializers import (
    ChangePasswordSerializer,
    GymUserSerializer,
    OwnAccountSerializer,
    UserListSerializer,
    UserSerializer,
)


class UserViewSet(ModelViewSet):
    permission_classes = [IsAdmin]

    def get_serializer_class(self):
        if self.action == "list":
            return UserListSerializer
        if self.action == "create":
            return UserSerializer
        return GymUserSerializer

    def get_queryset(self):
        # List users by membership in the active gym, not by User.tenant — a
        # user's default tenant may differ from the gym they're a member of.
        #
        # Deliberately not filtered by User.is_active: a deactivated user still
        # belongs to the gym, and hiding them left no way to reactivate anyone
        # from the UI. Removal from a gym is the membership flag below, set by
        # destroy().
        return (
            User.objects.filter(
                # In this gym, or invited to it.
                Q(memberships__is_active=True) | Q(memberships__invited_at__isnull=False),
                memberships__tenant=self.request.tenant,
            )
            .distinct()
            .annotate(
                role_here=Subquery(
                    Membership.objects.filter(user=OuterRef("pk"), tenant=self.request.tenant).values("role")[:1]
                ),
                invited_here=Exists(
                    Membership.objects.invited().filter(user=OuterRef("pk"), tenant=self.request.tenant)
                ),
            )
            .order_by("email")
        )

    def _check_may_decide(self, *roles):
        if not UserRole.may_decide(self.request.user.role, *roles):
            raise PermissionDenied("Only an owner or gym manager can do that for an owner or gym manager.")

    def create(self, request, *args, **kwargs):
        try:
            user = find_login(request.data.get("email"))
        except EmailRefused as exc:
            raise ValidationError({"email": [str(exc)]}) from exc
        if user:
            membership = user.memberships.filter(tenant=request.tenant).first()
            if membership is None and user.tenant_id == request.tenant.id:
                # An old login from this gym that never got its membership.
                membership = Membership.objects.create(user=user, tenant=request.tenant, role=user.role)
            if membership is None:
                return self._invite_from_another_gym(user, request.data)
            if not membership.is_active and not membership.is_invited:
                return self._put_back(membership, request.data.get("role"))
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        invite_sent = send_invite_email(serializer.instance)
        return Response({**serializer.data, "invite_sent": invite_sent}, status=status.HTTP_201_CREATED)

    def _check_role(self, role):
        if not isinstance(role, str) or role not in dict(UserRole.CHOICES):
            raise ValidationError({"role": ["Choose a role."]})
        self._check_may_decide(role)

    def _as_shown_here(self, user):
        user = self.get_queryset().filter(pk=user.pk).first()
        if user is None:
            raise ValidationError({"detail": "Someone else has just removed this person. Try again."})
        return GymUserSerializer(user, context=self.get_serializer_context()).data

    def _invite_from_another_gym(self, user, data):
        """They have a login already, so they join once they accept."""
        from apps.staff.services import invite_existing_login

        role = data.get("role")
        self._check_role(role)
        name = f"{data.get('first_name') or ''} {data.get('last_name') or ''}".strip()[:200]
        invite_sent = invite_existing_login(user, self.request.tenant, role, name)
        shown = self._as_shown_here(user)
        return Response(
            {**shown, "invite_sent": invite_sent, "must_accept": shown["invited"]},
            status=status.HTTP_201_CREATED,
        )

    def _put_back(self, membership, role):
        """Inviting someone this gym removed undoes the removal. They keep
        their own name and password. If they never chose one, they are emailed
        a new link."""
        from apps.staff.models import StaffProfile
        from apps.staff.services import provision_staff_for_user

        self._check_role(role)
        user = membership.user
        with transaction.atomic():
            membership.role = role
            membership.is_active = True
            membership.save(update_fields=["role", "is_active"])
            if not user.is_active and not user.is_used_outside(self.request.tenant):
                user.is_active = True
                user.save(update_fields=["is_active"])
            self._carry_role_through(user, role)
            # As for a first invite. An old profile, even a deleted one, is
            # left to the Staff page.
            if not StaffProfile.objects.filter(tenant=self.request.tenant, email=user.email).exists():
                user.role = role  # in memory only: their role here
                provision_staff_for_user(user, self.request.tenant)
        data = {**self._as_shown_here(user), "restored": True}
        if user.is_active and not user.has_usable_password():
            data["invite_sent"] = send_invite_email(user)
        return Response(data)

    def _carry_role_through(self, user, role):
        # Access is checked against the membership for the active gym, and the
        # roster reads the staff profile. Saving User.role alone showed the new
        # role in this list while the person kept their old access.
        from apps.staff.models import StaffProfile
        from apps.staff.services import sync_membership_role

        sync_membership_role(user, self.request.tenant, role)
        StaffProfile.objects.filter(user=user, tenant=self.request.tenant, is_deleted=False).update(role=role)

    def perform_create(self, serializer):
        self._check_may_decide(serializer.validated_data.get("role"))
        user = serializer.save(tenant=self.request.tenant)
        Membership.objects.get_or_create(
            user=user,
            tenant=self.request.tenant,
            defaults={"role": user.role, "is_active": True},
        )

        # An instructor needs a StaffProfile as well as a login — that is what
        # the roster, class assignment and cover offers all work from. Creating
        # the account alone left them invisible to every one of those.
        from apps.staff.services import provision_staff_for_user

        provision_staff_for_user(user, self.request.tenant)

    def perform_update(self, serializer):
        role = serializer.validated_data.get("role")
        self._check_may_decide(serializer.instance.role_here, role)
        user = serializer.save()
        if role:
            self._carry_role_through(user, role)
            user.role_here = role

    def destroy(self, request, *args, **kwargs):
        # Removing a user is per-gym: deactivate their membership in THIS gym.
        # Only disable the login entirely if no other gym relies on it.
        instance = self.get_object()
        if instance.pk == request.user.pk:
            return Response({"detail": "You can't remove yourself."}, status=status.HTTP_400_BAD_REQUEST)
        self._check_may_decide(instance.role_here)
        if instance.invited_here:
            from apps.staff.services import cancel_invitation

            if not cancel_invitation(instance, request.tenant):
                return self._just_accepted()
            return Response(status=status.HTTP_204_NO_CONTENT)
        with transaction.atomic():
            # Locked, as they may be joining another gym at this moment.
            login = User.objects.select_for_update().get(pk=instance.pk)
            login.memberships.filter(tenant=request.tenant).update(is_active=False)
            if not login.is_used_outside(request.tenant):
                login.is_active = False
                login.save(update_fields=["is_active"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get", "patch"], url_path="me", permission_classes=[])
    def me(self, request):
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        if request.method == "GET":
            return Response(OwnAccountSerializer(request.user).data)
        serializer = OwnAccountSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def _invite_again(self, target):
        """A new link to join, which replaces the last one."""
        membership = target.memberships.select_related("tenant").filter(tenant=self.request.tenant).first()
        if membership is None or not membership.is_invited:
            return self._just_accepted()
        # Each step only touches an invite that is still waiting, so accepting
        # at the same moment is never undone.
        waiting = Membership.objects.invited().filter(pk=membership.pk)
        last, membership.invited_at = membership.invited_at, timezone.now()
        if not waiting.filter(invited_at=last).update(invited_at=membership.invited_at):
            return self._just_accepted()
        if not send_join_email(membership):
            # The link they already have should go on working.
            waiting.filter(invited_at=membership.invited_at).update(invited_at=last)
            return self._email_failed()
        log_audit(self.request.user, "send_join_invite", target, {}, {"email": target.email})
        return Response({"detail": f"Invite sent to {target.email}."})

    @staticmethod
    def _just_accepted():
        return Response(
            {"detail": "They've just accepted, so they're in this gym now. Reload the page to see them."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @staticmethod
    def _email_failed():
        return Response(
            {"detail": "The email couldn't be sent. Try again in a few minutes. If it keeps failing, contact FitOps."},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    @action(detail=True, methods=["post"], url_path="send-password-reset")
    def send_password_reset(self, request, pk=None):
        """Owner/admin emails a password-reset link to a user in their gym.

        Scoped by get_queryset (membership in request.tenant), so an admin can
        only reset users that belong to their gym. The link is the same
        single-use token flow the user would get from "forgot password" — the
        admin never sees or sets the password.
        """
        target = self.get_object()
        if target.invited_here:
            return self._invite_again(target)
        if not target.is_active:
            return Response(
                {"detail": "Their login is turned off. Turn it back on first."}, status=status.HTTP_400_BAD_REQUEST
            )
        if not send_password_reset_email(target):
            return self._email_failed()
        log_audit(request.user, "send_password_reset", target, {}, {"email": target.email})
        return Response({"detail": f"Password reset link sent to {target.email}."})

    @action(detail=False, methods=["post"], url_path="change-password", permission_classes=[])
    def change_password(self, request):
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            # Read again under a lock: they may have just chosen a new password
            # from an emailed link, and the old one mustn't overwrite it.
            user = User.objects.select_for_update().get(pk=request.user.pk)
            if not user.check_password(serializer.validated_data["old_password"]):
                raise ValidationError({"old_password": ["Old password is incorrect."]})
            user.set_password(serializer.validated_data["new_password"])
            user.save(update_fields=["password"])
        return Response({"detail": "Password updated."})
