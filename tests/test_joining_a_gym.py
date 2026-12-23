"""Someone who already has a login joins another gym only once they accept from
their own email. One login opens every gym they belong to."""

import re
from urllib.parse import unquote

import pytest
from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient

from apps.imports.parsers import import_staff
from apps.staff.models import StaffProfile
from apps.tenants.models import TenantSettings
from apps.users.models import Membership, User
from tests.factories import TenantDomainFactory, TenantFactory, UserFactory

pytestmark = pytest.mark.django_db

OLD, NEW = "0ld-password!", "N3w-password!"


@pytest.fixture
def gym():
    tenant = TenantFactory(slug="this-gym", name="This Gym")
    TenantDomainFactory(tenant=tenant, domain="this-gym.localhost")
    return tenant


@pytest.fixture
def api(gym):
    client = APIClient()
    client.force_authenticate(user=UserFactory(tenant=gym, role="admin"))
    client.defaults["HTTP_HOST"] = "this-gym.localhost"
    return client


@pytest.fixture
def person():
    """Has a login at another gym. Nobody has shown the email is theirs."""
    return UserFactory(tenant=TenantFactory(name="Old Gym"), role="owner", email="sam@test.com", password=OLD)


def _add(api, person, role="instructor"):
    data = {"name": "Sam Typed", "email": person.email, "role": role}
    return api.post("/api/v1/staff/", data, format="json")


def _token():
    return unquote(re.search(r"/join\?token=(\S+)", mail.outbox[-1].body).group(1))


def _look(token):
    return APIClient().get("/api/v1/public/join/", {"token": token})


def _join(token, **data):
    return APIClient().post("/api/v1/public/join/", {"token": token, **data}, format="json")


def _gyms(password, email="sam@test.com"):
    response = APIClient().post("/api/v1/auth/token/", {"email": email, "password": password}, format="json")
    if response.status_code != 200:
        return None
    if response.data.get("requires_gym_selection"):
        return {g["tenant_id"] for g in response.data["gyms"]}
    return {response.data["tenant_id"]}


class TestBeforeTheyAccept:
    def test_being_added_does_not_open_the_gym_to_that_login(self, api, person, gym, mailoutbox):
        response = _add(api, person)
        assert response.status_code == 201
        assert (response.data["must_accept"], response.data["invite_sent"]) == (True, True)
        assert _gyms(OLD) == {person.tenant_id}
        assert [m.to for m in mailoutbox] == [[person.email]]
        assert "This Gym" in mailoutbox[0].subject
        assert StaffProfile.objects.filter(tenant=gym, user=person).exists()

    def test_nor_does_an_import(self, person, gym, mailoutbox):
        admin = UserFactory(tenant=gym, role="admin")
        assert import_staff(b"name,email,phone,role\nSam,sam@test.com,,instructor\n", gym, admin)[0] == 1
        import_staff(b"name,email,phone,role\nSam,sam@test.com,,instructor\n", gym, admin)
        assert _gyms(OLD) == {person.tenant_id}
        assert len(mailoutbox) == 1

    def test_someone_new_is_not_asked_twice(self, api, mailoutbox):
        data = {"name": "New", "email": "new@test.com", "role": "instructor"}
        response = api.post("/api/v1/staff/", data, format="json")
        assert (response.data["must_accept"], response.data["invite_sent"]) == (False, True)
        assert "/set-password?" in mailoutbox[0].body

    def test_it_says_when_the_email_could_not_be_sent(self, api, person, monkeypatch):
        monkeypatch.setattr("apps.staff.services.send_join_email", lambda membership: False)
        assert _add(api, person).data["invite_sent"] is False


