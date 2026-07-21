from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import User, VendorProfile, VendorSubscription, TargetedPremiumBrand, VendorSocialLink, UserSettings


class VendorSocialLinkInline(admin.TabularInline):
    model = VendorSocialLink
    extra = 0
    fields = ('platform', 'url', 'label', 'order')

class VendorProfileInline(admin.StackedInline):
    model = VendorProfile
    fk_name = 'user'   # VendorProfile now has two FKs to User (user + onboarded_by); be explicit
    can_delete = False
    verbose_name_plural = 'Vendor Profile'
    extra = 1
    show_change_link = True
    fields = (
        'shop_name', 'payment_phone', 'payment_name', 'address',
        'category', 'province', 'district', 'sector',
        'whatsapp_number', 'description_en', 'is_approved',
    )

class CustomUserAdmin(UserAdmin):
    inlines = (VendorProfileInline,)
    list_display = ('username', 'email', 'role', 'is_verified', 'is_staff')
    list_filter = ('role', 'is_verified', 'is_staff')
    # Inject is_verified and role into the Personal info fieldset so staff
    # can toggle the Verified badge and change a user's role from the edit form.
    fieldsets = (
        (None, {'fields': ('username', 'password')}),
        ('Personal info', {'fields': ('first_name', 'last_name', 'email', 'role', 'phone_number', 'payment_number', 'is_verified')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )

    # ── Add-user form (Add User → /admin/users/user/add/) ───────────────
    # The default UserAdmin.add_fieldsets only collects username + password1
    # + password2 — staff had to create an empty user then re-open it to set
    # role / email / phone, which both wasted time AND triggered the
    # IntegrityError that surfaced as "500 when adding a new user" (see
    # `get_inline_instances` below). Adding the personal-info fields here
    # means the add form is now self-sufficient.
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'password1', 'password2'),
        }),
        ('Personal info', {
            'classes': ('wide',),
            'fields': ('first_name', 'last_name', 'email', 'role', 'phone_number'),
        }),
    )

    # ── Suppress the VendorProfile inline on the add-user form ──────────
    # VendorProfile has NOT NULL columns (shop_name, payment_phone, address)
    # with no defaults. When an admin clicked "Add User" the inline rendered
    # with `extra=1`, and Django's formset validation tried to save the
    # empty inline row → IntegrityError → 500. The canonical Django pattern
    # is to hide the inline until the parent object actually exists; we
    # also only show it for vendor-role users so the change page for
    # admins / customers stays clean.
    def get_inline_instances(self, request, obj=None):
        if obj is None:
            return []  # add form — no inline yet
        # Only surface the VendorProfile inline on the change form for
        # users who are (or could be) vendors. Customers / admins shouldn't
        # see an empty vendor inline.
        if getattr(obj, 'role', None) not in {'VENDOR', 'ADMIN'}:
            return []
        return super().get_inline_instances(request, obj)


@admin.register(VendorSubscription)
class VendorSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('vendor', 'amount', 'status', 'start_date', 'end_date', 'created_at', 'is_active')
    list_filter = ('status', 'is_active', 'created_at')
    search_fields = ('vendor__shop_name', 'payment_reference')
    readonly_fields = ('created_at', 'updated_at', 'approved_by', 'approved_at')
    
    fieldsets = (
        ('Subscription Info', {
            'fields': ('vendor', 'package', 'amount', 'status', 'is_active')
        }),
        ('Payment Details', {
            'fields': ('payment_reference', 'payment_phone', 'payer_name', 'payment_message', 'payment_proof')
        }),
        ('Dates', {
            'fields': ('start_date', 'end_date', 'created_at', 'updated_at')
        }),
        ('Approval Info', {
            'fields': ('approved_by', 'approved_at')
        }),
    )
    
    actions = ['approve_subscriptions', 'reject_subscriptions']
    
    def approve_subscriptions(self, request, queryset):
        from django.db import close_old_connections
        close_old_connections()
        approved = 0
        for subscription in queryset.filter(status='PENDING'):
            subscription.approve(admin_user=request.user)
            approved += 1
        self.message_user(request, f'{approved} subscription(s) approved successfully.')
    approve_subscriptions.short_description = "Approve selected subscriptions"

    def reject_subscriptions(self, request, queryset):
        from django.db import close_old_connections
        close_old_connections()
        rejected = 0
        for subscription in queryset.filter(status='PENDING'):
            subscription.reject(admin_user=request.user)
            rejected += 1
        self.message_user(request, f'{rejected} subscription(s) rejected.')
    reject_subscriptions.short_description = "Reject selected subscriptions"


