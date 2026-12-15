"""New shops start on the template an admin marked as the default."""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@receiver(post_save, sender='users.VendorProfile')
def give_new_shop_the_default_template(sender, instance, created, **kwargs):
    if not created or kwargs.get('raw'):
        return
    from agents.backup_core import restore_in_progress
    if restore_in_progress():
        # A restore brings the shop's own assignment row from the backup.
        return
    from .services import assign_template, default_template, get_assignment
    try:
        template = default_template()
        if template and get_assignment(instance) is None:
            assign_template(instance, template)
    except Exception:  # noqa: BLE001 — a template must never block registration
        logger.exception('Could not give shop %s the default template', instance.pk)