class TestAccepting:
    def test_a_login_nobody_has_confirmed_needs_a_new_password(self, api, person, gym):
        _add(api, person)
        token = _token()
        assert _look(token).data == {
            "valid": True, "gym": "This Gym", "email": person.email, "needs_password": True,
        }
        assert _join(token).status_code == 400
        assert _join(token, password="short").status_code == 400
        assert _gyms(OLD) == {person.tenant_id}

        assert _join(token, password=NEW).status_code == 200
        assert _gyms(OLD) is None
        assert _gyms(NEW) == {person.tenant_id, gym.id}
        assert person.membership_for(gym).role == "instructor"
        person.refresh_from_db()
        assert (person.role, person.email_confirmed) == ("owner", True)

    def test_a_confirmed_login_keeps_its_password(self, api, person, gym):
        User.objects.filter(pk=person.pk).update(email_confirmed=True)
        _add(api, person)
        assert _look(_token()).data["needs_password"] is False
        assert _join(_token()).status_code == 200
        assert _gyms(OLD) == {person.tenant_id, gym.id}

    def test_choosing_a_password_from_an_emailed_link_confirms_the_login(self, person):
        APIClient().post("/api/v1/public/password-reset/", {"email": person.email}, format="json")
        uid, token = re.search(r"uid=(\S+)&token=(\S+)", mail.outbox[-1].body).groups()
        data = {"uid": uid, "token": token, "password": NEW}
        assert APIClient().post("/api/v1/public/set-password/", data, format="json").status_code == 200
        person.refresh_from_db()
        assert person.email_confirmed is True

    def test_a_link_works_once(self, api, person):
        _add(api, person)
        token = _token()
        _join(token, password=NEW)
        assert _look(token).status_code == 400
        assert _join(token, password="An0ther-pass!").status_code == 400
        assert _gyms(NEW)

    @pytest.mark.parametrize("token", ["", "nonsense", None, ["x"], 5])
    def test_a_made_up_link_does_not(self, token):
        assert _join(token, password=NEW).status_code == 400

    def test_nor_an_old_one(self, api, person, monkeypatch):
        _add(api, person)
        monkeypatch.setattr("apps.users.joining.LINK_LASTS", -1)
        assert _look(_token()).status_code == 400

    def test_nor_one_for_a_gym_that_has_closed(self, api, person, gym):
        _add(api, person)
        gym.is_active = False
        gym.save()
        assert _join(_token(), password=NEW).status_code == 400

    def test_someone_who_left_their_old_gym_can_still_accept(self, api, person, gym):
        _add(api, person)
        Membership.objects.filter(user=person).exclude(tenant=gym).update(is_active=False)
        User.objects.filter(pk=person.pk).update(is_active=False)
        assert _join(_token(), password=NEW).status_code == 200
        assert _gyms(NEW) == {gym.id}

    def test_accepting_turns_a_login_back_on_but_not_for_the_gym_that_turned_it_off(self, api, person, gym):
        _add(api, person)
        User.objects.filter(pk=person.pk).update(is_active=False)
        assert _join(_token(), password=NEW).status_code == 200
        assert _gyms(NEW) == {gym.id}

    @pytest.mark.parametrize("body", [[], "text", ["token"], 5])
    def test_an_odd_request_is_refused(self, body):
        assert APIClient().post("/api/v1/public/join/", body, format="json").status_code == 400


