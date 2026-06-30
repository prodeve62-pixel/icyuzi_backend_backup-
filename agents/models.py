import uuid
import secrets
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
    notes = models.TextField(blank=True, default='')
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


class Territory(models.Model):
    """
    A named physical territory (building or area) where agents visit shops.
    Admins create and manage territories; agents read them.
    """
    BUILDING = 'BUILDING'
    AREA = 'AREA'
    TYPE_CHOICES = [
        (BUILDING, 'Building'),
        (AREA, 'Area'),
    ]

    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=AREA)
    city_or_district = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_territory_definitions'
        ordering = ['city_or_district', 'name']

    def __str__(self):
        return f"{self.name} ({self.city_or_district})"


class ShopVisit(models.Model):
    """
    Tracks an agent's visit (or planned visit) to a specific shop inside a territory.
    The unique_together constraint on (territory, floor, shop_number_or_name) prevents
    two agents from visiting the same physical shop unit.
    """
    PENDING = 'PENDING'
    ONBOARDED = 'ONBOARDED'
    REJECTED = 'REJECTED'
    FOLLOW_UP = 'FOLLOW_UP'
    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (ONBOARDED, 'Onboarded'),
        (REJECTED, 'Rejected'),
        (FOLLOW_UP, 'Follow Up'),
    ]

    territory = models.ForeignKey(
        Territory,
        on_delete=models.CASCADE,
        related_name='shop_visits',
    )
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='shop_visits',
    )
    floor = models.CharField(max_length=50, null=True, blank=True)
    shop_number_or_name = models.CharField(max_length=255)
    scheduled_date = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'agent_shop_visits'
        unique_together = ('territory', 'floor', 'shop_number_or_name')
        ordering = ['-scheduled_date', '-created_at']

    def __str__(self):
        floor_str = f" floor {self.floor}" if self.floor else ""
        return f"{self.territory.name}{floor_str} – {self.shop_number_or_name} [{self.status}]"


class AgentCommission(models.Model):
    """
    Tracks whether an agent's commission for a specific vendor subscription
    has been paid out by the admin.

    One record per (agent, subscription) pair.  Records are created lazily
    the first time an admin views or processes payouts for that agent.
    """
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='commissions',
    )
    vendor = models.ForeignKey(
        'users.VendorProfile',
        on_delete=models.CASCADE,
        related_name='agent_commissions',
    )
    subscription = models.ForeignKey(
        'users.VendorSubscription',
        on_delete=models.CASCADE,
        related_name='agent_commissions',
    )
    # Commission amount in RWF as determined by COMMISSION_MAP at time of record creation
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_commissions'
        # Each subscription can only have one commission record per agent
        constraints = [
            models.UniqueConstraint(
                fields=['agent', 'subscription'],
                name='unique_commission_per_subscription',
            ),
        ]
        ordering = ['-created_at']

    def __str__(self):
        state = 'PAID' if self.is_paid else 'PENDING'
        return f"{self.agent.username} → {self.vendor.shop_name}: {self.amount} RWF [{state}]"


