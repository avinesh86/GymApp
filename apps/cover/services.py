import logging

from django.db import transaction
from django.db.models import Case, Exists, OuterRef, Q, Subquery, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.core.audit import log_audit
from apps.core.timezones import to_tenant_local
from apps.staff.models import StaffAvailability, StaffClassTypeCapability, StaffProfile
from apps.timetable.models import TimetableEvent
from apps.timetable.services import assign_instructor, lock_event, status_once_staffed
from apps.users.models import UserRole

from . import notifications
from .models import Absence, CoverOffer, CoverRequest, CoverResponse
from .state import UNFILLED_STATUSES, UNSETTLED_STATUSES, transition, urgency_for_hours

logger = logging.getLogger(__name__)

S = CoverRequest.Status


def _tenant_settings(tenant):
    return getattr(tenant, "settings", None)


def _critical_threshold(tenant) -> int:
    settings = _tenant_settings(tenant)
    return getattr(settings, "cover_critical_threshold_hours", 4) or 4


def _auto_dispatch_enabled(tenant) -> bool:
    settings = _tenant_settings(tenant)
    # Default to True so gyms without explicit settings keep auto-dispatch.
    return getattr(settings, "cover_auto_dispatch", True)


def _absent_staff_id(cover_request: CoverRequest):
    """The instructor being covered — from the linked Absence, or (when none)
    the event's current instructor, or whoever a manager took off it. They are
    never offered their own cover."""
    if cover_request.absence:
        return cover_request.absence.staff_id
    event = cover_request.timetable_event
    return event.instructor_id or event.original_instructor_id


def create_cover_request(
    timetable_event: TimetableEvent,
    absence: Absence | None,
    created_by,
    urgency: str | None = None,
    bonus_amount=0,
    requested_by=None,
    initial_status: str = S.OPEN,
    notes: str = "",
) -> CoverRequest:
    """Creates a cover request for an event and flags the event as needing cover.

    `urgency` is auto-computed from the time remaining before the class when not
    supplied. `initial_status` lets the caller open immediately (default) or hold
    for approval (PENDING_APPROVAL). `requested_by` is the instructor for
    self-service requests, otherwise the acting manager. Raises ValueError for a
    cancelled class, which this would bring back.
    """
    with transaction.atomic():
        lock_event(timetable_event)
        if timetable_event.is_deleted or timetable_event.status == TimetableEvent.Status.CANCELLED:
            raise ValueError("This class has been cancelled, so it doesn't need cover.")
        if urgency is None:
            urgency = urgency_for_hours(
                (timetable_event.start_datetime - timezone.now()).total_seconds() / 3600.0,
                _critical_threshold(timetable_event.tenant),
            )

        cover_request = CoverRequest.objects.create(
            tenant=timetable_event.tenant,
            timetable_event=timetable_event,
            absence=absence,
            status=initial_status,
            urgency=urgency,
            bonus_amount=bonus_amount or 0,
            notes=(notes or "").strip(),
            requested_by=requested_by or created_by,
            created_by=created_by,
            updated_by=created_by,
        )

        timetable_event.status = TimetableEvent.Status.NEEDS_COVER
        timetable_event.save(update_fields=["status", "updated_at"])

    log_audit(created_by, "create_cover_request", cover_request)
    return cover_request


def initial_status_for_tenant(tenant) -> str:
    """OPEN when auto-dispatch is on, otherwise PENDING_APPROVAL (manager-gated)."""
    return S.OPEN if _auto_dispatch_enabled(tenant) else S.PENDING_APPROVAL


def submit_cover_request(cover_request: CoverRequest, actor) -> CoverRequest:
    """Act on a freshly created request based on the status the caller chose.

    OPEN (auto-dispatch) → send Tier-1 offers. PENDING_APPROVAL (manager-gated)
    → notify managers. Always confirms to the requester.
    """
    notifications.notify_request_submitted(cover_request)

    if cover_request.status == S.OPEN:
        send_cover_offers(cover_request, created_by=actor, tier=1)
    elif cover_request.status == S.PENDING_APPROVAL:
        notifications.notify_managers_pending_approval(cover_request)
    return cover_request


