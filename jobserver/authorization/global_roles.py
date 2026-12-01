from ..models import ProjectMembership, User
from .utils import roles_for


# Not included in __init__ to avoid circular import problems.

# A global role can be assigned to a User independently of ProjectMembership.
# It either does not relate to Projects or grants permissions across ALL projects.

GLOBAL_ROLES = roles_for(User)
# Note that these are the str display names, not the class names
GLOBAL_ROLE_NAMES = [role.display_name for role in GLOBAL_ROLES]

PROJECT_ROLES = roles_for(ProjectMembership)
ALL_ROLES = set(GLOBAL_ROLES).union(set(PROJECT_ROLES))