class AgentApplication(models.Model):
    PENDING = 'PENDING'
    UNDER_REVIEW = 'UNDER_REVIEW'
    APPROVED = 'APPROVED'
    REJECTED = 'REJECTED'
    TRAINED = 'TRAINED'
    ACTIVE = 'ACTIVE'
    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (UNDER_REVIEW, 'Under Review'),
        (APPROVED, 'Approved'),
        (REJECTED, 'Rejected'),
        (TRAINED, 'Trained'),
        (ACTIVE, 'Active Agent'),
    ]

    PRIMARY = 'PRIMARY'
    O_LEVEL = 'O_LEVEL'
    A_LEVEL = 'A_LEVEL'
    DIPLOMA = 'DIPLOMA'
    BACHELOR = 'BACHELOR'
    MASTER = 'MASTER'
    OTHER_EDU = 'OTHER'
    EDUCATION_CHOICES = [
        (PRIMARY, 'Primary'),
        (O_LEVEL, 'O-Level'),
        (A_LEVEL, 'A-Level'),
        (DIPLOMA, 'Diploma'),
        (BACHELOR, "Bachelor's Degree"),
        (MASTER, "Master's Degree"),
        (OTHER_EDU, 'Other'),
    ]

    TECH_BEGINNER = 'BEGINNER'
    TECH_INTERMEDIATE = 'INTERMEDIATE'
    TECH_ADVANCED = 'ADVANCED'
    TECH_CHOICES = [
        (TECH_BEGINNER, 'Beginner'),
        (TECH_INTERMEDIATE, 'Intermediate'),
        (TECH_ADVANCED, 'Advanced'),
    ]

    application_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    # Personal info
    full_name = models.CharField(max_length=255)
    national_id = models.CharField(max_length=50)
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=20, choices=[('MALE', 'Male'), ('FEMALE', 'Female'), ('OTHER', 'Other')])
    phone = models.CharField(max_length=20)
    whatsapp = models.CharField(max_length=20)
    email = models.EmailField()
    province = models.CharField(max_length=100, blank=True, default='')
    district = models.CharField(max_length=100)
    sector = models.CharField(max_length=100)
    cell = models.CharField(max_length=100)
    village = models.CharField(max_length=100)

    # Education
    education_level = models.CharField(max_length=20, choices=EDUCATION_CHOICES)
    school_name = models.CharField(max_length=255)
    course = models.CharField(max_length=255, blank=True, default='')
    graduation_year = models.PositiveIntegerField(null=True, blank=True)

    # Experience
    sales_experience = models.BooleanField(default=False)
    field_agent_experience = models.BooleanField(default=False)
    experience_description = models.TextField(blank=True, default='')

    # Documents (all optional — cv especially)
    cv_file = models.FileField(upload_to='agent_applications/cv/', null=True, blank=True)
    photo = models.ImageField(upload_to='agent_applications/photos/', null=True, blank=True)
    national_id_file = models.FileField(upload_to='agent_applications/id/', null=True, blank=True)

    # Knowledge test
    q1 = models.TextField()
    q2 = models.TextField()
    q3 = models.TextField()
    q4 = models.TextField()
    q5 = models.TextField()
    q6 = models.TextField()
    q7 = models.TextField()
    smartphone_owner = models.BooleanField(default=False)
    marketplace_experience = models.BooleanField(default=False)
    tech_skill_level = models.CharField(max_length=20, choices=TECH_CHOICES, default=TECH_BEGINNER)

    # Payment
    payment_phone = models.CharField(max_length=20, blank=True, default='')
    # Legacy: kept for historical applications submitted before the switch to phone-based proof.
    payment_transaction_id = models.CharField(max_length=100, blank=True, default='')
    payment_screenshot = models.ImageField(upload_to='agent_applications/payment/', null=True, blank=True)

    # Admin
    application_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING)
    admin_notes = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='reviewed_applications',
    )
    agent_user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='agent_application',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'agent_applications'
        ordering = ['-submitted_at']

    def __str__(self):
        return f"{self.full_name} – {self.application_status} ({self.submitted_at.date()})"


class AgentReferral(models.Model):
    """Unique referral code for each active agent, with commission aggregates."""
    agent = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='referral_profile',
    )
    referral_code = models.CharField(max_length=20, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_referrals'

    def outstanding_balance(self):
        from .models import AgentCommission
        commissions = AgentCommission.objects.filter(agent=self.agent)
        earned = sum(c.amount for c in commissions)
        paid = sum(c.amount for c in commissions if c.is_paid)
        return earned - paid

    @staticmethod
    def generate_code():
        return 'ICY-' + secrets.token_hex(4).upper()

    def __str__(self):
        return f"{self.agent.username} [{self.referral_code}]"