def lock_request(cover_request: CoverRequest) -> TimetableEvent:
    """Hold a request and its class for this transaction, and catch the request
    up with its latest state: it may have been settled since it was loaded.

    The class is always locked first, here and everywhere else that settles
    cover, so two of them can't wait on each other. Returns the class.
    """
    event = TimetableEvent.objects.select_for_update().get(pk=cover_request.timetable_event_id)
    CoverRequest.objects.select_for_update().get(pk=cover_request.pk)
    cover_request.refresh_from_db()
    cover_request.timetable_event = event
    return event


def approve_cover_request(cover_request: CoverRequest, actor) -> CoverRequest:
    """Manager approves a pending request → open it and dispatch Tier-1 offers."""
    with transaction.atomic():
        lock_request(cover_request)
        transition(
            cover_request,
            S.OPEN,
            actor,
            extra_fields={"approved_by": actor, "approved_at": timezone.now()},
        )
    send_cover_offers(cover_request, created_by=actor, tier=1)
    return cover_request


def is_already_covered(cover_request: CoverRequest) -> bool:
    """Whether another request for the class was accepted since this one was
    raised, which answered this one too (see teacher_unconfirmed)."""
    return CoverRequest.objects.filter(
        Q(pk__gt=cover_request.pk) | Q(accepted_at__gt=cover_request.created_at),
        tenant=cover_request.tenant_id,
        timetable_event=cover_request.timetable_event_id,
        status=S.ACCEPTED,
    ).exists()


def deny_cover_request(cover_request: CoverRequest, actor, reason: str = "") -> CoverRequest:
    """Manager denies a pending request. The class is left without an instructor
    until a manager assigns one or someone covers it: the original has said they
    can't teach it, so they are only on it, and paid for it, if they are put back.
    A repeat of a request that was already covered changes nothing on the class."""
    with transaction.atomic():
        event = lock_request(cover_request)
        already_covered = is_already_covered(cover_request)
        taken_off = None if already_covered else event.instructor
        transition(
            cover_request,
            S.DENIED,
            actor,
            extra_fields={"cancellation_reason": reason or "", "taken_off": taken_off},
        )
        if event.status != TimetableEvent.Status.CANCELLED and not already_covered:
            assign_instructor(event, None, actor)
            if _unsettled_requests(event):
                event.status = TimetableEvent.Status.NEEDS_COVER
                event.save(update_fields=["status", "updated_at"])

    if taken_off:
        notifications.notify_request_denied(cover_request, taken_off)
    return cover_request


def _get_time_band(hour: int) -> str:
    """Maps an hour (0-23) to a time band name."""
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 14:
        return "lunch"
    if 14 <= hour < 18:
        return "afternoon"
    return "evening"


# The staff roles that teach classes, and so can cover one.
TEACHING_ROLES = ("instructor", "team_leader")


def who_could_have_taught(tenant):
    """Everyone who could be put down as having taught a finished class. Wider
    than who is offered cover: managers fill in, and people leave afterwards."""
    return (
        StaffProfile.objects.filter(tenant=tenant, is_deleted=False)
        .exclude(role__in=("payroll", "class_count_admin"))
        .order_by("name")
    )


def is_eligible_for_cover(instructor: StaffProfile, event: TimetableEvent, absent_staff_id=None) -> bool:
    """Hard eligibility gate (doc: qualification + role + active + not the absentee).

    Qualification is required here — unlike scoring, an instructor who cannot
    teach the class type is never offered the cover.
    """
    if instructor.status != StaffProfile.Status.ACTIVE:
        return False
    if instructor.role not in TEACHING_ROLES:
        return False
    if absent_staff_id and instructor.pk == absent_staff_id:
        return False
    return StaffClassTypeCapability.objects.filter(
        staff=instructor,
        class_type=event.class_type,
        is_active=True,
        is_deleted=False,
    ).exists()