class TestTheOldPasswordStaysDead:
    """Whoever knew it may be busy at the very moment the person accepts."""

    def test_when_a_password_change_was_already_under_way(self, api, person):
        client = APIClient()
        client.force_authenticate(user=User.objects.get(pk=person.pk))  # read before they accept
        _add(api, person)
        _join(_token(), password=NEW)
        data = {"old_password": OLD, "new_password": "Squatter-pass1!"}
        assert client.post("/api/v1/users/change-password/", data, format="json").status_code == 400
        assert _gyms(NEW)

    def test_when_an_edit_was_already_under_way(self, api, person, monkeypatch):
        from apps.users.serializers import GymUserSerializer

        _add(api, person)
        token, validate = _token(), GymUserSerializer.validate

        def accept_meanwhile(self, attrs):
            assert _join(token, password=NEW).status_code == 200
            return validate(self, attrs)

        monkeypatch.setattr(GymUserSerializer, "validate", accept_meanwhile)
        other_admin = APIClient()
        TenantDomainFactory(tenant=person.tenant, domain="old-gym.localhost")
        other_admin.force_authenticate(user=UserFactory(tenant=person.tenant, role="owner"))
        url = f"/api/v1/users/{person.pk}/"
        other_admin.patch(url, {"role": "owner"}, format="json", HTTP_HOST="old-gym.localhost")
        assert _gyms(OLD) is None
        assert _gyms(NEW)
        person.refresh_from_db()
        assert person.email_confirmed is True


    @pytest.mark.parametrize("how", ["join", "reset"])
    def test_sessions_from_before_end(self, api, person, how):
        def sign_in(password):
            data = {"email": person.email, "password": password, "tenant_id": person.tenant_id}
            return APIClient().post("/api/v1/auth/token/", data, format="json").data

        def me(access):
            return APIClient().get("/api/v1/users/me/", HTTP_AUTHORIZATION=f"Bearer {access}").status_code

        old = sign_in(OLD)
        assert me(old["access"]) == 200
        if how == "join":
            _add(api, person)
            _join(_token(), password=NEW)
        else:
            APIClient().post("/api/v1/public/password-reset/", {"email": person.email}, format="json")
            uid, token = re.search(r"uid=(\S+)&token=(\S+)", mail.outbox[-1].body).groups()
            data = {"uid": uid, "token": token, "password": NEW}
            APIClient().post("/api/v1/public/set-password/", data, format="json")
        assert me(old["access"]) == 401
        renewed = APIClient().post("/api/v1/auth/token/refresh/", {"refresh": old["refresh"]}, format="json")
        assert renewed.status_code == 401 or me(renewed.data["access"]) == 401
        new = sign_in(NEW)
        assert me(new["access"]) == 200
        renewed = APIClient().post("/api/v1/auth/token/refresh/", {"refresh": new["refresh"]}, format="json")
        assert me(renewed.data["access"]) == 200

    @pytest.mark.parametrize("how", ["turn off", "remove"])
    def test_their_old_gym_cannot_turn_it_off_as_they_accept(self, api, person, gym, monkeypatch, how):
        from apps.users.views import UserViewSet

        TenantDomainFactory(tenant=person.tenant, domain="old-gym.localhost")
        owner = APIClient()
        owner.force_authenticate(user=UserFactory(tenant=person.tenant, role="owner"))
        _add(api, person)
        User.objects.filter(pk=person.pk).update(is_active=False)
        token, get_object = _token(), UserViewSet.get_object

        def accept_meanwhile(view):
            target = get_object(view)
            assert _join(token, password=NEW).status_code == 200
            return target

        monkeypatch.setattr(UserViewSet, "get_object", accept_meanwhile)
        url = f"/api/v1/users/{person.pk}/"
        if how == "remove":
            owner.delete(url, HTTP_HOST="old-gym.localhost")
        else:
            owner.patch(url, {"is_active": False}, format="json", HTTP_HOST="old-gym.localhost")
        assert _gyms(NEW) == {gym.id}


class TestLookalikeAddresses:
    """The database treats an accented letter as the plain one."""

    def test_a_new_login_cannot_have_one(self, api, gym):
        from apps.tenants.public_views import _validate_signup_data

        assert "email" in _validate_signup_data({"email": "sam@gma\u00edl.com"})
        data = {"name": "S", "email": "sam@gma\u00edl.com", "role": "instructor"}
        assert api.post("/api/v1/staff/", data, format="json").status_code == 400
        data = {"first_name": "S", "last_name": "T", "email": "s\u00e1m@test.com", "role": "instructor"}
        assert api.post("/api/v1/users/", data, format="json").status_code == 400
        admin = UserFactory(tenant=gym, role="admin")
        assert import_staff("name,email\nS,sam@gma\u00edl.com\n".encode(), gym, admin)[:2] == (0, 1)

    @pytest.mark.parametrize("email", ["ann\x01@test.com", "not-an-email", "\u212aim@test.com", "a b@test.com"])
    def test_nor_one_that_is_not_an_address(self, api, email):
        from apps.tenants.public_views import _validate_signup_data

        assert "email" in _validate_signup_data({"email": email})
        data = {"first_name": "S", "last_name": "T", "email": email, "role": "instructor"}
        assert api.post("/api/v1/users/", data, format="json").status_code == 400

    def test_an_old_one_is_not_taken_for_the_real_address(self, api, gym, mailoutbox):
        UserFactory(tenant=TenantFactory(), email="sam@gma\u00edl.com")
        if not User.objects.filter(email="sam@gmail.com").exists():
            pytest.skip("this database tells them apart")
        data = {"name": "S", "email": "sam@gmail.com", "role": "instructor"}
        assert api.post("/api/v1/staff/", data, format="json").status_code == 400
        data = {"first_name": "S", "last_name": "T", "email": "sam@gmail.com", "role": "instructor"}
        assert api.post("/api/v1/users/", data, format="json").status_code == 400
        assert mailoutbox == []
        assert not Membership.objects.filter(tenant=gym, user__email="sam@gmail.com").exists()


