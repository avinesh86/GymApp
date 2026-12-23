"""What a gym's admins may change on somebody's login.

One person has one login for every gym they work at, so a gym may change what
they do there but not the login itself.
"""

import pytest
from rest_framework.test import APIClient

from apps.imports.parsers import import_staff
from apps.staff.models import StaffProfile
from apps.users.invites import make_invite_token
from apps.users.models import User
from tests.factories import MembershipFactory, TenantDomainFactory, TenantFactory, UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def gym():
    tenant = TenantFactory(slug="this-gym")
    TenantDomainFactory(tenant=tenant, domain="this-gym.localhost")
    return tenant


def _api(user):
    client = APIClient()
    client.force_authenticate(user=user)
    client.defaults["HTTP_HOST"] = "this-gym.localhost"
    return client


@pytest.fixture
def api(gym):
    return _api(UserFactory(tenant=gym, role="admin"))


@pytest.fixture
def member(gym):
    """Works only at this gym."""
    return UserFactory(tenant=gym, role="instructor", email="member@test.com", password="their-own-password")


@pytest.fixture
def shared(gym, api):
    """Belongs to another gym, and was added to this one as staff."""
    user = UserFactory(tenant=TenantFactory(), role="owner", email="shared@test.com", password="their-own-password")
    response = api.post(
        "/api/v1/staff/", {"name": "Sam Shared", "email": user.email, "role": "instructor"}, format="json"
    )
    assert response.status_code == 201
    assert user.membership_for(gym) is not None
    return user


@pytest.mark.parametrize("who", ["shared", "member"])
@pytest.mark.parametrize("method", ["patch", "put"])
@pytest.mark.parametrize(
    "change", [{"password": "chosen-by-admin"}, {"email": "admin@evil.test"}, {"first_name": "Renamed"}]
)
def test_an_admin_cannot_change_the_login(request, api, who, method, change):
    user = request.getfixturevalue(who)
    response = getattr(api, method)(f"/api/v1/users/{user.pk}/", {"role": "instructor", **change}, format="json")
    assert response.status_code == 400
    user.refresh_from_db()
    assert user.check_password("their-own-password")
    assert user.email == f"{who}@test.com"
    assert user.first_name != "Renamed"


def test_an_admin_cannot_turn_off_a_login_used_at_another_gym(api, shared, gym):
    response = api.patch(f"/api/v1/users/{shared.pk}/", {"is_active": False}, format="json")
    assert response.status_code == 400
    assert "Remove them from this gym" in str(response.data)
    shared.refresh_from_db()
    assert shared.is_active is True

    # Removing them is how to end their access here, and only here.
    assert api.delete(f"/api/v1/users/{shared.pk}/").status_code == 204
    shared.refresh_from_db()
    assert shared.is_active is True
    assert shared.membership_for(gym) is None


def test_an_admin_cannot_turn_a_login_back_on_for_another_gym(api, shared):
    shared.is_active = False
    shared.save()
    assert api.patch(f"/api/v1/users/{shared.pk}/", {"is_active": True}, format="json").status_code == 400
    shared.refresh_from_db()
    assert shared.is_active is False


def test_someone_who_left_their_last_gym_can_be_turned_back_on(api, gym):
    """Their old gym removed them, which turned the login off. Nobody else is
    using it now, so their new gym can turn it on."""
    user = UserFactory(tenant=TenantFactory(), email="mover@test.com", is_active=False)
    user.memberships.update(is_active=False)
    assert api.post(
        "/api/v1/staff/", {"name": "Mo Mover", "email": user.email, "role": "instructor"}, format="json"
    ).status_code == 201
    assert api.patch(f"/api/v1/users/{user.pk}/", {"is_active": True}, format="json").status_code == 200
    user.refresh_from_db()
    assert user.is_active is True


def test_a_login_whose_home_gym_never_got_a_membership_row_is_still_theirs(api, shared, gym):
    shared.memberships.exclude(tenant=gym).delete()
    assert api.patch(f"/api/v1/users/{shared.pk}/", {"is_active": False}, format="json").status_code == 400


