from django.db import models
from django.conf import settings
from django.utils import timezone


class AgentTerritory(models.Model):
    """
    Daily territory claim for a field agent.
    Each agent submits their working location for the day.
    The unique constraint on (location_name, date) prevents two agents
    from claiming the exact same area on the same day.
    """
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='territory_claims',
    )
    location_name = models.CharField(max_length=255)
    date = models.DateField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_territories'
        constraints = [
            models.UniqueConstraint(
                fields=['location_name', 'date'],
                name='unique_territory_per_day',
            ),
        ]
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f"{self.agent.username} – {self.location_name} ({self.date})"