def score_instructor_for_cover(instructor: StaffProfile, event: TimetableEvent, absent_staff_id=None) -> int | None:
    """
    Scores an instructor for ranking within the eligible set. Returns None if
    hard-disqualified (inactive / wrong role / the absentee). Lacking the class
    capability is penalised here but eligibility is enforced separately by
    is_eligible_for_cover (the doc's qualification gate).
    """
    if instructor.status != StaffProfile.Status.ACTIVE:
        return None
    if instructor.role not in TEACHING_ROLES:
        return None
    if absent_staff_id and instructor.pk == absent_staff_id:
        return None

    # Availability is entered as the gym's own days and times, so the class
    # has to be read the same way — in UTC a 9am Monday class in Auckland is
    # 8pm Sunday and matched nobody's Monday morning.
    local_start = to_tenant_local(event.start_datetime, event.tenant)
    event_day = local_start.weekday()
    event_time = local_start.time()

    score = 0

    capable = StaffClassTypeCapability.objects.filter(
        staff=instructor,
        class_type=event.class_type,
        is_active=True,
        is_deleted=False,
    ).exists()
    if not capable:
        score -= 20

    availability = StaffAvailability.objects.filter(
        staff=instructor,
        day_of_week=event_day,
        is_available=True,
        start_time__lte=event_time,
        end_time__gte=event_time,
        is_deleted=False,
    )
    if event.site:
        availability = availability.filter(site=event.site) | StaffAvailability.objects.filter(
            staff=instructor,
            day_of_week=event_day,
            is_available=True,
            start_time__lte=event_time,
            end_time__gte=event_time,
            site__isnull=True,
            is_deleted=False,
        )
    if availability.exists():
        score += 30

    tier = getattr(instructor, "priority_tier", 1) or 1
    score += (4 - tier) * 20

    cover_reliability = float(getattr(instructor, "cover_reliability_score", instructor.reliability_score) or 0)
    score += int((cover_reliability / 100) * 30)

    return score


def build_tiered_offer_list(all_staff: list, event: TimetableEvent, absent_staff_id=None) -> dict:
    """
    Returns eligible instructors grouped by priority tier, ranked by score within
    each tier. Only instructors that pass the hard eligibility gate are included.
    """
    scored = []
    for instructor in all_staff:
        if not is_eligible_for_cover(instructor, event, absent_staff_id):
            continue
        s = score_instructor_for_cover(instructor, event, absent_staff_id)
        if s is not None:
            scored.append((instructor, s))

    scored.sort(key=lambda x: x[1], reverse=True)

    tiers: dict[int, list] = {1: [], 2: [], 3: []}
    for instructor, _score in scored:
        tier = getattr(instructor, "priority_tier", 1) or 1
        tiers.setdefault(tier, []).append(instructor)
    return tiers


def _all_active_staff(tenant) -> list:
    return list(
        StaffProfile.objects.filter(
            tenant=tenant,
            status=StaffProfile.Status.ACTIVE,
            is_deleted=False,
        ).prefetch_related("capabilities", "availability")
    )


def _staff_to_ask(cover_request: CoverRequest) -> list:
    """Active staff, less anyone a denied request already took off this class."""
    taken_off = set(
        CoverRequest.objects.filter(
            tenant=cover_request.tenant_id, timetable_event=cover_request.timetable_event_id, taken_off__isnull=False
        ).values_list("taken_off", flat=True)
    )
    return [s for s in _all_active_staff(cover_request.tenant) if s.pk not in taken_off]


def find_eligible_instructors(cover_request: CoverRequest) -> list:
    """All eligible instructors for the request's event (qualification + role)."""
    event = cover_request.timetable_event
    absent_staff_id = _absent_staff_id(cover_request)
    return [
        i for i in _staff_to_ask(cover_request)
        if is_eligible_for_cover(i, event, absent_staff_id)
    ]


def get_cover_candidates(cover_request: CoverRequest) -> dict:
    """Tiered, ranked candidate list for the manager review screen."""
    event = cover_request.timetable_event
    absent_staff_id = _absent_staff_id(cover_request)
    return build_tiered_offer_list(_staff_to_ask(cover_request), event, absent_staff_id)


