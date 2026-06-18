import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("agents", "0005_alter_shopvisit_id_alter_territory_id"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AgentApplication",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("application_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("full_name", models.CharField(max_length=255)),
                ("national_id", models.CharField(max_length=50)),
                ("date_of_birth", models.DateField()),
                ("gender", models.CharField(choices=[("MALE", "Male"), ("FEMALE", "Female"), ("OTHER", "Other")], max_length=20)),
                ("phone", models.CharField(max_length=20)),
                ("whatsapp", models.CharField(max_length=20)),
                ("email", models.EmailField(max_length=254)),
                ("district", models.CharField(max_length=100)),
                ("sector", models.CharField(max_length=100)),
                ("cell", models.CharField(max_length=100)),
                ("village", models.CharField(max_length=100)),
                ("education_level", models.CharField(choices=[("PRIMARY", "Primary"), ("O_LEVEL", "O-Level"), ("A_LEVEL", "A-Level"), ("DIPLOMA", "Diploma"), ("BACHELOR", "Bachelor's Degree"), ("MASTER", "Master's Degree"), ("OTHER", "Other")], max_length=20)),
                ("school_name", models.CharField(max_length=255)),
                ("course", models.CharField(blank=True, default="", max_length=255)),
                ("graduation_year", models.PositiveIntegerField(blank=True, null=True)),
                ("sales_experience", models.BooleanField(default=False)),
                ("field_agent_experience", models.BooleanField(default=False)),
                ("experience_description", models.TextField(blank=True, default="")),
                ("cv_file", models.FileField(blank=True, null=True, upload_to="agent_applications/cv/")),
                ("photo", models.ImageField(blank=True, null=True, upload_to="agent_applications/photos/")),
                ("national_id_file", models.FileField(blank=True, null=True, upload_to="agent_applications/id/")),
                ("q1", models.TextField()),
                ("q2", models.TextField()),
                ("q3", models.TextField()),
                ("q4", models.TextField()),
                ("q5", models.TextField()),
                ("q6", models.TextField()),
                ("q7", models.TextField()),
                ("smartphone_owner", models.BooleanField(default=False)),
                ("marketplace_experience", models.BooleanField(default=False)),
                ("tech_skill_level", models.CharField(choices=[("BEGINNER", "Beginner"), ("INTERMEDIATE", "Intermediate"), ("ADVANCED", "Advanced")], default="BEGINNER", max_length=20)),
                ("payment_transaction_id", models.CharField(max_length=100)),
                ("payment_screenshot", models.ImageField(blank=True, null=True, upload_to="agent_applications/payment/")),
                ("application_status", models.CharField(choices=[("PENDING", "Pending"), ("UNDER_REVIEW", "Under Review"), ("APPROVED", "Approved"), ("REJECTED", "Rejected"), ("TRAINED", "Trained"), ("ACTIVE", "Active Agent")], default="PENDING", max_length=20)),
                ("admin_notes", models.TextField(blank=True, default="")),
                ("submitted_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="reviewed_applications", to=settings.AUTH_USER_MODEL)),
                ("agent_user", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="agent_application", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "agent_applications",
                "ordering": ["-submitted_at"],
            },
        ),
        migrations.CreateModel(
            name="AgentReferral",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("referral_code", models.CharField(max_length=20, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("agent", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="referral_profile", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "agent_referrals",
            },
        ),
    ]
