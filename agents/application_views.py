import csv
import datetime
import re
import threading
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from users.permissions import IsAdminRole
from .models import AgentApplication, AgentReferral, AgentCommission

User = get_user_model()


def _send_async(subject, body, to):
    def _run():
        try:
            send_mail(subject, body, getattr(django_settings, 'DEFAULT_FROM_EMAIL', 'noreply@icyuzi.rw'), [to], fail_silently=True)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


@api_view(['POST'])
@permission_classes([AllowAny])
@parser_classes([MultiPartParser, FormParser])
def submit_application(request):
    """Public: submit a field agent application."""
    d = request.data
    required = ['full_name', 'national_id', 'date_of_birth', 'gender', 'phone',
                'whatsapp', 'email', 'district', 'sector', 'cell', 'village',
                'education_level', 'school_name', 'q1', 'q2', 'q3', 'q4', 'q5',
                'q6', 'q7', 'tech_skill_level', 'payment_phone']
    missing = [f for f in required if not d.get(f)]
    if missing:
        return Response({'error': f'Missing required fields: {", ".join(missing)}'}, status=400)

    # ── Data validation (mirrors the frontend checks; enforced here too) ──
    phone_re = re.compile(r'^07[2389]\d{7}$')          # 10 digits, 072/073/078/079
    email_re = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
    errors = []

    for label, key in (('Phone number', 'phone'), ('WhatsApp number', 'whatsapp'),
                       ('Payment phone', 'payment_phone')):
        if not phone_re.match(str(d.get(key, '')).strip()):
            errors.append(f'{label} must be 10 digits starting with 078, 079, 072 or 073.')

    if not re.fullmatch(r'\d{16}', str(d.get('national_id', '')).strip()):
        errors.append('National ID must be exactly 16 digits.')

    if not email_re.match(str(d.get('email', '')).strip()):
        errors.append('Please enter a valid email address.')

    try:
        dob = datetime.date.fromisoformat(str(d.get('date_of_birth')).strip())
        today = datetime.date.today()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if dob > today or age < 18:
            errors.append('Applicant must be at least 18 years old.')
    except (ValueError, TypeError):
        errors.append('Please enter a valid date of birth.')

    grad_year = d.get('graduation_year')
    if grad_year:
        try:
            gy = int(grad_year)
            if gy < 1990 or gy > 2030:
                errors.append('Graduation year must be between 1990 and 2030.')
        except (ValueError, TypeError):
            errors.append('Please enter a valid graduation year.')

    if errors:
        return Response({'error': ' '.join(errors)}, status=400)

    def _bool(val):
        return val in ('true', 'True', True, '1', 1, 'yes', 'Yes')

    try:
        app = AgentApplication.objects.create(
            full_name=d['full_name'],
            national_id=d['national_id'],
            date_of_birth=d['date_of_birth'],
            gender=d['gender'],
            phone=d['phone'],
            whatsapp=d['whatsapp'],
            email=d['email'],
            province=d.get('province', ''),
            district=d['district'],
            sector=d['sector'],
            cell=d['cell'],
            village=d['village'],
            education_level=d['education_level'],
            school_name=d['school_name'],
            course=d.get('course', ''),
            graduation_year=d.get('graduation_year') or None,
            sales_experience=_bool(d.get('sales_experience')),
            field_agent_experience=_bool(d.get('field_agent_experience')),
            experience_description=d.get('experience_description', ''),
            cv_file=request.FILES.get('cv_file'),  # optional
            photo=request.FILES.get('photo'),
            national_id_file=request.FILES.get('national_id_file'),
            q1=d['q1'], q2=d['q2'], q3=d['q3'], q4=d['q4'],
            q5=d['q5'], q6=d['q6'], q7=d['q7'],
            smartphone_owner=_bool(d.get('smartphone_owner')),
            marketplace_experience=_bool(d.get('marketplace_experience')),
            tech_skill_level=d.get('tech_skill_level', 'BEGINNER'),
            payment_phone=d['payment_phone'],
            payment_transaction_id=d.get('payment_transaction_id', ''),
            payment_screenshot=request.FILES.get('payment_screenshot'),
        )
    except Exception as e:
        return Response({'error': str(e)}, status=400)

    _send_async(
        'Application Received – Icyuzi Market Field Agent',
        f"Dear {app.full_name},\n\nYour application (ID: {app.application_id}) has been received.\n\nWe will review it and contact you within 5–7 business days.\n\nBest regards,\nIcyuzi Market Team",
        app.email,
    )
    return Response({'message': 'Application submitted successfully.', 'application_id': str(app.application_id)}, status=201)