def _create_offers(cover_request: CoverRequest, instructors: list, created_by) -> list:
    """Create PENDING offers for instructors not already offered; flip to OFFERED.

    Sends none when the request was accepted, cancelled or closed meanwhile.
    """
    with transaction.atomic():
        lock_request(cover_request)
        if cover_request.status not in UNFILLED_STATUSES:
            return []
        already_offered_ids = set(
            CoverOffer.objects.filter(cover_request=cover_request).values_list("staff_id", flat=True)
        )
        offers = []
        for instructor in instructors:
            if instructor.pk in already_offered_ids:
                continue
            offers.append(
                CoverOffer.objects.create(
                    cover_request=cover_request,
                    staff=instructor,
                    tenant=cover_request.tenant,
                    status=CoverOffer.Status.PENDING,
                    created_by=created_by,
                    updated_by=created_by,
                )
            )

        if offers and cover_request.status != S.OFFERED:
            # OPEN/CRITICAL → OFFERED (CRITICAL stays critical-urgency but is dispatchable).
            transition(cover_request, S.OFFERED, created_by)

    try:
        from apps.cover.tasks import notify_cover_offers
        for offer in offers:
            notify_cover_offers.delay(offer.pk)
    except Exception:
        logger.exception("Failed to enqueue cover offer notifications")

    log_audit(created_by, "send_cover_offers", cover_request, after_data={"offer_count": len(offers)})
    return offers


def send_cover_offers(cover_request: CoverRequest, created_by, tier: int = 1) -> list:
    """Create offers for the given tier's eligible instructors and notify them."""
    event = cover_request.timetable_event
    absent_staff_id = _absent_staff_id(cover_request)
    tiers = build_tiered_offer_list(_staff_to_ask(cover_request), event, absent_staff_id)
    target = tiers.get(tier, [])
    if not target:
        logger.warning("No tier-%d instructors for cover request %s.", tier, cover_request.pk)
        return []
    return _create_offers(cover_request, target, created_by)


def dispatch_cover_offers(cover_request: CoverRequest, created_by, staff_ids: list | None = None, tier: int = 1) -> list:
    """Manual dispatch: offer to a manager-chosen set of staff, or fall back to a tier."""
    if cover_request.status not in UNFILLED_STATUSES:
        raise ValueError("Offers can only be sent while a request is open.")
    if staff_ids:
        event = cover_request.timetable_event
        absent_staff_id = _absent_staff_id(cover_request)
        chosen = [
            i for i in _staff_to_ask(cover_request)
            if i.pk in set(staff_ids) and is_eligible_for_cover(i, event, absent_staff_id)
        ]
        return _create_offers(cover_request, chosen, created_by)
    return send_cover_offers(cover_request, created_by, tier=tier)


def withdraw_pending_offers(staff: StaffProfile, actor) -> int:
    """Close every offer still waiting on a staff member who is no longer active.

    Without this an instructor made inactive kept a live offer — still listed
    on the request, still reminded hourly, and still able to accept the class.
    Returns how many offers were withdrawn.
    """
    pending = CoverOffer.objects.filter(
        staff=staff, status=CoverOffer.Status.PENDING, is_deleted=False
    )
    return pending.update(
        status=CoverOffer.Status.EXPIRED,
        responded_at=timezone.now(),
        updated_by=actor,
    )


def escalate_cover_request(cover_request_id: int, next_tier: int):
    """Dispatch the next tier, or notify admins when all tiers are exhausted."""
    try:
        cover_request = CoverRequest.objects.select_related(
            "timetable_event__class_type", "absence"
        ).get(pk=cover_request_id)
    except CoverRequest.DoesNotExist:
        return

    if cover_request.status in (S.ACCEPTED, S.CANCELLED, S.DENIED, S.EXPIRED):
        return

    if next_tier <= 3:
        from apps.users.models import User
        system_user = User.objects.filter(tenant=cover_request.tenant, role="admin").first()
        offers = send_cover_offers(cover_request, created_by=system_user, tier=next_tier)
        if not offers:
            # Nobody left in this tier — keep climbing.
            escalate_cover_request(cover_request_id, next_tier + 1)
    else:
        notifications.notify_admins_unfilled(cover_request)


