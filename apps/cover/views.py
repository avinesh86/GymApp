import logging

from django.db.models import Case, When
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet, ReadOnlyModelViewSet

logger = logging.getLogger(__name__)

from apps.core.mixins import TenantScopedMixin
from apps.core.permissions import IsGymManager, IsInstructorOrAbove, IsTeamLeader
from apps.staff.models import StaffProfile
from apps.timetable.models import TimetableEvent

from .models import Absence, CoverOffer, CoverRequest
from .serializers import (
    MANAGER_ROLES,
    AbsenceSerializer,
    AcceptCodeSerializer,
    CoverOfferSerializer,
    CoverRequestSerializer,
)
from .services import (
    OfferUnavailable,
    accept_cover_offer,
    approve_cover_request,
    cancel_cover_request,
    create_cover_request,
    deny_cover_request,
    dispatch_cover_offers,
    find_offer,
    get_cover_candidates,
    initial_status_for_tenant,
    submit_cover_request,
)
from .state import ACTIVE_STATUSES, UNFILLED_STATUSES


class AbsenceViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = AbsenceSerializer
    permission_classes = [IsTeamLeader]

    def get_queryset(self):
        return (
            Absence.objects.filter(tenant=self.request.tenant, is_deleted=False)
            .select_related("staff")
            .order_by("-reported_at")
        )


