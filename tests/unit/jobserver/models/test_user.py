from datetime import timedelta

import pytest
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from social_django.models import UserSocialAuth

from jobserver.authorization.roles import (
    OutputChecker,
    ProjectCollaborator,
)
from jobserver.models.user import User, normalize_username_unicode

from ....factories import OrgFactory, ProjectFactory, UserFactory, UserSocialAuthFactory


def test_user_has_any_roles_with_a_global_role():
    user = UserFactory(roles=[OutputChecker])
    assert user.has_any_roles


def test_user_has_any_roles_with_a_project_role(project_membership):
    user = UserFactory()
    project_membership(user=user, roles=[ProjectCollaborator])

    assert user.has_any_roles


def test_user_has_any_roles_with_project_membership_but_no_role(project_membership):
    user = UserFactory()
    project_membership(user=user, roles=[])

    assert not user.has_any_roles


def test_user_has_any_roles_with_global_and_project_roles(project_membership):
    user = UserFactory(roles=[OutputChecker])
    project_membership(user=user, roles=[ProjectCollaborator])

    assert user.has_any_roles


def test_user_has_any_roles_with_no_roles():
    assert not UserFactory().has_any_roles


def test_user_constraints_pat_token_and_pat_expires_at_both_set():
    UserFactory(pat_token="test", pat_expires_at=timezone.now())


def test_user_constraints_pat_token_and_pat_expires_at_neither_set():
    UserFactory(pat_token=None, pat_expires_at=None)


@pytest.mark.slow_test
@pytest.mark.django_db(transaction=True)
def test_user_constraints_missing_pat_token_or_pat_expires_at():
    with pytest.raises(IntegrityError):
        UserFactory(pat_token=None, pat_expires_at=timezone.now())

    with pytest.raises(IntegrityError):
        UserFactory(pat_token="test", pat_expires_at=None)


def test_user_get_absolute_url():
    user = UserFactory()

    url = user.get_absolute_url()

    assert url == reverse("user-detail", kwargs={"username": user.username})


def test_user_get_all_permissions(role_factory, project_membership):
    org = OrgFactory()
    project = ProjectFactory(orgs=[org])
    user = UserFactory(roles=[role_factory(permission="a_global_permission")])

    project_membership(
        project=project,
        user=user,
        roles=[role_factory(permission="a_project_permission")],
    )

    output = user.get_all_permissions()
    expected = {
        "global": ["a_global_permission"],
        "projects": [{"slug": project.slug, "permissions": ["a_project_permission"]}],
    }

    assert output == expected


def test_user_get_all_permissions_empty():
    user = UserFactory()

    output = user.get_all_permissions()

    expected = {
        "global": [],
        "projects": [],
    }
    assert output == expected


def test_user_get_all_roles(project_membership):
    project = ProjectFactory()
    user = UserFactory(roles=[OutputChecker])

    project_membership(project=project, user=user, roles=[ProjectCollaborator])

    output = user.get_all_roles()
    expected = {
        "global": ["OutputChecker"],
        "projects": [
            {
                "slug": project.slug,
                "roles": ["ProjectCollaborator"],
            }
        ],
    }

    assert output == expected


def test_user_get_all_roles_empty():
    user = UserFactory()

    output = user.get_all_roles()

    expected = {
        "global": [],
        "projects": [],
    }
    assert output == expected


def test_user_get_staff_audit_url():
    user = UserFactory()

    url = user.get_staff_audit_url()

    assert url == reverse(
        "staff:user-audit-log",
        kwargs={
            "username": user.username,
        },
    )


def test_user_get_staff_clear_roles_url():
    user = UserFactory()

    url = user.get_staff_clear_roles_url()

    assert url == reverse(
        "staff:user-clear-roles",
        kwargs={
            "username": user.username,
        },
    )


def test_user_get_staff_roles_url():
    user = UserFactory()

    url = user.get_staff_roles_url()

    assert url == reverse(
        "staff:user-role-list",
        kwargs={
            "username": user.username,
        },
    )


def test_user_get_logs_url():
    user = UserFactory()

    url = user.get_logs_url()

    assert url == reverse("user-event-log", kwargs={"username": user.username})


def test_user_get_staff_url():
    user = UserFactory()

    url = user.get_staff_url()

    assert url == reverse(
        "staff:user-detail",
        kwargs={
            "username": user.username,
        },
    )


def test_user_fullname():
    assert UserFactory(fullname="first last", username="test").fullname == "first last"
    assert UserFactory(username="username", fullname="username").fullname == "username"


