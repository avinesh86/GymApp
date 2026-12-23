from django.db import transaction
from django.db.models import OuterRef, Subquery
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from apps.core.audit import log_audit
from apps.core.permissions import IsAdmin

from .constants import UserRole
from .emails import send_invite_email, send_password_reset_email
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
                memberships__tenant=self.request.tenant,
                memberships__is_active=True,
            )
            .distinct()
            .annotate(
                role_here=Subquery(
                    Membership.objects.filter(user=OuterRef("pk"), tenant=self.request.tenant).values("role")[:1]
                )
            )
            .order_by("email")
        )

    def _check_may_decide(self, *roles):
        if not UserRole.may_decide(self.request.user.role, *roles):
            raise PermissionDenied("Only an owner or gym manager can do that for an owner or gym manager.")

    def create(self, request, *args, **kwargs):
        former = self._removed_from_this_gym(request.data.get("email"))
        if former:
            return self._put_back(former, request.data.get("role"))
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        invite_sent = send_invite_email(serializer.instance)
        return Response({**serializer.data, "invite_sent": invite_sent}, status=status.HTTP_201_CREATED)

    def _removed_from_this_gym(self, email):
        return Membership.objects.filter(
            tenant=self.request.tenant, is_active=False, user__email__iexact=str(email or "").strip()
        ).select_related("user").first()

    def _put_back(self, membership, role):
        """Inviting someone this gym removed undoes the removal. They keep
        their own name and password. If they never chose one, they are emailed
        a new link."""
        from apps.staff.models import StaffProfile
        from apps.staff.services import provision_staff_for_user

        if role not in dict(UserRole.CHOICES):
            raise ValidationError({"role": ["Choose a role."]})
        self._check_may_decide(role)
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
        user = self.get_queryset().get(pk=user.pk)
        data = {**GymUserSerializer(user, context=self.get_serializer_context()).data, "restored": True}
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
        instance.memberships.filter(tenant=request.tenant).update(is_active=False)
        if not instance.is_used_outside(request.tenant):
            instance.is_active = False
            instance.save(update_fields=["is_active"])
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

    @action(detail=True, methods=["post"], url_path="send-password-reset")
    def send_password_reset(self, request, pk=None):
        """Owner/admin emails a password-reset link to a user in their gym.

        Scoped by get_queryset (membership in request.tenant), so an admin can
        only reset users that belong to their gym. The link is the same
        single-use token flow the user would get from "forgot password" — the
        admin never sees or sets the password.
        """
        target = self.get_object()
        if not target.is_active:
            return Response(
                {"detail": "Their login is turned off. Turn it back on first."}, status=status.HTTP_400_BAD_REQUEST
            )
        if not send_password_reset_email(target):
            return Response(
                {"detail": "The email couldn't be sent. Check your email settings, or try again later."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        log_audit(request.user, "send_password_reset", target, {}, {"email": target.email})
        return Response({"detail": f"Password reset link sent to {target.email}."})

    @action(detail=False, methods=["post"], url_path="change-password", permission_classes=[])
    def change_password(self, request):
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password"])
        return Response({"detail": "Password updated."})
