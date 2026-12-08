import concurrent
import itertools
import operator

from django.core.exceptions import PermissionDenied
from django.db.models import Min, OuterRef, Subquery
from django.db.models.functions import Least, Lower
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.views.generic import ListView, UpdateView, View
from opentelemetry import context as otel_context
from opentelemetry import trace

from jobserver.actions import projects
from jobserver.utils import set_from_qs

from ..authorization import has_permission
from ..authorization.permissions import Permission
from ..github import GitHubError, _get_github_api
from ..models import (
    Job,
    JobRequest,
    Project,
    ProjectCategory,
    PublishRequest,
    Repo,
    Snapshot,
)


# Create a global threadpool for getting repos.  This lets us have a single
# pool across all requests and saves the overhead from setting up threads on
# each request.
repo_thread_pool = concurrent.futures.ThreadPoolExecutor(thread_name_prefix="get_repo")


class ProjectDetail(View):
    get_github_api = staticmethod(_get_github_api)
    tracer = trace.get_tracer_provider().get_tracer(__name__)

    def get(self, request, *args, **kwargs):
        project = get_object_or_404(Project, slug=self.kwargs["project_slug"])

        can_create_workspaces = has_permission(
            request.user, Permission.WORKSPACE_CREATE, project=project
        )

        can_manage_project = has_permission(
            request.user, Permission.PROJECT_MANAGE, project=project
        )

        can_view_workspace_statuses = (
            request.user.is_authenticated and request.user.has_any_roles
        )

        memberships = project.memberships.select_related("user").order_by(
            Lower("user__fullname"), "user__username"
        )
        workspaces = project.workspaces.select_related("repo").order_by(
            "is_archived", "name"
        )

        project_org_in_user_orgs = False
        if request.user.is_authenticated:
            project_orgs = set_from_qs(project.orgs.all())
            user_orgs = set_from_qs(request.user.orgs.all())
            project_org_in_user_orgs = bool(project_orgs & user_orgs)

        with self.tracer.start_as_current_span("first_job_ran_at"):
            job = (
                Job.objects.filter(job_request__workspace__project=project)
                .only("pk", "job_request_id", "created_at", "started_at")
                .annotate(first_run=Min(Least("started_at", "created_at")))
                .order_by("first_run")
                .first()
            )
            if job:
                first_job_ran_at = job.started_at or job.created_at
            else:
                first_job_ran_at = None

        with self.tracer.start_as_current_span("repos"):
            repos = Repo.objects.filter(workspaces__in=workspaces).distinct()

            all_repos = list(self.iter_repos(repos, otel_context.get_current()))

            private_repos = sorted(
                (r for r in all_repos if r["is_private"] or r["is_private"] is None),
                key=operator.itemgetter("name"),
            )
            public_repos = sorted(
                (r for r in all_repos if r["is_private"] is False),
                key=operator.itemgetter("name"),
            )

        # Some categories of project do not have a project purpose page. We
        # should explain their purpose and hide the project purpose link.
        if project.category == ProjectCategory.INTERNAL:
            display_category_banner = "internal"
        elif project.category == ProjectCategory.LEGACY:
            display_category_banner = "legacy"
        else:
            display_category_banner = None
        display_project_purpose_link = not bool(display_category_banner)

        context = {
            "can_create_workspaces": can_create_workspaces,
            "can_manage_project": can_manage_project,
            "can_view_workspace_statuses": can_view_workspace_statuses,
            "display_category_banner": display_category_banner,
            "display_project_purpose_link": display_project_purpose_link,
            "first_job_ran_at": first_job_ran_at,
            "memberships": memberships,
            "outputs": self.get_outputs(workspaces),
            "project": project,
            "private_repos": private_repos,
            "public_repos": public_repos,
            "project_org_in_user_orgs": project_org_in_user_orgs,
            "workspaces": workspaces,
        }

        return TemplateResponse(request, "project/detail.html", context=context)

    def get_outputs(self, workspaces):
        """
        Builds up a QuerySet of Snapshots (outputs) for the page

        We only want to show the most recent published Snapshot for each
        Workspace.
        """
        # build a Subquery to get the PK for the most recently published
        # Snapshot for each Workspace
        latest_snapshot_qs = (
            Snapshot.objects.filter(workspace_id=OuterRef("id"))
            .filter(publish_requests__decision=PublishRequest.Decisions.APPROVED)
            .order_by("-publish_requests__decision_at")
            .values("pk")[:1]
        )

        # annotate the subquery onto the Workspace QuerySet
        workspaces = workspaces.annotate(latest_snapshot=Subquery(latest_snapshot_qs))

        # build the QuerySet of Snapshots from the PKs annotated onto each Workspace
        snapshot_pks = workspaces.exclude(latest_snapshot=None).values_list(
            "latest_snapshot", flat=True
        )

        return (
            Snapshot.objects.filter(pk__in=snapshot_pks)
            .select_related("workspace", "workspace__project")
            .order_by("-publish_requests__decision_at")
        )

    def iter_repos(self, repos, ctx):
        def get_repo(repo, ctx):
            otel_context.attach(ctx)
            with self.tracer.start_as_current_span("get_repo"):
                try:
                    is_private = self.get_github_api().get_repo_is_private(
                        repo.owner, repo.name
                    )
                except GitHubError:
                    is_private = None
                span = trace.get_current_span()
                span.set_attribute("repo_owner", repo.owner)
                span.set_attribute("repo_name", repo.name)
                span.set_attribute("repo_is_private", is_private)

                return {
                    "name": repo.name,
                    "url": repo.url,
                    "is_private": is_private,
                }

        # use the threadpool to parallelise the repo requests
        try:
            yield from repo_thread_pool.map(
                get_repo, repos, itertools.repeat(ctx), timeout=30
            )
        except TimeoutError:
            yield {"name": "GitHub API Unavailable", "is_private": None, "url": ""}


class ProjectEdit(UpdateView):
    fields = [
        "status",
        "status_description",
    ]
    model = Project
    template_name = "project/edit.html"

    def form_valid(self, form):
        projects.edit(
            by=self.request.user,
            project=self.get_object(),
            fields=form.cleaned_data,
        )
        url = self.request.GET.get("next") or self.object.get_absolute_url()
        return redirect(url)

    def get_object(self):
        project = get_object_or_404(Project, slug=self.kwargs["project_slug"])

        if not has_permission(
            self.request.user, Permission.PROJECT_MANAGE, project=project
        ):
            raise PermissionDenied

        return project


class ProjectEventLog(ListView):
    paginate_by = 25
    template_name = "project/event_log.html"

    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, slug=self.kwargs["project_slug"])

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            "project": self.project,
        }

    def get_queryset(self):
        return (
            JobRequest.objects.with_started_at()
            .filter(workspace__project=self.project)
            .select_related("backend", "created_by", "workspace")
            .prefetch_related("workspace__project__orgs")
            .order_by("-pk")
        )
