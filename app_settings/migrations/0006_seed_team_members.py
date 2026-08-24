"""Seed the six people the About page was already showing.

The team strip used to be a hardcoded `TEAM` array in the frontend's
about/page.js. Moving it into the database has to be seamless: the page reads
this table from the moment the frontend switch lands, so the rows must already
be here, in the same order, with the same photos.

Photo URLs are copied verbatim from the frontend array — the bucket filenames
are inconsistent about spacing and casing, and one of them contains the very
misspelling this migration fixes in the displayed name. Renaming a file in the
bucket is a separate, manual operation; a "tidied" URL here would just 404.
"""
from django.db import migrations

TEAM = [
    {
        'name': 'Nizeyimana Elie',
        'role_en': 'CEO & Founder',
        'role_rw': 'Umuyobozi Mukuru & Uwashinze',
        'photo_url': 'https://media.icyuzi.rw/team/nizeyimana%20elie%20%20%20CEO%20and%20Founder.png',
        'order': 0,
    },
    {
        'name': 'Nsengimana Olivier',
        'role_en': 'Chief Technology Officer',
        'role_rw': "Umuyobozi w'Ikoranabuhanga",
        'photo_url': 'https://media.icyuzi.rw/team/nsengimana%20olivier%20Chief%20Technology%20officer.png',
        'order': 1,
    },
    {
        # The bucket filename still says "nalain"; the person's name is Alain.
        'name': 'Ishimwe Alain Helton',
        'role_en': 'Chief Finance Officer',
        'role_rw': "Umuyobozi w'Imari",
        'photo_url': 'https://media.icyuzi.rw/team/ishimwe%20nalain%20helton%20%20chief%20finance%20.jpeg',
        'order': 2,
    },
    {
        'name': 'Muhimundu Immaculate',
        'role_en': 'Lawyer & Legal Counsel',
        'role_rw': "Umunyamategeko w'Ikigo",
        'photo_url': 'https://media.icyuzi.rw/team/MUHIMUNDU%20Immaculate%20%20Lawyer%20%26%20Legal%20Counsel.jpeg',
        'order': 3,
    },
    {
        'name': 'Ishimwe Fiston',
        'role_en': 'Marketing Officer',
        'role_rw': 'Ushinzwe Kwamamaza',
        'photo_url': 'https://media.icyuzi.rw/team/ishimwe%20fiston%20%20%20marketting%20officer.png',
        'order': 4,
    },
    {
        'name': 'Ahishakiye Alex',
        'role_en': 'Customer Support Officer',
        'role_rw': "Ushinzwe Serivisi z'Abakiriya",
        'photo_url': 'https://media.icyuzi.rw/team/ahishakiye%20alex%20Customer%20support%20officer.png',
        'order': 5,
    },
]


def seed(apps, schema_editor):
    TeamMember = apps.get_model('app_settings', 'TeamMember')
    for row in TEAM:
        # get_or_create, not create: re-running this on a database where an
        # admin already added someone must not duplicate them.
        TeamMember.objects.get_or_create(name=row['name'], defaults=row)


def unseed(apps, schema_editor):
    TeamMember = apps.get_model('app_settings', 'TeamMember')
    TeamMember.objects.filter(name__in=[r['name'] for r in TEAM]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('app_settings', '0005_team_member'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
