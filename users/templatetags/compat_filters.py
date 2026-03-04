"""
Custom template tags to restore deprecated Django filters.
The 'length_is' filter was removed in Django 5.0+ but Jazzmin still uses it.
"""
from django import template

register = template.Library()


@register.filter(name='length_is')
def length_is(value, arg):
    """
    Return True if the value's length equals the argument.
    This filter was removed in Django 5.0 but is needed for Jazzmin compatibility.
    
    Usage: {{ value|length_is:"4" }}
    """
    try:
        return len(value) == int(arg)
    except (ValueError, TypeError):
        return False
