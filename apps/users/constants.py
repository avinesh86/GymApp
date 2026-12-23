import logging

logger = logging.getLogger(__name__)


class UserRole:
    OWNER = "owner"
    ADMIN = "admin"
    GYM_MANAGER = "gym_manager"
    PAYROLL = "payroll"
    TEAM_LEADER = "team_leader"
    INSTRUCTOR = "instructor"
    CLASS_COUNT_ADMIN = "class_count_admin"

    CHOICES = [
        (OWNER, "Owner"),
        (ADMIN, "Admin"),
        (GYM_MANAGER, "Gym Manager"),
        (PAYROLL, "Payroll"),
        (TEAM_LEADER, "Team Leader"),
        (INSTRUCTOR, "Instructor"),
        (CLASS_COUNT_ADMIN, "Class Count Admin"),
    ]

    MANAGEMENT_ROLES = [OWNER, ADMIN, GYM_MANAGER]
    # A gym manager runs the gym day to day and has everything the owner has.
    FULL_ACCESS_ROLES = (OWNER, GYM_MANAGER)
    STAFF_ROLES = [TEAM_LEADER, INSTRUCTOR]

    _VALID = {OWNER, ADMIN, GYM_MANAGER, PAYROLL, TEAM_LEADER, INSTRUCTOR, CLASS_COUNT_ADMIN}

    @classmethod
    def may_decide(cls, actor_role: str, *roles: str | None) -> bool:
        """Whether someone may give, change or take away these roles. Only an
        owner or gym manager decides who is one: a gym manager can do all an
        owner can. The one rule for every way in: the Staff page, the Access
        screen and staff imports."""
        full_access = any(role and cls.from_staff_role(role) in cls.FULL_ACCESS_ROLES for role in roles)
        return not full_access or actor_role in cls.FULL_ACCESS_ROLES

    @classmethod
    def from_staff_role(cls, role: str) -> str:
        """Map a free-text StaffProfile.role to a valid User.role.

        StaffProfile.role is an unvalidated string; anything we don't recognise
        falls back to instructor, the least-privileged staff role.
        """
        normalized = (role or "").strip().lower().replace(" ", "_").replace("-", "_")
        if normalized in cls._VALID:
            return normalized
        logger.warning("Unrecognised staff role %r — defaulting to instructor.", role)
        return cls.INSTRUCTOR