@api_view(['GET'])
@permission_classes([IsAdminRole])
def application_list(request):
    """Admin: list applications with search/filter + stats."""
    qs = AgentApplication.objects.select_related('reviewed_by').all()

    status_f = request.query_params.get('status')
    if status_f:
        qs = qs.filter(application_status=status_f)

    search = request.query_params.get('search', '').strip()
    if search:
        qs = qs.filter(
            Q(full_name__icontains=search) | Q(email__icontains=search) |
            Q(phone__icontains=search) | Q(national_id__icontains=search) |
            Q(district__icontains=search)
        )

    all_apps = AgentApplication.objects.all()
    stats = {
        'total': all_apps.count(),
        'pending': all_apps.filter(application_status='PENDING').count(),
        'under_review': all_apps.filter(application_status='UNDER_REVIEW').count(),
        'approved': all_apps.filter(application_status='APPROVED').count(),
        'rejected': all_apps.filter(application_status='REJECTED').count(),
        'trained': all_apps.filter(application_status='TRAINED').count(),
        'active': all_apps.filter(application_status='ACTIVE').count(),
    }

    results = [{
        'id': a.id,
        'application_id': str(a.application_id),
        'full_name': a.full_name,
        'email': a.email,
        'phone': a.phone,
        'whatsapp': a.whatsapp,
        'district': a.district,
        'education_level': a.education_level,
        'sales_experience': a.sales_experience,
        'tech_skill_level': a.tech_skill_level,
        'payment_phone': a.payment_phone,
        'payment_transaction_id': a.payment_transaction_id,
        'application_status': a.application_status,
        'submitted_at': a.submitted_at.isoformat(),
        'reviewed_by': a.reviewed_by.get_full_name() if a.reviewed_by else None,
    } for a in qs]

    return Response({'results': results, 'stats': stats})


@api_view(['GET'])
@permission_classes([IsAdminRole])
def application_detail(request, pk):
    """Admin: full application detail including all answers and document URLs."""
    try:
        app = AgentApplication.objects.select_related('reviewed_by', 'agent_user').get(pk=pk)
    except AgentApplication.DoesNotExist:
        return Response({'error': 'Not found'}, status=404)

    def file_url(f):
        if not f:
            return None
        try:
            return request.build_absolute_uri(f.url)
        except Exception:
            return None

    return Response({
        'id': app.id,
        'application_id': str(app.application_id),
        'full_name': app.full_name,
        'national_id': app.national_id,
        'date_of_birth': str(app.date_of_birth),
        'gender': app.gender,
        'phone': app.phone,
        'whatsapp': app.whatsapp,
        'email': app.email,
        'province': app.province,
        'district': app.district,
        'sector': app.sector,
        'cell': app.cell,
        'village': app.village,
        'education_level': app.education_level,
        'school_name': app.school_name,
        'course': app.course,
        'graduation_year': app.graduation_year,
        'sales_experience': app.sales_experience,
        'field_agent_experience': app.field_agent_experience,
        'experience_description': app.experience_description,
        'cv_file': file_url(app.cv_file),
        'photo': file_url(app.photo),
        'national_id_file': file_url(app.national_id_file),
        'q1': app.q1, 'q2': app.q2, 'q3': app.q3, 'q4': app.q4,
        'q5': app.q5, 'q6': app.q6, 'q7': app.q7,
        'smartphone_owner': app.smartphone_owner,
        'marketplace_experience': app.marketplace_experience,
        'tech_skill_level': app.tech_skill_level,
        'payment_phone': app.payment_phone,
        'payment_transaction_id': app.payment_transaction_id,
        'payment_screenshot': file_url(app.payment_screenshot),
        'application_status': app.application_status,
        'admin_notes': app.admin_notes,
        'reviewed_by': app.reviewed_by.get_full_name() if app.reviewed_by else None,
        'agent_user_id': app.agent_user_id,
        'submitted_at': app.submitted_at.isoformat(),
        'updated_at': app.updated_at.isoformat(),
    })