class TestAddingSomeone:
    data = {"email": "new@test.com", "first_name": "New", "last_name": "Person", "role": "instructor"}

    def test_only_they_choose_the_password(self, api, mailoutbox):
        response = api.post("/api/v1/users/", {**self.data, "password": "chosen-by-admin"}, format="json")
        assert response.status_code == 201
        assert response.data["invite_sent"] is True
        user = User.objects.get(email="new@test.com")
        assert not user.has_usable_password()
        assert [m.to for m in mailoutbox] == [["new@test.com"]]
        assert "/set-password?" in mailoutbox[0].body

    def test_a_password_sent_with_the_invite_is_not_used(self, api):
        api.post("/api/v1/users/", {**self.data, "password": "chosen-by-admin"}, format="json")
        user = User.objects.get(email="new@test.com")
        MembershipFactory(user=user, tenant=TenantFactory(), role="admin")
        response = APIClient().post(
            "/api/v1/auth/token/", {"email": "new@test.com", "password": "chosen-by-admin"}, format="json"
        )
        assert response.status_code == 401

    def test_it_says_when_the_email_could_not_be_sent(self, api, monkeypatch):
        monkeypatch.setattr("apps.users.views.send_invite_email", lambda user: False)
        assert api.post("/api/v1/users/", self.data, format="json").data["invite_sent"] is False


class TestOwners:
    """As on the Staff page: only an owner or gym manager decides who is one."""

    def test_an_admin_cannot_make_anyone_owner(self, api, member, gym):
        assert api.patch(f"/api/v1/users/{member.pk}/", {"role": "owner"}, format="json").status_code == 403
        assert api.post(
            "/api/v1/users/", {**TestAddingSomeone.data, "role": "owner"}, format="json"
        ).status_code == 403
        assert member.membership_for(gym).role == "instructor"

    def test_an_admin_cannot_change_an_owner(self, api, gym):
        owner = UserFactory(tenant=gym, role="owner")
        url = f"/api/v1/users/{owner.pk}/"
        assert api.patch(url, {"role": "instructor"}, format="json").status_code == 403
        assert api.patch(url, {"is_active": False}, format="json").status_code == 403
        assert api.delete(url).status_code == 403
        assert owner.membership_for(gym).role == "owner"

    def test_an_admin_cannot_appoint_a_gym_manager(self, gym, member):
        admin = UserFactory(tenant=gym, role="admin")
        api = _api(admin)
        for person in (admin, member):
            response = api.patch(f"/api/v1/users/{person.pk}/", {"role": "gym_manager"}, format="json")
            assert response.status_code == 403
        assert admin.membership_for(gym).role == "admin"
        new = {**TestAddingSomeone.data, "role": "gym_manager"}
        assert api.post("/api/v1/users/", new, format="json").status_code == 403

    def test_an_admin_cannot_change_a_gym_manager(self, api, gym):
        manager = UserFactory(tenant=gym, role="gym_manager")
        url = f"/api/v1/users/{manager.pk}/"
        assert api.patch(url, {"role": "instructor"}, format="json").status_code == 403
        assert api.delete(url).status_code == 403

    def test_an_admin_can_still_appoint_an_admin(self, api, member):
        assert api.patch(f"/api/v1/users/{member.pk}/", {"role": "admin"}, format="json").status_code == 200

    def test_an_owner_can(self, gym, member):
        api = _api(UserFactory(tenant=gym, role="owner"))
        assert api.patch(f"/api/v1/users/{member.pk}/", {"role": "owner"}, format="json").status_code == 200
        assert member.membership_for(gym).role == "owner"


def test_nobody_can_remove_or_turn_off_themselves(gym):
    admin = UserFactory(tenant=gym, role="admin")
    api = _api(admin)
    assert api.delete(f"/api/v1/users/{admin.pk}/").status_code == 400
    assert api.patch(f"/api/v1/users/{admin.pk}/", {"is_active": False}, format="json").status_code == 400
    assert admin.membership_for(gym) is not None


def test_a_role_is_this_gyms_and_leaves_the_other_gym_alone(api, shared, gym):
    url = f"/api/v1/users/{shared.pk}/"
    assert api.patch(url, {"role": "team_leader"}, format="json").data["role"] == "team_leader"
    assert api.get(url).data["role"] == "team_leader"
    rows = {row["id"]: row["role"] for row in api.get("/api/v1/users/").data["results"]}
    assert rows[shared.pk] == "team_leader"
    shared.refresh_from_db()
    assert shared.role == "owner"


