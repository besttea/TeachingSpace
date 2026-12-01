"""Template filters for the examination app."""

from django import template

register = template.Library()


@register.filter
def stat_get(stats, key):
    """dict lookup with an empty-dict fallback (templates can't subscript)."""
    try:
        return stats.get(key) or {}
    except AttributeError:
        return {}