@api_view(['PATCH'])
@permission_classes([IsAdminRole])
def update_application_status(request, pk):
    """Admin: update application status and notes."""
    try:
        app = AgentApplication.objects.get(pk=pk)
    except AgentApplication.DoesNotExist:
        return Response({'error': 'Not found'}, status=404)

    new_status = request.data.get('application_status')
    admin_notes = request.data.get('admin_notes')

    valid = [s[0] for s in AgentApplication.STATUS_CHOICES]
    if new_status and new_status not in valid:
        return Response({'error': f'Invalid status. Valid: {valid}'}, status=400)

    if new_status:
        old_status = app.application_status
        app.application_status = new_status
        # Send email on every meaningful status transition
        if new_status == AgentApplication.UNDER_REVIEW and old_status != AgentApplication.UNDER_REVIEW:
            _send_async(
                'Your Application is Under Review – Icyuzi Market',
                f"Dear {app.full_name},\n\nYour application to become an Icyuzi Market Field Agent is currently being reviewed by our team.\n\nApplication ID: {app.application_id}\n\nWe will contact you with our decision within 3–5 business days.\n\nThank you for your patience.\n\nIcyuzi Market Team",
                app.email,
            )
        elif new_status == AgentApplication.APPROVED and old_status != AgentApplication.APPROVED:
            _send_async(
                'Congratulations! Your Agent Application is Approved – Icyuzi Market',
                f"Dear {app.full_name},\n\nYour application to become an Icyuzi Market Field Agent has been APPROVED!\n\nNext Steps:\n- You will receive training details shortly.\n- Once trained, your agent account will be activated.\n- Earn 1,000 RWF per approved vendor you recruit.\n\nWelcome to the team!\n\nIcyuzi Market Team",
                app.email,
            )
        elif new_status == AgentApplication.REJECTED and old_status != AgentApplication.REJECTED:
            notes_text = f'\n\nFeedback: {admin_notes}' if admin_notes else ''
            _send_async(
                'Icyuzi Market Agent Application – Update',
                f"Dear {app.full_name},\n\nThank you for your interest. After careful review, your application was not successful at this time.{notes_text}\n\nYou are welcome to reapply in the future.\n\nIcyuzi Market Team",
                app.email,
            )
        elif new_status == AgentApplication.TRAINED and old_status != AgentApplication.TRAINED:
            _send_async(
                'Training Complete – Icyuzi Market Agent',
                f"Dear {app.full_name},\n\nYou have been marked as trained. Your agent account is being set up and you will receive login credentials shortly.\n\nIcyuzi Market Team",
                app.email,
            )

    if admin_notes is not None:
        app.admin_notes = admin_notes
    app.reviewed_by = request.user
    app.save()

    return Response({'message': 'Application updated.', 'application_status': app.application_status, 'admin_notes': app.admin_notes})