def test_user_rotate_token(freezer):
    user = UserFactory()

    assert user.pat_token is None
    assert user.pat_expires_at is None

    # shift time to a date in the past
    freezer.move_to("2022-04-07")

    # set the user's pat_token and pat_expires_at
    token = user.rotate_token()

    # check the unhashed token has the pat_expires_at included
    assert token.endswith(user.pat_expires_at.date().isoformat())

    expires_at1 = user.pat_expires_at
    token1 = user.pat_token

    assert expires_at1
    assert token1

    # shift time forward a couple of days and update pat_* fields
    freezer.move_to("2022-04-09")
    user.rotate_token()

    assert user.pat_expires_at > expires_at1
    assert user.pat_token != token1


def test_user_valid_pat_success():
    user = UserFactory()
    token = user.rotate_token()

    assert user.has_valid_pat(token)


def test_user_valid_pat_with_empty_token():
    user = UserFactory()

    assert not user.has_valid_pat("")
    assert not user.has_valid_pat(None)


def test_user_valid_pat_with_expired_token(freezer):
    user = UserFactory()
    token = user.rotate_token()
    user.pat_expires_at = timezone.now() - timedelta(days=1)
    user.save()

    assert not user.has_valid_pat(token)


def test_user_valid_pat_with_invalid_token():
    user = UserFactory()
    user.rotate_token()

    assert not user.has_valid_pat("invalid")


def test_user_ordering():
    # fullname has precedence over usename.
    user2 = UserFactory(fullname="alice", username="c")
    # Case-insensitive on fullname
    user3 = UserFactory(fullname="Charlie", username="e")
    user4 = UserFactory(fullname="bob", username="d")
    # fullname has precedence over username.
    user5 = UserFactory(fullname="Dino", username=" ")
    user6 = UserFactory(fullname="Alice", username="CC")

    users = User.objects.all()
    assert list(users) == [user2, user6, user4, user3, user5]


def test_normalize_username_unicode():
    assert normalize_username_unicode("Ⅳan") == "IVan"


def test_create_user():
    """Test the UserManager.create manager method."""
    username = "Ⅳan"  # Note initial unicode character.
    email = "tEsT@example.com"  # Note uppercase characters.
    password = "hunter2"
    fullname = "Test user"
    user = User.objects.create(
        username=username,
        email=email,
        password=password,
        fullname=fullname,
    )

    # Username unicode gets normalized.
    assert user.username == "IVan"
    # E-mail gets normalized by lower-casing.
    assert user.email == "test@example.com"
    # Password is not stored in plaintext.
    assert user.password != password


def test_user_fullname_non_blank():
    """Test the non-blank constraint on User.fullname"""
    with pytest.raises(IntegrityError):
        u = User(username="foo", email="foo@example.com", fullname="")
        u.save()


def test_queryset_with_permission(user_with_fake_role_factory):
    """Test that User.objects.with_permission returns right users."""
    fake_permission = "foo"
    user_with_permission0 = user_with_fake_role_factory(permission=fake_permission)
    user_with_permission1 = user_with_fake_role_factory(permission=fake_permission)
    UserFactory.create_batch(3)

    copilots = User.objects.with_permission(permission=fake_permission)
    assert set(copilots) == {user_with_permission0, user_with_permission1}


def test_potential_copilots(user_with_fake_role_factory):
    """Test that User.objects.potential_copilots returns right users."""
    fake_permission = "copilot_test_permission"
    copilot0 = user_with_fake_role_factory(permission=fake_permission)
    copilot1 = user_with_fake_role_factory(permission=fake_permission)
    UserFactory.create_batch(3)

    copilots = User.objects.potential_copilots(copilot_permission=fake_permission)
    assert set(copilots) == {copilot0, copilot1}


def test_user_display_name():
    user = UserFactory(fullname="first last", username="test")
    assert user.display_name == "first last (test)"


def test_github_id_no_social_auth():
    user = UserFactory(fullname="first last", username="test")
    assert not user.uses_social_auth
    with pytest.raises(UserSocialAuth.DoesNotExist):
        _user = user.github_id


def test_github_id():
    user_social_auth = UserSocialAuthFactory()
    user = user_social_auth.user
    assert user.github_id == f"gh_{user_social_auth.uid}"


def test_github_id_no_github_provider():
    user_social_auth = UserSocialAuthFactory(provider="other")
    user = user_social_auth.user
    assert user.uses_social_auth
    with pytest.raises(UserSocialAuth.DoesNotExist):
        _user = user.github_id