class TestUntilTheyJoinTheyGetNoWork:
    def test_no_cover_offers_or_manager_notices(self, api, person, gym):
        from apps.cover.notifications import _managers
        from apps.cover.services import _all_active_staff

        staff = _add(api, person, role="team_leader").data["id"]
        assert staff not in [s.pk for s in _all_active_staff(gym)]
        assert staff not in [s.pk for s in _managers(gym)]
        _join(_token(), password=NEW)
        assert staff in [s.pk for s in _all_active_staff(gym)]
        assert staff in [s.pk for s in _managers(gym)]

    def test_no_notification_emails(self, api, person, gym, mailoutbox):
        from apps.notifications.models import Notification
        from apps.notifications.tasks import _dispatch_notification

        _add(api, person)
        notice = Notification.objects.create(
            tenant=gym, recipient=person, title="Private", body="x",
            notification_type=Notification.NotificationType.SYSTEM,
        )
        _dispatch_notification(notice)
        assert len(mailoutbox) == 1  # the invite

    def test_nor_once_the_invite_is_cancelled(self, api, person, gym):
        staff = _add(api, person).data["id"]
        api.delete(f"/api/v1/users/{person.pk}/")
        StaffProfile.objects.filter(pk=staff).update(status="active")
        assert not StaffProfile.objects.joined().filter(pk=staff).exists()

    def test_an_old_login_with_no_membership_row_still_does(self, gym):
        user = UserFactory(tenant=gym)
        user.memberships.all().delete()
        staff = StaffProfile.objects.create(tenant=gym, user=user, name="Old", email=user.email)
        assert StaffProfile.objects.joined().filter(pk=staff.pk).exists()

    def test_the_staff_page_shows_it(self, api, person):
        _add(api, person)
        rows = api.get("/api/v1/staff/").data
        rows = rows["results"] if isinstance(rows, dict) else rows
        assert [r["waiting_to_accept"] for r in rows if r["email"] == person.email] == [True]


class TestAddingStaffThatFails:
    def test_leaves_nothing_behind(self, api, person, gym, monkeypatch, mailoutbox):
        def broken(*args, **kwargs):
            raise RuntimeError("database went away")

        monkeypatch.setattr("apps.staff.serializers.StaffProfileSerializer.save", broken)
        api.raise_request_exception = False
        assert _add(api, person).status_code == 500
        assert not Membership.objects.filter(user=person, tenant=gym).exists()
        assert mailoutbox == []

    def test_says_when_there_is_already_a_profile(self, api, person):
        _add(api, person)
        response = _add(api, person)
        assert response.status_code == 400
        assert "already a staff profile" in str(response.data)

    @pytest.mark.parametrize("page", ["staff", "access"])
    def test_a_deleted_profile_comes_back(self, api, person, gym, page):
        staff = _add(api, person).data["id"]
        api.delete(f"/api/v1/staff/{staff}/")
        if page == "staff":
            response = _add(api, person, role="team_leader")
        else:
            data = {"email": person.email, "first_name": "S", "last_name": "T", "role": "team_leader"}
            response = api.post("/api/v1/users/", data, format="json")
        assert response.status_code == 201
        profile = StaffProfile.objects.get(tenant=gym, user=person)
        assert (profile.pk, profile.is_deleted, profile.status, profile.role) == (staff, False, "active", "team_leader")
        _join(_token(), password=NEW)
        assert person.membership_for(gym).role == "team_leader"

    @pytest.mark.parametrize("had,has", [("team_leader", "instructor"), ("owner", "owner")])
    def test_a_member_whose_profile_comes_back_has_the_access_it_shows(self, api, gym, had, has):
        """Unless they are an owner, which isn't an admin's to change."""
        member = UserFactory(tenant=gym, role=had, email="m@test.com")
        StaffProfile.objects.create(
            tenant=gym, user=member, name="M", email=member.email, role=had, is_deleted=True
        )
        assert _add(api, member).status_code == 201
        assert member.membership_for(gym).role == has

    def test_a_deleted_profile_comes_back_from_an_import(self, api, person, gym):
        staff = _add(api, person).data["id"]
        api.delete(f"/api/v1/staff/{staff}/")
        import_staff(b"name,email,phone,role\nSam,sam@test.com,,instructor\n", gym, UserFactory(tenant=gym, role="admin"))
        assert StaffProfile.objects.get(pk=staff).is_deleted is False

    def test_deleting_the_profile_cancels_the_invite(self, api, person):
        staff = _add(api, person).data["id"]
        assert api.delete(f"/api/v1/staff/{staff}/").status_code == 204
        assert _join(_token(), password=NEW).status_code == 400


