from django import template
from apps.common.permissions import has_role, can_manage_data, can_view_all

register = template.Library()

@register.simple_tag(takes_context=True)
def access_flags(context):
    user = context["request"].user
    return {"read": has_role(user, "Владелец данных", "Data Steward", "Администратор", "Аудитор"),
            "write": can_manage_data(user), "upload": has_role(user, "Владелец данных", "Data Steward", "Администратор"),
            "admin": has_role(user, "Администратор"), "all": can_view_all(user)}
