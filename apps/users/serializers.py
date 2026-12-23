from rest_framework import serializers

from .models import User


class UserSerializer(serializers.ModelSerializer):
    # The gyms this user belongs to. `role` above reflects the active gym
    # (synced from the token); this lists every gym so the UI can offer a
    # gym switcher.
    gyms = serializers.SerializerMethodField()

    def get_gyms(self, obj):
        return [
            {
                "tenant_id": m.tenant_id,
                "slug": m.tenant.slug,
                "name": m.tenant.name,
                "role": m.role,
            }
            for m in obj.memberships.filter(is_active=True).select_related("tenant")
        ]

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "role",
            "is_active",
            "date_joined",
            "gyms",
        ]
        read_only_fields = ["id", "date_joined", "gyms"]
        # validate_email says what to do instead.
        extra_kwargs = {"email": {"validators": []}}

    def validate_email(self, value):
        user = User.objects.filter(email__iexact=value).first()
        if user and user.membership_for(self.context["request"].tenant):
            raise serializers.ValidationError("This person is already in this gym.")
        if user:
            raise serializers.ValidationError("This person already has a login. Add them on the Staff page instead.")
        return value

    def create(self, validated_data):
        # They choose their own password from the link they are emailed.
        user = User(**validated_data)
        user.set_unusable_password()
        user.save()
        return user


class _FixedFieldsMixin:
    """Refuses a change to anything read-only, instead of quietly ignoring it."""

    refusal = ""

    def validate(self, attrs):
        # Only fields a login really has: extra keys are harmless.
        refused = (set(self.initial_data) & {"password", *UserSerializer.Meta.fields}) - {
            name for name, field in self.fields.items() if not field.read_only
        }
        if refused:
            raise serializers.ValidationError({"detail": self.refusal})
        return super().validate(attrs)


class _RoleAtThisGymMixin:
    """Shows someone's role at this gym. User.role is their home gym's. Needs
    the queryset from UserViewSet."""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["role"] = instance.role_here
        return data


class GymUserSerializer(_FixedFieldsMixin, _RoleAtThisGymMixin, serializers.ModelSerializer):
    """Someone in the gym, as its admins see and change them.

    A person has one login for every gym they belong to, so a gym decides what
    they do there but never who can sign in as them: not the password, nor the
    email address a password reset goes to.
    """

    refusal = "Only the person themselves can change their password, email address or name."

    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "role", "is_active", "date_joined"]
        read_only_fields = ["id", "email", "first_name", "last_name", "date_joined"]

    def validate_is_active(self, value):
        user, request = self.instance, self.context["request"]
        if value == user.is_active:
            return value
        if user.pk == request.user.pk:
            raise serializers.ValidationError("You can't turn off your own login.")
        if user.is_used_outside(request.tenant):
            raise serializers.ValidationError(
                "This person also belongs to another gym, so their login can't be turned on until that gym removes them."
                if value
                else "This person also belongs to another gym, so their login can't be turned off here. "
                "Remove them from this gym instead."
            )
        return value

    def update(self, instance, validated_data):
        # The view gives the role to the membership, not to the login.
        validated_data.pop("role", None)
        return super().update(instance, validated_data)


class OwnAccountSerializer(_FixedFieldsMixin, UserSerializer):
    """The signed-in person's own account. Passwords have their own endpoint,
    which asks for the old one; roles are for a gym's admins."""

    refusal = "Only your name can be changed here."

    class Meta(UserSerializer.Meta):
        read_only_fields = ["id", "email", "role", "is_active", "date_joined", "gyms"]

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        # Only these: signing in put the current gym and role on the user in
        # memory, and saving those would change their home gym.
        instance.save(update_fields=list(validated_data))
        return instance


class UserListSerializer(_RoleAtThisGymMixin, serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "role", "is_active", "date_joined"]
        read_only_fields = fields


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True)
    new_password = serializers.CharField(required=True, min_length=8)

    def validate_old_password(self, value):
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Old password is incorrect.")
        return value