class OfferUnavailable(ValueError):
    """The offer can't be accepted any more. `reason` is for the caller to act
    on; the message is written for the person who tried."""

    MESSAGES = {
        "already_accepted": "This cover has already been accepted.",
        "yours": "You're already down to teach this class.",
        "filled": "Someone else is already covering this class.",
        "expired": "This cover offer has expired.",
        "cancelled": "Cover is no longer needed for this class.",
        "ended": "This class has already finished. Ask your manager to record who taught it.",
    }

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(self.MESSAGES[reason])


def _why_unavailable(offer: CoverOffer, *, allow_ended: bool) -> str | None:
    """Why this offer can't be accepted, or None when it still can.

    Reads the request and the class as well as the offer: an offer whose
    request or class was cancelled must stay closed even if it was never
    marked expired itself.
    """
    request = offer.cover_request
    event = request.timetable_event
    # First, so nobody turns up to a class that isn't on.
    if event.is_deleted or event.status == TimetableEvent.Status.CANCELLED:
        return "cancelled"
    teaching = event.instructor_id == offer.staff_id
    if offer.status == CoverOffer.Status.ACCEPTED:
        return "already_accepted" if teaching else "filled"
    if teaching and request.status not in UNFILLED_STATUSES:
        return "yours"
    if request.status == S.ACCEPTED:
        return "filled"
    if request.status == S.EXPIRED and not allow_ended:
        return "ended"
    if request.is_deleted or request.status not in UNFILLED_STATUSES | {S.EXPIRED}:
        return "cancelled"
    if offer.is_deleted or offer.status != CoverOffer.Status.PENDING:
        return "expired"
    if event.end_datetime <= timezone.now() and not allow_ended:
        return "ended"
    return None


def find_offer(accept_code: str, **filters) -> CoverOffer | None:
    """The offer an accept code belongs to. Codes are random but not unique, so
    one still waiting for an answer wins over an old one."""
    offers = list(
        CoverOffer.objects.select_related("cover_request__timetable_event", "staff")
        .filter(accept_code=accept_code, is_deleted=False, **filters)
        .order_by("-pk")
    )
    pending = [o for o in offers if o.status == CoverOffer.Status.PENDING]
    return (pending or offers or [None])[0]


def accept_cover_offer(
    cover_offer: CoverOffer, accepted_by, ip_address=None, *,
    allow_ended: bool = False, include_bonus: bool = False,
) -> CoverOffer:
    """
    Accepts a cover offer: assigns the cover instructor (retaining the original
    as SUB), closes the class's requests, expires sibling offers, and audits the
    response. Raises OfferUnavailable, changing nothing, when it can't be taken.

    `allow_ended` is for managers recording who covered a class that has
    finished; nobody else can add themselves to one, because it adds to their pay.
    `include_bonus` pays the cover bonus for such a class (see _bonus_decision).
    """
    from apps.invoices.services import release_class_lines

    with transaction.atomic():
        cover_request = cover_offer.cover_request
        event = lock_request(cover_request)
        cover_offer.refresh_from_db()
        cover_offer.cover_request = cover_request

        reason = _why_unavailable(cover_offer, allow_ended=allow_ended)
        if reason:
            raise OfferUnavailable(reason)

        # Retain who was originally scheduled, so the timetable can show "SUB: <name>".
        if event.original_instructor_id is None and event.instructor_id and event.instructor_id != cover_offer.staff_id:
            event.original_instructor = event.instructor
        event.instructor = cover_offer.staff
        event.status = status_once_staffed(event)
        event.save(update_fields=["instructor", "original_instructor", "status", "updated_at"])

        cover_offer.status = CoverOffer.Status.ACCEPTED
        cover_offer.responded_at = timezone.now()
        cover_offer.save(update_fields=["status", "responded_at", "updated_at"])

        transition(
            cover_request,
            S.ACCEPTED,
            accepted_by,
            extra_fields={
                "accepted_by": cover_offer.staff,
                "accepted_at": timezone.now(),
                **_bonus_decision(event, cover_offer.staff, accepted_by, include_bonus),
            },
        )
        _expire_pending_offers(cover_request)
        # The class can have been asked about twice; it only needs covering once.
        for other in _unsettled_requests(event):
            _close_request(other, accepted_by, "Covered through another request for this class.")

        CoverResponse.objects.create(cover_offer=cover_offer, action="accept", ip_address=ip_address)
        log_audit(accepted_by, "accept_cover_offer", cover_offer)

        release_class_lines(event)

    notifications.notify_cover_accepted(cover_offer)
    return cover_offer


