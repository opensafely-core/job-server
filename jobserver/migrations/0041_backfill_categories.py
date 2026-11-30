from django.db import migrations


def backfill_project_categories(apps, schema_editor):
    """Fill any `unknown` project category with a specific one, based on the
    project identifier.

    Project category was initially populated as `unknown` when adding the
    category field. Now that all projects have a number, we can derive the
    category from the number. This will let us remove the unknown category
    later."""
    Project = apps.get_model("jobserver", "Project")

    # It will be simpler to hardcode how the project categories work at the
    # point in time this migration targets than trying to use model code.
    unknown_category_projects = Project.objects.filter(category="unknown")

    for project in unknown_category_projects:
        if project.number.isdigit():
            project.category = "legacy_approved"
        elif project.number.startswith("POS-"):
            project.category = "approved"
        elif project.number.startswith("INTERNAL-"):
            project.category = "internal"
        elif project.number.startswith("LEGACY-"):
            project.category = "legacy"
        else:
            message = f"Unexpected project number: {project.number}"
            raise ValueError(message)
        project.save()


class Migration(migrations.Migration):
    dependencies = [
        ("jobserver", "0040_alter_project_copilot"),
    ]

    operations = [
        migrations.RunPython(backfill_project_categories, migrations.RunPython.noop),
    ]
