from django.contrib import messages
from django.db import transaction
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.generic import (
    CreateView,
    DetailView,
    FormView,
    ListView,
    UpdateView,
    View,
)
from markdown import markdown

from applications.models import Application
from jobserver import html_utils
from jobserver.actions import project_members as members
from jobserver.actions import projects
from jobserver.auditing.presenters.lookup import get_presenter
from jobserver.authorization.decorators import has_permission, require_permission
from jobserver.authorization.permissions import Permission
from jobserver.authorization.utils import roles_for
from jobserver.models import AuditableEvent, Org, Project, ProjectMembership, User
from jobserver.models.project import ANY_IDENTIFIER_PATTERN

from ..forms import (
    ProjectAddMemberForm,
    ProjectCreateForm,
    ProjectEditForm,
    ProjectLinkApplicationForm,
    ProjectMembershipForm,
)
from ..querystring_tools import get_next_url
from .qwargs_tools import qwargs


@method_decorator(require_permission(Permission.PROJECT_CREATE), name="dispatch")
class ProjectCreate(CreateView):
    """Create a new Project instance."""

    model = Project
    form_class = ProjectCreateForm
    template_name = "staff/project/create.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "can_create_org": has_permission(
                user=self.request.user, permission=Permission.ORG_CREATE
            ),
            "number_field_regex": ANY_IDENTIFIER_PATTERN,
        }

    def get_initial(self):
        initial = super().get_initial()

        if org_slug := self.request.GET.get("org-slug"):
            try:
                initial["orgs"] = Org.objects.get(slug=org_slug)
            except Org.DoesNotExist:
                pass

        return initial

    def form_valid(self, form):
        data = form.cleaned_data
        project = projects.add(
            by=self.request.user,
            name=data["name"],
            number=data["number"],
            orgs=[data["orgs"]],
            copilot=data.get("copilot"),
        )
        return redirect(reverse("staff:project-created", kwargs={"slug": project.slug}))


@method_decorator(require_permission(Permission.PROJECT_CREATE), name="dispatch")
class ProjectCreated(DetailView):
    """Display confirmation page following new Project creation."""

    model = Project
    template_name = "staff/project/created.html"


@method_decorator(
    require_permission(Permission.USER_EDIT_PROJECT_ROLES), name="dispatch"
)
class ProjectAddMember(FormView):
    form_class = ProjectAddMemberForm
    template_name = "staff/project/membership_create.html"

    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, slug=self.kwargs["slug"])

        return super().dispatch(request, *args, **kwargs)

    @transaction.atomic()
    def form_valid(self, form):
        for user in form.cleaned_data["users"]:
            members.add(
                project=self.project,
                user=user,
                roles=form.cleaned_data["roles"],
                by=self.request.user,
            )

        return redirect(self.project.get_staff_url())

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "project": self.project,
        }

    def get_form_kwargs(self):
        members = self.project.members.values_list("pk", flat=True)
        return super().get_form_kwargs() | {
            "available_roles": roles_for(ProjectMembership),
            "users": User.objects.exclude(pk__in=members),
        }

    def get_initial(self):
        return super().get_initial() | {
            "users": self.project.members.values_list("pk", flat=True),
        }


@method_decorator(require_permission(Permission.STAFF_AREA_ACCESS), name="dispatch")
class ProjectAuditLog(ListView):
    paginate_by = 25
    template_name = "staff/project/audit_log.html"

    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, slug=self.kwargs["slug"])

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        events = self.get_queryset()
        presentable_events = [get_presenter(e)(event=e) for e in events]

        types = AuditableEvent.get_types(prefix="project_member")

        # Note: we're passing in presentable_events here to override the use of
        # self.object_list which is an iterable of AuditableEvents, but we're
        # going to be using presentable_events in the template so we want to
        # paginate on those instead.
        return super().get_context_data(object_list=presentable_events, **kwargs) | {
            "events": presentable_events,
            "project": self.project,
            "types": types,
        }

    def get_queryset(self):
        qs = AuditableEvent.objects.filter(
            parent_model=Project._meta.label, parent_id=str(self.project.pk)
        ).order_by("-created_at", "-pk")

        if types := self.request.GET.getlist("types"):
            qs = qs.filter(type__in=types)

        return qs.distinct()