def test_changing_your_name_at_one_gym_does_not_move_your_home_gym(shared, gym):
    """Signing in to a gym puts it on the user in memory. It mustn't be saved."""
    token = APIClient().post(
        "/api/v1/auth/token/",
        {"email": shared.email, "password": "their-own-password", "tenant_id": gym.pk}, format="json",
    ).data["access"]
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    home = shared.tenant_id
    assert client.patch("/api/v1/users/me/", {"first_name": "New"}, format="json").status_code == 200
    shared.refresh_from_db()
    assert (shared.first_name, shared.tenant_id, shared.role) == ("New", home, "owner")


def test_an_admin_can_still_change_a_role_and_turn_off_their_own_staff(api, shared, member, gym):
    assert api.patch(f"/api/v1/users/{shared.pk}/", {"role": "team_leader"}, format="json").status_code == 200
    assert shared.membership_for(gym).role == "team_leader"
    assert api.patch(f"/api/v1/users/{member.pk}/", {"is_active": False}, format="json").status_code == 200
    member.refresh_from_db()
    assert member.is_active is False


def test_an_admin_does_not_see_which_other_gyms_someone_works_at(api, shared):
    other = shared.memberships.exclude(tenant__slug="this-gym").get().tenant
    assert other.name not in str(api.get(f"/api/v1/users/{shared.pk}/").data)
    assert other.name in str(_api(shared).get("/api/v1/users/me/").data)


@pytest.mark.parametrize(
    "change", [{"role": "owner"}, {"is_active": False}, {"password": "no-old-password"}, {"email": "new@test.com"}]
)
def test_people_cannot_change_these_on_their_own_account_page(member, change):
    before = (member.role, member.is_active, member.email)
    assert _api(member).patch("/api/v1/users/me/", change, format="json").status_code == 400
    member.refresh_from_db()
    assert (member.role, member.is_active, member.email) == before
    assert member.check_password("their-own-password")


def test_people_can_change_their_own_name(member):
    assert _api(member).patch("/api/v1/users/me/", {"first_name": "New"}, format="json").status_code == 200
    member.refresh_from_db()
    assert member.first_name == "New"


class TestOwnersOnTheStaffPage:
    @pytest.mark.parametrize("role", ["owner", "Owner", " OWNER ", "gym_manager", "Gym Manager"])
    def test_an_admin_cannot_make_anyone_owner_however_it_is_typed(self, api, gym, role):
        staff = api.post("/api/v1/staff/", {"name": "A", "email": "a@test.com", "role": "instructor"}, format="json").data
        assert api.patch(f"/api/v1/staff/{staff['id']}/", {"role": role}, format="json").status_code == 403
        assert User.objects.get(email="a@test.com").membership_for(gym).role == "instructor"

    def test_an_admin_cannot_demote_an_owner_listed_as_an_instructor(self, api, gym):
        owner = UserFactory(tenant=gym, role="owner", email="owner@test.com")
        staff = api.post("/api/v1/staff/", {"name": "O", "email": owner.email, "role": "instructor"}, format="json").data
        assert api.patch(f"/api/v1/staff/{staff['id']}/", {"role": "team_leader"}, format="json").status_code == 403
        assert owner.membership_for(gym).role == "owner"

    @pytest.mark.parametrize("role", ["gym_manager", "Gym Manager"])
    def test_an_admin_cannot_add_a_gym_manager(self, api, role):
        data = {"name": "M", "email": "m@test.com", "role": role}
        assert api.post("/api/v1/staff/", data, format="json").status_code == 403

    def test_adding_an_owner_whose_home_gym_has_no_membership_row_keeps_them_owner(self, api, gym):
        owner = UserFactory(tenant=gym, role="owner", email="owner@test.com")
        owner.memberships.all().delete()
        api.post("/api/v1/staff/", {"name": "O", "email": owner.email, "role": "instructor"}, format="json")
        assert owner.membership_for(gym).role == "owner"

    def test_an_import_goes_by_the_importers_role_at_this_gym(self, gym):
        importer = UserFactory(tenant=TenantFactory(), role="instructor")
        MembershipFactory(user=importer, tenant=gym, role="gym_manager")
        done, failed, _ = import_staff(b"name,email,phone,role\nO,o@test.com,,Owner\n", gym, importer)
        assert (done, failed) == (1, 0)

    @pytest.mark.parametrize("role", ["Owner", "Gym Manager"])
    def test_an_admin_cannot_import_an_owner(self, gym, role):
        admin = UserFactory(tenant=gym, role="admin")
        done, failed, _ = import_staff(f"name,email,phone,role\nO,o@test.com,,{role}\n".encode(), gym, admin)
        assert (done, failed) == (0, 1)
        assert not User.objects.filter(email="o@test.com").exists()

    def test_adding_a_removed_owner_back_gives_the_role_asked_for(self, api, gym):
        owner = UserFactory(tenant=gym, role="owner", email="owner@test.com")
        owner.memberships.update(is_active=False)
        api.post("/api/v1/staff/", {"name": "O", "email": owner.email, "role": "instructor"}, format="json")
        assert owner.membership_for(gym).role == "instructor"