class TestTheAccessScreenWhileTheyDecide:
    def _row(self, api, person):
        return next((r for r in api.get("/api/v1/users/").data["results"] if r["id"] == person.pk), None)

    def test_they_show_as_invited_without_their_name(self, api, person):
        _add(api, person)
        row = self._row(api, person)
        assert (row["invited"], row["role"], row["first_name"], row["last_name"]) == (True, "instructor", "", "")
        assert (row["is_active"], row["date_joined"]) == (False, None)
        _join(_token(), password=NEW)
        row = self._row(api, person)
        assert (row["invited"], row["first_name"]) == (False, person.first_name)

    def test_sending_it_again_replaces_the_link(self, api, person):
        _add(api, person)
        first = _token()
        assert api.post(f"/api/v1/users/{person.pk}/send-password-reset/").status_code == 200
        assert len(mail.outbox) == 2
        assert _look(first).status_code == 400
        assert _look(_token()).status_code == 200

    def test_removing_them_cancels_the_invite_and_nothing_else(self, api, person, gym):
        _add(api, person)
        assert api.delete(f"/api/v1/users/{person.pk}/").status_code == 204
        assert _join(_token(), password=NEW).status_code == 400
        assert self._row(api, person) is None
        assert _gyms(OLD) == {person.tenant_id}

    def test_a_cancelled_invite_can_be_sent_afresh(self, api, person, gym):
        _add(api, person)
        first = _token()
        api.delete(f"/api/v1/users/{person.pk}/")
        profile = StaffProfile.objects.get(tenant=gym, user=person)
        assert profile.status == "inactive"

        data = {"email": person.email, "first_name": "S", "last_name": "T", "role": "team_leader"}
        response = api.post("/api/v1/users/", data, format="json")
        assert (response.status_code, response.data["must_accept"], response.data["invite_sent"]) == (201, True, True)
        assert response.data["first_name"] == ""
        assert _gyms(OLD) == {person.tenant_id}
        assert _look(first).status_code == 400
        profile.refresh_from_db()
        assert (profile.status, profile.role) == ("active", "team_leader")
        _join(_token(), password=NEW)
        assert person.membership_for(gym).role == "team_leader"

    def test_inviting_an_instructor_from_the_access_screen_puts_them_on_the_staff_page(self, api, person, gym):
        data = {"email": person.email, "first_name": "Sam", "last_name": "Typed", "role": "instructor"}
        assert api.post("/api/v1/users/", data, format="json").status_code == 201
        assert StaffProfile.objects.get(tenant=gym, user=person).name == "Sam Typed"

    def test_an_admin_cannot_invite_an_owner_this_way(self, api, person, gym):
        data = {"email": person.email, "first_name": "S", "last_name": "T", "role": "owner"}
        assert api.post("/api/v1/users/", data, format="json").status_code == 403
        assert api.post("/api/v1/users/", {**data, "role": "boss"}, format="json").status_code == 400
        assert not Membership.objects.filter(user=person, tenant=gym).exists()

    @pytest.mark.parametrize("change", [{"role": ["admin"]}, {"role": {}}, {"first_name": "x" * 500}])
    def test_odd_details_do_not_break_it(self, api, person, change):
        data = {"email": person.email, "first_name": "S", "last_name": "T", "role": "instructor", **change}
        assert api.post("/api/v1/users/", data, format="json").status_code in (201, 400)

    def test_someone_whose_home_is_here_is_already_in(self, api, gym):
        user = UserFactory(tenant=gym, role="payroll", email="pay@test.com")
        user.memberships.all().delete()
        data = {"email": user.email, "first_name": "S", "last_name": "T", "role": "instructor"}
        response = api.post("/api/v1/users/", data, format="json")
        assert response.status_code == 400
        assert "already in this gym" in str(response.data)
        assert user.membership_for(gym).role == "payroll"
        assert not StaffProfile.objects.filter(user=user).exists()

    def test_an_admin_cannot_lower_an_invited_owner_by_adding_them_again(self, api, person, gym):
        staff = _add(api, person).data["id"]
        Membership.objects.filter(user=person, tenant=gym).update(role="owner")
        StaffProfile.objects.filter(pk=staff).update(is_deleted=True)
        assert _add(api, person).status_code == 201
        assert Membership.objects.get(user=person, tenant=gym).role == "owner"

    @pytest.mark.parametrize("is_active", [True, False])
    def test_it_does_not_give_away_whether_their_login_is_on(self, api, person, is_active):
        _add(api, person)
        User.objects.filter(pk=person.pk).update(is_active=is_active)
        for value in (True, False):
            response = api.patch(f"/api/v1/users/{person.pk}/", {"is_active": value}, format="json")
            assert response.status_code == 400

    def test_a_link_that_could_not_be_replaced_still_works(self, api, person, monkeypatch):
        _add(api, person)
        monkeypatch.setattr("apps.users.views.send_join_email", lambda membership: False)
        assert api.post(f"/api/v1/users/{person.pk}/send-password-reset/").status_code == 502
        assert _look(_token()).status_code == 200

    @pytest.mark.parametrize("action", ["send again", "cancel"])
    def test_accepting_just_beforehand_wins(self, api, person, gym, monkeypatch, action):
        from apps.users.views import UserViewSet

        _add(api, person)
        token, get_object = _token(), UserViewSet.get_object

        def accept_meanwhile(view):
            target = get_object(view)
            assert _join(token, password=NEW).status_code == 200
            return target

        monkeypatch.setattr(UserViewSet, "get_object", accept_meanwhile)
        url = f"/api/v1/users/{person.pk}/"
        response = api.delete(url) if action == "cancel" else api.post(f"{url}send-password-reset/")
        assert response.status_code == 400
        assert "just accepted" in response.data["detail"]
        membership = Membership.objects.get(user=person, tenant=gym)
        assert (membership.is_active, membership.invited_at) == (True, None)

    def test_someone_active_is_never_shown_as_invited(self, api, person, gym):
        """An older release running alongside could leave the date behind."""
        _add(api, person)
        Membership.objects.filter(user=person, tenant=gym).update(is_active=True)
        assert self._row(api, person)["invited"] is False
        assert _look(_token()).status_code == 400

    def test_inviting_them_twice_says_so(self, api, person):
        _add(api, person)
        data = {"email": person.email, "first_name": "S", "last_name": "T", "role": "admin"}
        response = api.post("/api/v1/users/", data, format="json")
        assert response.status_code == 400
        assert "already been invited" in str(response.data)

    @pytest.mark.parametrize("value", [True, False])
    def test_their_login_is_not_this_gyms_to_turn_on_or_off(self, api, person, value):
        _add(api, person)
        person.tenant.is_active = False
        person.tenant.save()
        User.objects.filter(pk=person.pk).update(is_active=not value)
        response = api.patch(f"/api/v1/users/{person.pk}/", {"is_active": value}, format="json")
        assert response.status_code == 400

    def test_changing_the_role_does_not_let_them_in(self, api, person, gym):
        staff = _add(api, person).data
        assert api.patch(f"/api/v1/staff/{staff['id']}/", {"role": "team_leader"}, format="json").status_code == 200
        assert person.membership_for(gym) is None
        _join(_token(), password=NEW)
        assert person.membership_for(gym).role == "team_leader"

    def test_an_admin_cannot_change_an_owner_who_has_not_accepted(self, api, person, gym):
        staff = _add(api, person).data
        Membership.objects.filter(user=person, tenant=gym).update(role="owner")
        assert api.patch(f"/api/v1/staff/{staff['id']}/", {"role": "team_leader"}, format="json").status_code == 403


@override_settings(RESEND_API_KEY="", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.parametrize("kind", ["join", "reset", "invite"])
def test_a_link_to_someones_login_never_goes_through_a_gyms_own_mailbox(api, person, gym, monkeypatch, kind):
    """Whoever holds the mailbox could read it in Sent."""
    for tenant in (gym, person.tenant):
        settings, _ = TenantSettings.objects.get_or_create(tenant=tenant)
        settings.notification_from_email = "gym@gmail.test"
        settings.save()
    monkeypatch.setattr("apps.tenants.email._read_app_password", lambda s: "app-password")
    if kind == "join":
        _add(api, person)
    elif kind == "reset":
        APIClient().post("/api/v1/public/password-reset/", {"email": person.email}, format="json")
    else:
        api.post("/api/v1/staff/", {"name": "N", "email": "n@test.com", "role": "instructor"}, format="json")
    # Mail through the gym's own account would not reach this outbox.
    assert len(mail.outbox) == 1
    assert "gym@gmail.test" not in mail.outbox[0].from_email
    # A reply can quote the link, so that doesn't go to the gym either.
    assert "gym@gmail.test" not in mail.outbox[0].reply_to
