"""Template context processors for the accounts app."""


def unread_notifications(request):
    """Expose the unread notification count to every template (navbar bell).

    One indexed query per request for authenticated users; anonymous and
    request-less (e.g. management commands rendering templates) contexts
    get 0. Defensive against a mid-migrate DB.
    """
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {'unread_notifications': 0}
    try:
        return {'unread_notifications': user.notifications.filter(is_read=False).count()}
    except Exception:  # pragma: no cover — DB unavailable mid-migrate
        return {'unread_notifications': 0}
