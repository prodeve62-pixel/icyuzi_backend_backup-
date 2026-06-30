from django.contrib import admin
from django.utils.html import format_html
from .models import AgentApplication, AgentReferral


@admin.register(AgentApplication)
class AgentApplicationAdmin(admin.ModelAdmin):
    list_display = ['full_name', 'email', 'phone', 'district', 'education_level', 'application_status', 'submitted_at']
    list_filter = ['application_status', 'education_level', 'gender', 'sales_experience', 'tech_skill_level']
    search_fields = ['full_name', 'email', 'phone', 'national_id', 'district']
    readonly_fields = ['application_id', 'submitted_at', 'updated_at', 'cv_link', 'photo_link', 'id_link', 'payment_link']
    ordering = ['-submitted_at']
    date_hierarchy = 'submitted_at'
    list_per_page = 25

    fieldsets = (
        ('Status', {'fields': ('application_status', 'admin_notes', 'reviewed_by', 'agent_user')}),
        ('Personal Info', {'fields': ('application_id', 'full_name', 'national_id', 'date_of_birth', 'gender', 'phone', 'whatsapp', 'email')}),
        ('Location', {'fields': ('province', 'district', 'sector', 'cell', 'village')}),
        ('Education', {'fields': ('education_level', 'school_name', 'course', 'graduation_year')}),
        ('Experience', {'fields': ('sales_experience', 'field_agent_experience', 'experience_description')}),
        ('Documents', {'fields': ('cv_link', 'photo_link', 'id_link')}),
        ('Knowledge Test', {'fields': ('q1', 'q2', 'q3', 'q4', 'q5', 'q6', 'q7', 'smartphone_owner', 'marketplace_experience', 'tech_skill_level')}),
        ('Payment', {'fields': ('payment_phone', 'payment_transaction_id', 'payment_link')}),
        ('Timestamps', {'fields': ('submitted_at', 'updated_at')}),
    )

    def cv_link(self, obj):
        if obj.cv_file:
            return format_html('<a href="{}" target="_blank">📄 View CV</a>', obj.cv_file.url)
        return '—'
    cv_link.short_description = 'CV (optional)'

    def photo_link(self, obj):
        if obj.photo:
            return format_html('<a href="{}" target="_blank"><img src="{}" style="max-height:100px;border-radius:4px"/></a>', obj.photo.url, obj.photo.url)
        return '—'
    photo_link.short_description = 'Passport Photo'

    def id_link(self, obj):
        if obj.national_id_file:
            return format_html('<a href="{}" target="_blank">🪪 View National ID</a>', obj.national_id_file.url)
        return '—'
    id_link.short_description = 'National ID Document'

    def payment_link(self, obj):
        if obj.payment_screenshot:
            return format_html('<a href="{}" target="_blank"><img src="{}" style="max-height:100px;border-radius:4px"/></a>', obj.payment_screenshot.url, obj.payment_screenshot.url)
        return '—'
    payment_link.short_description = 'Payment Screenshot'


@admin.register(AgentReferral)
class AgentReferralAdmin(admin.ModelAdmin):
    list_display = ['agent', 'referral_code', 'created_at']
    search_fields = ['agent__username', 'agent__email', 'referral_code']
    readonly_fields = ['referral_code', 'created_at']
