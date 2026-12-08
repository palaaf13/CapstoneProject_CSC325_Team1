from django.utils.functional import SimpleLazyObject

from . import services


def notification_count(request):
    """The top bar's count. Lazy, so pages that never show it never query."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"notification_count": 0}
    return {"notification_count": SimpleLazyObject(lambda: services.unread_count(user))}