@api_view(['POST'])
@permission_classes([IsAdminRole])
@transaction.atomic
def activate_agent(request, pk):
    """Admin: create agent user account for an approved/trained applicant."""
    try:
        app = AgentApplication.objects.get(pk=pk, application_status__in=[
            AgentApplication.APPROVED, AgentApplication.TRAINED
        ])
    except AgentApplication.DoesNotExist:
        return Response({'error': 'Application not found or not in approved/trained status'}, status=404)

    if app.agent_user_id:
        ref = AgentReferral.objects.filter(agent=app.agent_user).first()
        return Response({'error': 'Agent account already exists', 'referral_code': ref.referral_code if ref else None}, status=400)

    # Derive unique username
    base = ''.join(c for c in app.full_name.lower() if c.isalnum() or c == '.')[:20].replace(' ', '.')
    username = base or 'agent'
    counter = 1
    while User.objects.filter(username=username).exists():
        username = f"{base}{counter}"
        counter += 1

    import secrets as _secrets
    temp_password = _secrets.token_urlsafe(12)
    name_parts = app.full_name.strip().split()

    user = User.objects.create_user(
        username=username,
        email=app.email,
        password=temp_password,
        first_name=name_parts[0] if name_parts else '',
        last_name=' '.join(name_parts[1:]) if len(name_parts) > 1 else '',
        role='AGENT',
        phone_number=app.phone,
    )

    referral_code = AgentReferral.generate_code()
    while AgentReferral.objects.filter(referral_code=referral_code).exists():
        referral_code = AgentReferral.generate_code()
    AgentReferral.objects.create(agent=user, referral_code=referral_code)

    app.agent_user = user
    app.application_status = AgentApplication.ACTIVE
    app.save()

    _send_async(
        'Your Icyuzi Market Agent Account is Ready!',
        f"Dear {app.full_name},\n\nYour agent account has been created!\n\nLogin Details:\n  Username: {username}\n  Temporary Password: {temp_password}\n\nYour Referral Code: {referral_code}\n\nLogin at https://icyuzi.rw/auth/login and change your password.\nShare your referral code when registering vendors — you earn 1,000 RWF per approved vendor!\n\nIcyuzi Market Team",
        app.email,
    )

    return Response({'message': 'Agent account created.', 'username': username, 'referral_code': referral_code, 'agent_user_id': user.id}, status=201)


@api_view(['GET'])
@permission_classes([IsAdminRole])
def export_applications_csv(request):
    """Admin: export applications as CSV file."""
    qs = AgentApplication.objects.all()
    status_f = request.query_params.get('status')
    if status_f:
        qs = qs.filter(application_status=status_f)

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="agent_applications.csv"'
    writer = csv.writer(response)
    writer.writerow(['ID', 'Application ID', 'Full Name', 'Email', 'Phone', 'WhatsApp',
                     'National ID', 'DOB', 'Gender', 'Province', 'District', 'Sector', 'Cell', 'Village',
                     'Education', 'School', 'Sales Exp', 'Field Agent Exp', 'Smartphone',
                     'Tech Skill', 'Payment Phone', 'Payment Ref', 'Status', 'Submitted'])
    for a in qs:
        writer.writerow([a.id, str(a.application_id), a.full_name, a.email, a.phone, a.whatsapp,
                         a.national_id, a.date_of_birth, a.gender, a.province, a.district, a.sector, a.cell, a.village,
                         a.education_level, a.school_name, a.sales_experience, a.field_agent_experience,
                         a.smartphone_owner, a.tech_skill_level, a.payment_phone, a.payment_transaction_id,
                         a.application_status, a.submitted_at.strftime('%Y-%m-%d %H:%M')])
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def agent_referral_dashboard(request):
    """Agent: own referral and commission stats."""
    user = request.user
    if user.role != 'AGENT' and not (user.is_superuser or user.role == 'ADMIN'):
        return Response({'error': 'Forbidden'}, status=403)

    try:
        referral = AgentReferral.objects.get(agent=user)
    except AgentReferral.DoesNotExist:
        return Response({'error': 'Referral profile not found'}, status=404)

    commissions = AgentCommission.objects.filter(agent=user)
    total_earned = sum(c.amount for c in commissions)
    total_paid = sum(c.amount for c in commissions if c.is_paid)

    from users.models import VendorProfile
    registered = VendorProfile.objects.filter(onboarded_by=user).count()

    return Response({
        'referral_code': referral.referral_code,
        'vendors_registered': registered,
        'commission_earned': float(total_earned),
        'commission_paid': float(total_paid),
        'outstanding_balance': float(total_earned - total_paid),
    })