# ─── Closing requests ─────────────────────────────────────────────────────────

def _unsettled_requests(event: TimetableEvent) -> list:
    """The class's requests that leave open who is teaching, locked for this
    transaction. Includes ones cleared off the board, which settles nothing."""
    return list(
        CoverRequest.objects.select_for_update().filter(
            tenant=event.tenant_id, timetable_event=event, status__in=UNSETTLED_STATUSES
        )
    )


def _expire_pending_offers(cover_request: CoverRequest) -> None:
    CoverOffer.objects.filter(
        cover_request=cover_request, status=CoverOffer.Status.PENDING
    ).update(status=CoverOffer.Status.EXPIRED, responded_at=timezone.now())


def _close_request(cover_request: CoverRequest, actor, reason: str) -> None:
    """Cancel a request and stop its offers, without touching the class."""
    transition(
        cover_request,
        S.CANCELLED,
        actor,
        extra_fields={
            "cancellation_reason": reason,
            "cancelled_at": timezone.now(),
            "cancelled_by": actor,
        },
    )
    _expire_pending_offers(cover_request)


def _release_upcoming_class(event: TimetableEvent) -> None:
    """Put a class that hasn't started back to how it was before cover was asked
    for, unless another request still needs an answer."""
    if (
        event.status == TimetableEvent.Status.NEEDS_COVER
        and event.start_datetime > timezone.now()
        and not _unsettled_requests(event)
    ):
        event.status = (
            TimetableEvent.Status.SCHEDULED if event.instructor_id else TimetableEvent.Status.UNFILLED
        )
        event.save(update_fields=["status", "updated_at"])


def cancel_cover_request(cover_request: CoverRequest, actor, reason: str) -> CoverRequest:
    """Cancel a request: its offers stop, and an upcoming class goes back to how
    it was before cover was asked for.

    A class that has started keeps needing cover: cancelling the request doesn't
    say who taught it, and the instructor who was away would be paid.
    """
    with transaction.atomic():
        event = lock_request(cover_request)
        if cover_request.status == S.EXPIRED:
            raise ValueError("This request has already expired.")
        nobody_confirmed = _unpaid_and_unconfirmed(event.tenant).filter(
            pk=event.pk, start_datetime__lte=timezone.now()
        ).exists()
        _close_request(cover_request, actor, reason)
        _release_upcoming_class(event)
        if nobody_confirmed and event.status != TimetableEvent.Status.NEEDS_COVER and event.instructor_id:
            # Completed by attendance before that stopped settling who taught.
            event.status = TimetableEvent.Status.NEEDS_COVER
            event.save(update_fields=["status", "updated_at"])
    return cover_request


def close_requests_for_cancelled_class(event: TimetableEvent, actor) -> None:
    for cover_request in _unsettled_requests(event):
        _close_request(cover_request, actor, "The class was cancelled.")