@admin.register(VendorProfile)
class VendorProfileAdmin(admin.ModelAdmin):
    list_display = ('shop_name', 'user', 'shop_type', 'business_type', 'vendor_tier', 'is_approved', 'phone_number')
    list_filter = ('is_approved', 'shop_type', 'vendor_tier', 'business_type')
    list_editable = ('is_approved',)
    search_fields = ('shop_name', 'user__username', 'user__email', 'website_url')
    actions = ['approve_shops', 'unapprove_shops', 'mark_wholesale', 'mark_retail', 'mark_both']
    inlines = (VendorSocialLinkInline,)
    fieldsets = (
        ('Shop identity', {
            'fields': ('user', 'shop_name', 'handle', 'shop_type',
                       'profile_image', 'cover_image',
                       'description_en', 'description_rw'),
        }),
        ('Contact & payment', {
            'fields': ('phone_number', 'whatsapp_number', 'payment_phone', 'payment_name',
                       'address', 'tin_number', 'tin_file'),
        }),
        ('Category & location', {
            'fields': ('category', 'province', 'district', 'sector'),
        }),
        ('Subscription & approval', {
            'fields': ('is_approved', 'vendor_tier', 'subscription_expiry'),
        }),
        ('Premium-brand showcase', {
            'description': 'These fields drive the homepage Trusted Brands carousel for '
                           'PREMIUM-tier vendors. Hotels get Book-Now + View-Catalogue '
                           'CTAs (booking_url primary); restaurants reserve via booking_url; '
                           'everyone else gets a single Visit-Shop button. Add social-media '
                           'presences in the "Vendor Social Links" inline below.',
            'fields': ('business_type', 'website_url', 'booking_url'),
        }),
        ('Storefront stats', {
            'fields': ('experience_years', 'response_time_minutes', 'view_count'),
        }),
        ('Internal', {
            'classes': ('collapse',),
            'fields': ('onboarded_by', 'has_accepted_terms', 'has_accepted_kinyarwanda_terms'),
        }),
    )

    def approve_shops(self, request, queryset):
        updated = queryset.update(is_approved=True)
        self.message_user(request, f'{updated} shop(s) approved.')
    approve_shops.short_description = 'Approve selected shops'

    def unapprove_shops(self, request, queryset):
        updated = queryset.update(is_approved=False)
        self.message_user(request, f'{updated} shop(s) unapproved.')
    unapprove_shops.short_description = 'Unapprove selected shops'

    def mark_wholesale(self, request, queryset):
        updated = queryset.update(shop_type=VendorProfile.SHOP_TYPE_WHOLESALE)
        self.message_user(request, f'{updated} shop(s) marked as WHOLESALE.')
    mark_wholesale.short_description = 'Convert selected shops to Wholesale'

    def mark_retail(self, request, queryset):
        updated = queryset.update(shop_type=VendorProfile.SHOP_TYPE_RETAIL)
        self.message_user(request, f'{updated} shop(s) marked as RETAIL.')
    mark_retail.short_description = 'Convert selected shops to Retail'

    def mark_both(self, request, queryset):
        updated = queryset.update(shop_type=VendorProfile.SHOP_TYPE_BOTH)
        self.message_user(request, f'{updated} shop(s) marked as RETAIL & WHOLESALE.')
    mark_both.short_description = 'Convert selected shops to Retail & Wholesale'


admin.site.register(User, CustomUserAdmin)


@admin.register(UserSettings)
class UserSettingsAdmin(admin.ModelAdmin):
    list_display = ('user', 'theme', 'language', 'notifications', 'wholesale_only', 'updated_at')
    list_filter = ('theme', 'language', 'notifications', 'wholesale_only')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(TargetedPremiumBrand)
class TargetedPremiumBrandAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'created_at')
    list_filter = ('is_active',)
    list_editable = ('is_active',)
    search_fields = ('name',)
    fields = ('name', 'logo', 'cover_image', 'is_active')