@method_decorator(require_permission(Permission.STAFF_AREA_ACCESS), name="dispatch")
class ProjectDetail(DetailView):
    model = Project
    template_name = "staff/project/detail.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "application": self.object.applications.first(),
            "memberships": self.object.memberships.select_related("user").order_by(
                Lower("user__username")
            ),
            "orgs": self.object.orgs.order_by(Lower("name")),
            "redirects": self.object.redirects.order_by("old_url"),
            "status_description_html": html_utils.clean_html(
                markdown(self.object.status_description)
            ),
            "user_can_link_applications": has_permission(
                self.request.user, Permission.PROJECT_LINK_TO_APPLICATION
            ),
            "workspaces": self.object.workspaces.order_by("name"),
            "user_can_edit_members": has_permission(
                self.request.user, Permission.USER_EDIT_PROJECT_ROLES
            ),
        }


@method_decorator(require_permission(Permission.STAFF_AREA_ACCESS), name="dispatch")
class ProjectEdit(UpdateView):
    form_class = ProjectEditForm
    model = Project
    template_name = "staff/project/edit.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "user_can_link_applications": has_permission(
                self.request.user, Permission.PROJECT_LINK_TO_APPLICATION
            ),
        }

    @transaction.atomic()
    def form_valid(self, form):
        project = projects.edit(
            by=self.request.user,
            project=self.get_object(),
            fields=form.cleaned_data,
        )

        return redirect(project.get_staff_url())


@method_decorator(
    require_permission(Permission.PROJECT_LINK_TO_APPLICATION), name="dispatch"
)
class ProjectLinkApplication(UpdateView):
    form_class = ProjectLinkApplicationForm
    model = Project
    template_name = "staff/project/link_application.html"

    def form_valid(self, form):
        application = form.cleaned_data["application"]

        self.object.applications.add(application)
        self.object.save()

        return redirect(self.object.get_staff_url())

    def get_context_data(self, **kwargs):
        # get applications that we can consider done, or at least not clearly
        # not-done
        ignored_statuses = [
            Application.Statuses.ONGOING,
            Application.Statuses.REJECTED,
        ]
        applications = (
            Application.objects.filter(project=None)
            .exclude(status__in=ignored_statuses)
            .select_related("created_by")
            .order_by("-created_at")
        )

        return super().get_context_data(**kwargs) | {
            "applications": applications,
        }


@method_decorator(require_permission(Permission.STAFF_AREA_ACCESS), name="dispatch")
class ProjectList(ListView):
    queryset = Project.objects.all().order_by_project_identifier()
    paginate_by = 25
    template_name = "staff/project/list.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "orgs": Org.objects.order_by(Lower("name")),
            "q": self.request.GET.get("q", ""),
            "can_create_project": has_permission(
                self.request.user, Permission.PROJECT_CREATE
            ),
        }

    def get_queryset(self):
        qs = super().get_queryset()

        if q := self.request.GET.get("q"):
            fields = [
                "name",
                "number",
            ]
            qs = qs.filter(qwargs(fields, q))

        if orgs := self.request.GET.getlist("orgs"):
            qs = qs.filter(orgs__slug__in=orgs)

        return qs.distinct()


@method_decorator(
    require_permission(Permission.USER_EDIT_PROJECT_ROLES), name="dispatch"
)
class ProjectMembershipEdit(UpdateView):
    context_object_name = "membership"
    form_class = ProjectMembershipForm
    model = ProjectMembership
    template_name = "staff/project/membership_edit.html"

    def form_valid(self, form):
        members.update_roles(
            membership=self.object,
            by=self.request.user,
            roles=form.cleaned_data["roles"],
        )

        return redirect(
            get_next_url(self.request.GET, self.object.project.get_staff_url())
        )

    def get_form_kwargs(self, **kwargs):
        kwargs = super().get_form_kwargs(**kwargs)

        # ProjectMembershipForm isn't a ModelForm so don't pass instance to it
        del kwargs["instance"]

        kwargs["available_roles"] = roles_for(ProjectMembership)

        return kwargs

    def get_initial(self):
        return super().get_initial() | {
            "roles": self.object.roles,
        }

    def get_object(self):
        return get_object_or_404(
            ProjectMembership,
            project__slug=self.kwargs["slug"],
            pk=self.kwargs["pk"],
        )


@method_decorator(
    require_permission(Permission.USER_EDIT_PROJECT_ROLES), name="dispatch"
)
class ProjectMembershipRemove(View):
    def post(self, request, *args, **kwargs):
        membership = get_object_or_404(
            ProjectMembership, project__slug=self.kwargs["slug"], pk=self.kwargs["pk"]
        )

        members.remove(membership=membership, by=self.request.user)

        messages.success(
            request,
            f"Removed {membership.user.username} from {membership.project.full_title}",
        )

        return redirect(
            get_next_url(self.request.GET, membership.project.get_staff_url())
        )