def _with_bonus_on_offer(classes):
    """Annotates finished classes with what a manager is told about the bonus.

    `cover_bonus_available` can be added for whoever covered: the most any
    unanswered request offers, or else what the cover accepted beforehand was
    offered, for when someone else ended up teaching. `cover_bonus_earned_by`
    is who took it on beforehand, and so is paid it without being asked.
    """
    requests = CoverRequest.objects.filter(tenant=OuterRef("tenant"), timetable_event=OuterRef("pk"))
    unanswered = requests.filter(status__in=UNSETTLED_STATUSES)
    accepted = requests.filter(status=S.ACCEPTED).order_by("-accepted_at", "-pk")
    return classes.annotate(
        cover_bonus_available=Coalesce(
            Subquery(unanswered.order_by("-bonus_amount").values("bonus_amount")[:1]),
            Subquery(accepted.values("bonus_amount")[:1]),
        ),
        cover_bonus_earned_by=Case(
            When(Exists(unanswered), then=None),
            default=Subquery(accepted.filter(accepted_at__lt=OuterRef("end_datetime")).values("accepted_by")[:1]),
        ),
    )


def cover_bonus_on_offer(event: TimetableEvent) -> dict:
    """The bonus a manager can choose to add for a class that has finished.
    None before then: whoever takes it on is simply paid what they were offered."""
    if event.end_datetime > timezone.now():
        return {"amount": 0, "earned_by": None}
    found = _with_bonus_on_offer(TimetableEvent.objects.filter(pk=event.pk)).get()
    return {"amount": found.cover_bonus_available or 0, "earned_by": found.cover_bonus_earned_by}


def _bonus_decision(event: TimetableEvent, covered_by: StaffProfile, actor, include_bonus: bool) -> dict:
    """What to record on the request about its bonus. The bonus is for taking
    the class on beforehand; once it has finished, it's only paid if a manager
    adds it. Raises ValueError for a team leader adding it to their own pay."""
    if event.end_datetime > timezone.now():
        return {}
    if include_bonus and actor.role == UserRole.TEAM_LEADER and covered_by.user_id == actor.pk:
        raise ValueError("Ask a manager to add the cover bonus, because you covered this class yourself.")
    return {"bonus_approved": include_bonus}


def settle_requests_on_assignment(
    event: TimetableEvent, instructor: StaffProfile | None, actor, *, include_bonus: bool = False
) -> None:
    """A manager named who is teaching, so the class's requests are settled.

    Called before the class is saved with `instructor`. Someone new is recorded
    as the cover, with the original kept as SUB; naming the person already on
    the class means cover wasn't needed after all. Taking the instructor off
    (None) settles nothing, but still remembers who they were.
    """
    unsettled = _unsettled_requests(event)
    if not unsettled and instructor is not None and instructor.pk != event.instructor_id:
        # Someone other than whoever took it on ended up teaching.
        accepted = _accepted_request(event)
        if accepted and cover_bonus_on_offer(event)["earned_by"] == instructor.pk:
            # Put back on after a mistake: they had earned it beforehand.
            decision = {"bonus_approved": True}
        else:
            decision = _bonus_decision(event, instructor, actor, include_bonus)
        if decision and accepted:
            transition(accepted, S.ACCEPTED, actor, extra_fields=decision)
    if not unsettled and event.status != TimetableEvent.Status.NEEDS_COVER:
        return
    # Whoever was on the class, or was until a manager took them off it.
    was_teaching = event.instructor_id or event.original_instructor_id
    if instructor is not None and instructor.pk == was_teaching:
        for cover_request in unsettled:
            _close_request(cover_request, actor, "The original instructor taught the class.")
        return
    if event.original_instructor_id is None:
        event.original_instructor_id = event.instructor_id
    if instructor is None or not unsettled:
        return
    # Asked about more than once: the request they were offered is the one being
    # answered, or failing that the latest. The others are repeats.
    offered = set(
        CoverOffer.objects.filter(cover_request__in=unsettled, staff=instructor).values_list(
            "cover_request", flat=True
        )
    )
    answered = max(unsettled, key=lambda r: (r.pk in offered, r.bonus_amount, r.pk))
    transition(
        answered,
        S.ACCEPTED,
        actor,
        extra_fields={
            "accepted_by": instructor,
            "accepted_at": timezone.now(),
            # What the manager was shown, whichever request it was on.
            "bonus_amount": max(r.bonus_amount for r in unsettled),
            **_bonus_decision(event, instructor, actor, include_bonus),
        },
    )
    _expire_pending_offers(answered)
    for cover_request in unsettled:
        if cover_request.pk != answered.pk:
            _close_request(cover_request, actor, "Covered through another request for this class.")