class TestTurningALoginOff:
    def test_it_stops_a_link_already_sent(self, api, member):
        uid, token = make_invite_token(member)
        api.patch(f"/api/v1/users/{member.pk}/", {"is_active": False}, format="json")
        response = APIClient().post(
            "/api/v1/public/set-password/", {"uid": uid, "token": token, "password": "Newpass456!"}, format="json"
        )
        assert response.status_code == 400
        member.refresh_from_db()
        assert member.is_active is False

    def test_no_reset_link_is_sent_while_it_is_off(self, api, member, mailoutbox):
        api.patch(f"/api/v1/users/{member.pk}/", {"is_active": False}, format="json")
        assert api.post(f"/api/v1/users/{member.pk}/send-password-reset/").status_code == 400
        assert mailoutbox == []

    def test_a_gym_that_has_closed_does_not_keep_it_off(self, api, shared):
        shared.is_active = False
        shared.save()
        shared.tenant.is_active = False
        shared.tenant.save()
        assert api.patch(f"/api/v1/users/{shared.pk}/", {"is_active": True}, format="json").status_code == 200

    def test_removing_someone_leaves_it_on_for_a_home_gym_with_no_membership_row(self, api, shared, gym):
        shared.memberships.exclude(tenant=gym).delete()
        assert api.delete(f"/api/v1/users/{shared.pk}/").status_code == 204
        shared.refresh_from_db()
        assert shared.is_active is True


def test_it_says_when_a_reset_link_could_not_be_sent(api, member, monkeypatch):
    monkeypatch.setattr("apps.users.views.send_password_reset_email", lambda user: False)
    response = api.post(f"/api/v1/users/{member.pk}/send-password-reset/")
    assert response.status_code == 502
    assert "couldn't be sent" in response.data["detail"]


class TestInvitingSomeoneAgain:
    def _invite(self, api, email, role="team_leader"):
        return api.post(
            "/api/v1/users/", {"email": email, "first_name": "X", "last_name": "Y", "role": role}, format="json"
        )

    def test_someone_this_gym_removed_is_put_back(self, api, member, gym):
        api.delete(f"/api/v1/users/{member.pk}/")
        response = self._invite(api, "Member@Test.com")
        assert (response.status_code, response.data["restored"]) == (200, True)
        member.refresh_from_db()
        assert member.is_active is True
        assert member.membership_for(gym).role == "team_leader"
        assert member.first_name != "X"
        assert member.check_password("their-own-password")
        assert StaffProfile.objects.filter(user=member, tenant=gym).count() == 1
        assert "invite_sent" not in response.data

    @pytest.mark.parametrize("sent", [True, False])
    def test_someone_who_never_chose_a_password_is_emailed_again(self, api, member, monkeypatch, sent):
        emailed = []
        monkeypatch.setattr("apps.users.views.send_invite_email", lambda user: emailed.append(user.pk) or sent)
        member.set_unusable_password()
        member.save()
        api.delete(f"/api/v1/users/{member.pk}/")
        response = self._invite(api, member.email)
        assert (response.data["restored"], response.data["invite_sent"]) == (True, sent)
        assert emailed == [member.pk]

    def test_someone_already_here_is_said_to_be(self, api, member):
        response = self._invite(api, member.email.upper())
        assert response.status_code == 400
        assert "already in this gym" in str(response.data)

    def test_not_as_an_owner_by_an_admin(self, api, member, gym):
        api.delete(f"/api/v1/users/{member.pk}/")
        assert self._invite(api, member.email, "owner").status_code == 403
        assert self._invite(api, member.email, "nonsense").status_code == 400
        assert member.membership_for(gym) is None

    def test_someone_from_another_gym_is_sent_to_the_staff_page(self, api, gym):
        user = UserFactory(tenant=TenantFactory(), email="else@test.com")
        response = self._invite(api, user.email)
        assert response.status_code == 400
        assert "Staff page" in str(response.data)
        assert user.membership_for(gym) is None