class CoverRequestViewSet(TenantScopedMixin, ModelViewSet):
    serializer_class = CoverRequestSerializer
    # Instructors may raise their own; managers manage everything. Object-level
    # ownership for instructors is enforced in perform_create.
    permission_classes = [IsInstructorOrAbove]
    filterset_fields = ["status", "urgency", "timetable_event"]
    # No PUT or PATCH: requests change through the actions below. A plain edit
    # let anyone set the bonus, which is now paid, or point it at another class.
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        return (
            CoverRequest.objects.filter(tenant=self.request.tenant, is_deleted=False)
            .select_related(
                "timetable_event__class_type", "timetable_event__instructor",
                "timetable_event__original_instructor", "absence__staff",
            )
            .prefetch_related("offers__staff")
            .order_by("-created_at")
        )

    def get_permissions(self):
        # Raising a request is open to instructors; clearing one off the board
        # is not — that is a manager's call.
        if getattr(self, "action", None) == "destroy":
            return [IsGymManager()]
        return super().get_permissions()

    def destroy(self, request, *args, **kwargs):
        """Remove a resolved request from the board. Soft delete, so the
        history behind reliability scores and invoicing is preserved."""
        instance = self.get_object()
        if instance.status in ACTIVE_STATUSES:
            return Response(
                {
                    "detail": (
                        "This request is still live. Cancel it first, "
                        "then it can be removed from the board."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)

    @staticmethod
    def _already_settled():
        return Response(
            {"detail": "Someone else has just dealt with this request."}, status=status.HTTP_400_BAD_REQUEST
        )

    def _user_is_manager(self) -> bool:
        return self.request.user.role in MANAGER_ROLES

    def perform_create(self, serializer):
        event = serializer.validated_data["timetable_event"]
        absence = serializer.validated_data.get("absence")

        # Instructors may only request cover for a class they are assigned to.
        if not self._user_is_manager():
            own_staff_ids = set(
                StaffProfile.objects.filter(
                    user=self.request.user, tenant=self.request.tenant, is_deleted=False
                ).values_list("pk", flat=True)
            )
            if event.instructor_id not in own_staff_ids:
                raise PermissionDenied("You can only request cover for your own classes.")
            if absence and absence.staff_id not in own_staff_ids:
                raise PermissionDenied("That absence isn't yours.")
            # A repeat would send the same people a second offer, without any
            # bonus the manager put on the first.
            if CoverRequest.objects.filter(
                tenant=self.request.tenant, timetable_event=event, is_deleted=False, status__in=ACTIVE_STATUSES
            ).exists():
                raise ParseError("Cover has already been requested for this class.")

        try:
            cover_request = create_cover_request(
                timetable_event=event,
                absence=absence,
                created_by=self.request.user,
                requested_by=self.request.user,
                urgency=self.request.data.get("urgency"),
                # What cover pays is the manager's decision.
                bonus_amount=serializer.validated_data.get("bonus_amount", 0) if self._user_is_manager() else 0,
                notes=self.request.data.get("notes") or "",
                initial_status=initial_status_for_tenant(self.request.tenant),
            )
        except ValueError as exc:
            raise ParseError(str(exc)) from exc
        serializer.instance = cover_request

        try:
            submit_cover_request(cover_request, actor=self.request.user)
        except Exception:
            logger.exception("perform_create: submit failed for cover request %s", cover_request.pk)

    @action(detail=True, methods=["get"], url_path="candidates", permission_classes=[IsTeamLeader])
    def candidates(self, request, pk=None):
        """Tiered, ranked eligible instructors for the manager review screen."""
        cover_request = self.get_object()
        tiers = get_cover_candidates(cover_request)
        offered_ids = set(
            CoverOffer.objects.filter(cover_request=cover_request).values_list("staff_id", flat=True)
        )
        data = {
            str(tier): [
                {
                    "staff_id": s.pk,
                    "name": s.name,
                    "priority_tier": getattr(s, "priority_tier", 1) or 1,
                    "already_offered": s.pk in offered_ids,
                }
                for s in staff_list
            ]
            for tier, staff_list in tiers.items()
        }
        return Response(data)

    @action(detail=True, methods=["post"], url_path="approve", permission_classes=[IsGymManager])
    def approve(self, request, pk=None):
        cover_request = self.get_object()
        if cover_request.status != CoverRequest.Status.PENDING_APPROVAL:
            return Response(
                {"detail": "Only requests pending approval can be approved."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            approve_cover_request(cover_request, actor=request.user)
        except ValueError:
            return self._already_settled()
        return Response(self.get_serializer(cover_request).data)

    @action(detail=True, methods=["post"], url_path="deny", permission_classes=[IsGymManager])
    def deny(self, request, pk=None):
        cover_request = self.get_object()
        if cover_request.status != CoverRequest.Status.PENDING_APPROVAL:
            return Response(
                {"detail": "Only requests pending approval can be denied."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        reason = (request.data.get("reason") or "").strip()
        try:
            deny_cover_request(cover_request, actor=request.user, reason=reason)
        except ValueError:
            return self._already_settled()
        return Response(self.get_serializer(cover_request).data)

    @action(detail=True, methods=["post"], url_path="cancel", permission_classes=[IsGymManager])
    def cancel(self, request, pk=None):
        """Cancel an open/offered/critical request. Requires a reason."""
        cover_request = self.get_object()

        if cover_request.status in (CoverRequest.Status.ACCEPTED, CoverRequest.Status.CANCELLED):
            return Response(
                {"detail": "Cannot cancel a request that is already accepted or cancelled."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = (request.data.get("cancellation_reason") or "").strip()
        if not reason:
            return Response(
                {"detail": "A cancellation reason is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            cancel_cover_request(cover_request, request.user, reason)
        except ValueError:
            # Already closed some other way: expired, or accepted a moment ago.
            return Response(
                {"detail": "This request is already closed, so it can't be cancelled."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        logger.info("Cover request %s cancelled by %s: %s", cover_request.pk, request.user.pk, reason)
        return Response(self.get_serializer(cover_request).data)

    @action(detail=True, methods=["post"], url_path="accept", permission_classes=[IsTeamLeader])
    def accept(self, request, pk=None):
        """Accept one of this request's offers on the instructor's behalf.

        The board needs this because a manager often hears back by text or in
        person rather than through the emailed link, and had no way to record
        it — the only accept paths were the instructor's own button and the
        accept code.
        """
        cover_request = self.get_object()

        offer_id = request.data.get("offer_id")
        if not offer_id:
            return Response(
                {"detail": "offer_id is required."}, status=status.HTTP_400_BAD_REQUEST
            )

        # Scoped to this request, so an offer id from another one cannot be
        # accepted by passing it here.
        offer = CoverOffer.objects.filter(
            pk=offer_id, cover_request=cover_request, is_deleted=False
        ).first()
        if offer is None:
            return Response(
                {"detail": "That offer does not belong to this cover request."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            accept_cover_offer(
                offer,
                accepted_by=request.user,
                ip_address=request.META.get("REMOTE_ADDR"),
                allow_ended=True,
                include_bonus=request.data.get("include_cover_bonus") is True,
            )
        except ValueError as exc:
            # Raised when the offer is no longer pending — usually because
            # someone else accepted first.
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)

        cover_request.refresh_from_db()
        return Response(self.get_serializer(cover_request).data)

    @action(detail=True, methods=["post"], url_path="send-offers", permission_classes=[IsTeamLeader])
    def send_offers(self, request, pk=None):
        """Manual dispatch: optionally to a chosen set of staff (manual select)."""
        cover_request = self.get_object()
        staff_ids = request.data.get("staff_ids")
        tier = int(request.data.get("tier", 1))
        try:
            offers = dispatch_cover_offers(
                cover_request, created_by=request.user, staff_ids=staff_ids, tier=tier
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"offers_sent": len(offers)}, status=status.HTTP_200_OK)


class CoverOfferViewSet(TenantScopedMixin, ReadOnlyModelViewSet):
    # Read-only: offers are made, accepted and closed through the services. A
    # plain edit could hand one to somebody else.
    serializer_class = CoverOfferSerializer
    permission_classes = [IsTeamLeader]
    filterset_fields = ["status", "cover_request"]

    def get_permissions(self):
        action = getattr(self, "action", None)
        if action == "accept_by_code":
            return []  # public — the accept_code is its own auth token
        if action == "accept_mine":
            return [IsInstructorOrAbove()]  # instructors accept their own offers
        return [IsTeamLeader()]

    def get_queryset(self):
        return (
            CoverOffer.objects.filter(tenant=self.request.tenant, is_deleted=False)
            .select_related("staff", "cover_request__timetable_event")
            .order_by("-offered_at")
        )

    @action(detail=False, methods=["post"], url_path="accept-mine", permission_classes=[IsInstructorOrAbove])
    def accept_mine(self, request):
        """Authenticated instructor accepts their own pending offer for an event
        (powers the 'Accept Cover' button on My Calendar)."""
        event_id = request.data.get("event")
        own_staff_ids = list(
            StaffProfile.objects.filter(
                user=request.user, tenant=request.tenant, is_deleted=False
            ).values_list("pk", flat=True)
        )
        offer = (
            CoverOffer.objects.filter(
                cover_request__tenant=request.tenant,
                cover_request__timetable_event_id=event_id,
                staff_id__in=own_staff_ids,
                status=CoverOffer.Status.PENDING,
                is_deleted=False,
            )
            .select_related("cover_request__timetable_event")
            # Requests cancelled before offers were closed with them can still
            # have one waiting; a request that is still open comes first.
            .order_by(
                Case(When(cover_request__status__in=UNFILLED_STATUSES, then=0), default=1), "-pk"
            )
            .first()
        )
        if offer is None:
            return Response(
                {"detail": "No pending cover offer for you on this class."},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            accept_cover_offer(offer, accepted_by=request.user, ip_address=request.META.get("REMOTE_ADDR"))
        except OfferUnavailable as exc:
            return Response(
                {"detail": str(exc), "reason": exc.reason}, status=status.HTTP_409_CONFLICT
            )
        return Response({"detail": "Cover accepted successfully."})

    @action(detail=False, methods=["post"], url_path="accept-by-code", permission_classes=[])
    def accept_by_code(self, request):
        """Public endpoint — the accept_code acts as its own auth token."""
        serializer = AcceptCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        code = serializer.validated_data["accept_code"].upper()

        offer = find_offer(code)
        if offer is None:
            return Response({"detail": "Invalid or expired accept code."}, status=404)

        ip_address = request.META.get("REMOTE_ADDR")
        accepted_by = request.user if request.user.is_authenticated else None
        try:
            accept_cover_offer(offer, accepted_by=accepted_by, ip_address=ip_address)
        except OfferUnavailable as exc:
            return Response({"detail": str(exc), "reason": exc.reason}, status=404)
        return Response({"detail": "Cover accepted successfully."})