# ─── Who taught, and what cover pays ──────────────────────────────────────────

def teacher_unconfirmed() -> Q:
    """For filtering classes: nobody is confirmed as teaching it.

    The one rule for what is held off invoices, and for what managers are asked
    to settle, so a class is always in exactly one of the two.
    """
    requests = CoverRequest.objects.filter(tenant=OuterRef("tenant"), timetable_event=OuterRef("pk"))
    # One accepted since a request was raised answers it too.
    accepted_since = CoverRequest.objects.filter(
        tenant=OuterRef("tenant"),
        timetable_event=OuterRef("timetable_event"),
        status=S.ACCEPTED,
    ).filter(Q(pk__gt=OuterRef("pk")) | Q(accepted_at__gt=OuterRef("created_at")))
    return (
        Q(instructor__isnull=True)
        | Q(status=TimetableEvent.Status.NEEDS_COVER)
        | Q(Exists(requests.filter(~Exists(accepted_since), status__in=UNSETTLED_STATUSES)))
    )


def _unpaid_and_unconfirmed(tenant):
    """Leaves out classes approved for payment before this rule came in."""
    from apps.invoices.services import approved_for_payment

    return (
        TimetableEvent.objects.filter(teacher_unconfirmed(), tenant=tenant, is_deleted=False)
        .exclude(status=TimetableEvent.Status.CANCELLED)
        .exclude(approved_for_payment())
    )


def uncovered_classes(tenant):
    """Finished classes where nobody is confirmed as having taught, newest first.

    They are never invoiced: a manager either names who taught or cancels the class.
    """
    return (
        _with_bonus_on_offer(_unpaid_and_unconfirmed(tenant))
        .filter(end_datetime__lt=timezone.now())
        .select_related(
            "tenant__settings", "class_type", "site", "instructor", "original_instructor", "attendance_record"
        )
        .order_by("-start_datetime")
    )


def _accepted_request(event: TimetableEvent) -> CoverRequest | None:
    """The latest request someone took on, including any cleared off the board."""
    return (
        CoverRequest.objects.filter(tenant=event.tenant_id, timetable_event=event, status=S.ACCEPTED)
        .order_by("-accepted_at", "-pk")
        .first()
    )


def cover_bonus_for(event: TimetableEvent):
    """The bonus offered for covering this class, owed to whoever covered it.

    Zero when the original instructor ended up teaching, unless they are the one
    who accepted it: their cover needed covering, and they stepped back in.
    Counts requests cleared off the board, which are kept for exactly this.
    """
    accepted = _accepted_request(event)
    if accepted is None or not accepted.bonus_approved or event.instructor_id is None:
        return 0
    if event.instructor_id == event.original_instructor_id != accepted.accepted_by_id:
        return 0
    return accepted.bonus_amount


def process_whatsapp_cover_reply(phone_number: str, message_body: str, tenant) -> dict:
    """Parses 'ACCEPT <code>' and accepts the matching offer."""
    parts = message_body.strip().upper().split()
    if len(parts) != 2 or parts[0] != "ACCEPT":
        return {"success": False, "message": "Unrecognised reply format."}

    offer = find_offer(parts[1], cover_request__tenant=tenant, status=CoverOffer.Status.PENDING)
    if offer is None:
        return {"success": False, "message": "No matching cover offer found."}

    from apps.whatsapp.models import StaffWhatsAppConsent

    consent = StaffWhatsAppConsent.objects.filter(
        staff=offer.staff, phone_number=phone_number, consent_given=True, revoked_at__isnull=True
    ).first()
    if consent is None:
        return {"success": False, "message": "Phone number not recognised for this staff member."}

    try:
        accept_cover_offer(offer, accepted_by=offer.staff.created_by)
    except OfferUnavailable as exc:
        return {"success": False, "message": str(exc)}
    return {"success": True, "message": f"Cover accepted for {offer.cover_request.timetable_event}."}
