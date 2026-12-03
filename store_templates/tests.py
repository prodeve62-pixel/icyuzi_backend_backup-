"""Store website templates: resolution, vendor apply, admin assign/lock,
enable/disable, new-shop default, and the storefront payload contract."""

import datetime

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from store_templates.catalog import seed_store_templates
from store_templates.models import LEGACY_SLUG, ShopTemplateAssignment, StoreTemplate
from store_templates.services import effective_template_slug
from users.models import VendorProfile, VendorSubscription

User = get_user_model()


class SeededTestCase(APITestCase):
    """The test runner skips migrations, so seed the catalogue explicitly —
    the same function the data migration runs."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        seed_store_templates(StoreTemplate)


def make_vendor(email, handle, *, assign_default=True, plan='STANDARD'):
    user = User.objects.create_user(username=email, email=email, password='pw-12345',
                                    role='VENDOR')
    shop, _ = VendorProfile.objects.get_or_create(user=user, defaults={'shop_name': handle})
    shop.shop_name = handle.title()
    shop.handle = handle
    shop.is_approved = True
    shop.subscription_expiry = datetime.date.today() + datetime.timedelta(days=30)
    shop.save()
    if plan:
        VendorSubscription.objects.create(vendor=shop, package=plan, status='APPROVED', amount=0,
                                          end_date=shop.subscription_expiry)
    else:
        shop.is_approved = False
        shop.subscription_expiry = None
        shop.save()
    if not assign_default:
        ShopTemplateAssignment.objects.filter(shop=shop).delete()
    return user, VendorProfile.objects.get(pk=shop.pk)


class SeedTests(SeededTestCase):
    def test_six_templates_registered_and_standard_is_default(self):
        slugs = set(StoreTemplate.objects.values_list('slug', flat=True))
        self.assertTrue({'default', 'classic-marketplace', 'modern-minimal', 'fashion-boutique',
                         'premium-brand', 'supermarket-wholesale',
                         'restaurant-cafe', 'pharmacy-health', 'tech-gadgets',
                         'beauty-glow', 'imigongo-artisan', 'street-bold',
                         'farm-fresh', 'electro-showroom', 'service-pro', 'hotel-stay',
                         'tour-safari', 'auto-hardware', 'home-living', 'kids-play',
                         'christmas-market', 'new-year-gala'} <= slugs)
        self.assertEqual(len(slugs), 22)
        self.assertEqual(StoreTemplate.objects.get(is_default=True).slug, LEGACY_SLUG)

    def test_reseeding_keeps_admin_choices(self):
        StoreTemplate.objects.filter(slug='street-bold').update(is_active=False)
        tpl = StoreTemplate.objects.get(slug='tech-gadgets')
        tpl.is_default = True
        tpl.save()
        self.assertEqual(seed_store_templates(StoreTemplate), 0)
        self.assertFalse(StoreTemplate.objects.get(slug='street-bold').is_active)
        self.assertEqual(StoreTemplate.objects.get(is_default=True).slug, 'tech-gadgets')


class ResolutionTests(SeededTestCase):
    def setUp(self):
        _, self.shop = make_vendor('a@test.rw', 'alpha', assign_default=False)

    def test_shop_without_assignment_uses_existing_design(self):
        self.assertEqual(effective_template_slug(self.shop), LEGACY_SLUG)
        res = self.client.get('/api/shops/handle/alpha/template/')
        self.assertEqual(res.data, {'template': LEGACY_SLUG})

    def test_disabled_template_falls_back_to_existing_design(self):
        tpl = StoreTemplate.objects.get(slug='modern-minimal')
        ShopTemplateAssignment.objects.create(shop=self.shop, template=tpl)
        self.shop.refresh_from_db()
        self.assertEqual(effective_template_slug(self.shop), 'modern-minimal')
        tpl.is_active = False
        tpl.save()
        self.shop.refresh_from_db()
        self.assertEqual(effective_template_slug(self.shop), LEGACY_SLUG)

    def test_storefront_payload_carries_template(self):
        tpl = StoreTemplate.objects.get(slug='fashion-boutique')
        ShopTemplateAssignment.objects.create(shop=self.shop, template=tpl)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        self.assertEqual(body['template'], 'fashion-boutique')

    def test_storefront_cache_does_not_freeze_the_template(self):
        self.assertEqual(self.client.get('/api/shops/handle/alpha/storefront/').json()['template'],
                         LEGACY_SLUG)
        ShopTemplateAssignment.objects.create(
            shop=self.shop, template=StoreTemplate.objects.get(slug='premium-brand'))
        self.assertEqual(self.client.get('/api/shops/handle/alpha/storefront/').json()['template'],
                         'premium-brand')

    def test_unknown_handle_404(self):
        self.assertEqual(self.client.get('/api/shops/handle/nope/template/').status_code, 404)


class NewShopDefaultTests(SeededTestCase):
    def test_new_shop_gets_the_configured_default(self):
        StoreTemplate.objects.filter(slug='classic-marketplace').update(is_active=True)
        tpl = StoreTemplate.objects.get(slug='classic-marketplace')
        tpl.is_default = True
        tpl.save()
        self.assertEqual(StoreTemplate.objects.filter(is_default=True).count(), 1)
        _, shop = make_vendor('new@test.rw', 'newshop')
        self.assertEqual(effective_template_slug(shop), 'classic-marketplace')

    def test_existing_shops_keep_their_design_when_default_changes(self):
        _, old = make_vendor('old@test.rw', 'oldshop', assign_default=False)
        tpl = StoreTemplate.objects.get(slug='premium-brand')
        tpl.is_default = True
        tpl.save()
        old.refresh_from_db()
        self.assertEqual(effective_template_slug(old), LEGACY_SLUG)


class VendorApiTests(SeededTestCase):
    URL = '/api/vendor/store-template/'

    def setUp(self):
        self.user, self.shop = make_vendor('v@test.rw', 'vshop')
        self.other_user, self.other = make_vendor('o@test.rw', 'oshop')
        self.client.force_authenticate(self.user)

    def test_get_lists_active_templates_and_current(self):
        StoreTemplate.objects.filter(slug='premium-brand').update(is_active=False)
        res = self.client.get(self.URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['template'], LEGACY_SLUG)
        self.assertFalse(res.data['is_locked'])
        slugs = [t['slug'] for t in res.data['templates']]
        self.assertIn('modern-minimal', slugs)
        self.assertNotIn('premium-brand', slugs)

    def test_apply_changes_only_own_shop(self):
        res = self.client.put(self.URL, {'template': 'modern-minimal'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['template'], 'modern-minimal')
        self.shop.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(effective_template_slug(self.shop), 'modern-minimal')
        self.assertEqual(effective_template_slug(self.other), LEGACY_SLUG)
        self.assertEqual(self.client.get('/api/shops/handle/vshop/template/').data['template'],
                         'modern-minimal')

    def test_cannot_apply_disabled_or_unknown_template(self):
        StoreTemplate.objects.filter(slug='premium-brand').update(is_active=False)
        for slug in ('premium-brand', 'does-not-exist', ''):
            res = self.client.put(self.URL, {'template': slug}, format='json')
            self.assertEqual(res.status_code, 400, slug)

    def test_locked_template_cannot_be_changed_by_vendor(self):
        ShopTemplateAssignment.objects.update_or_create(
            shop=self.shop, defaults={'template': StoreTemplate.objects.get(slug='fashion-boutique'),
                                      'is_locked': True})
        res = self.client.put(self.URL, {'template': 'modern-minimal'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'template_locked')
        self.shop.refresh_from_db()
        self.assertEqual(effective_template_slug(self.shop), 'fashion-boutique')
        self.assertTrue(self.client.get(self.URL).data['is_locked'])

    def test_requires_auth_and_a_shop(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.URL).status_code, 401)
        customer = User.objects.create_user(username='c@test.rw', email='c@test.rw',
                                            password='pw-12345', role='CUSTOMER')
        self.client.force_authenticate(customer)
        self.assertEqual(self.client.get(self.URL).status_code, 404)


class AdminApiTests(SeededTestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='ad@test.rw', email='ad@test.rw',
                                              password='pw-12345', role='ADMIN')
        self.vendor, self.shop = make_vendor('v@test.rw', 'vshop', assign_default=False)
        self.client.force_authenticate(self.admin)

    def test_non_admins_are_refused(self):
        self.client.force_authenticate(self.vendor)
        for method, url in [('get', '/api/admin/store-templates/'),
                            ('patch', '/api/admin/store-templates/modern-minimal/'),
                            ('get', '/api/admin/store-templates/shops/'),
                            ('put', f'/api/admin/store-templates/shops/{self.shop.pk}/')]:
            self.assertEqual(getattr(self.client, method)(url, {}, format='json').status_code,
                             403, url)

    def test_assign_and_lock_then_unlock(self):
        url = f'/api/admin/store-templates/shops/{self.shop.pk}/'
        res = self.client.put(url, {'template': 'supermarket-wholesale', 'is_locked': True},
                              format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['template'], 'supermarket-wholesale')
        self.assertTrue(res.data['is_locked'])

        self.client.force_authenticate(self.vendor)
        self.assertEqual(self.client.put('/api/vendor/store-template/', {'template': 'modern-minimal'},
                                         format='json').status_code, 403)

        self.client.force_authenticate(self.admin)
        res = self.client.put(url, {'is_locked': False}, format='json')
        self.assertFalse(res.data['is_locked'])
        self.assertEqual(res.data['template'], 'supermarket-wholesale')

        self.client.force_authenticate(self.vendor)
        self.assertEqual(self.client.put('/api/vendor/store-template/', {'template': 'modern-minimal'},
                                         format='json').status_code, 200)

    def test_locking_an_unassigned_shop_pins_its_current_design(self):
        res = self.client.put(f'/api/admin/store-templates/shops/{self.shop.pk}/',
                              {'is_locked': True}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['template'], LEGACY_SLUG)
        self.assertTrue(res.data['is_locked'])

    def test_shop_list_search_and_template_filter(self):
        _, other = make_vendor('w@test.rw', 'wholesale-co', assign_default=False)
        ShopTemplateAssignment.objects.create(
            shop=other, template=StoreTemplate.objects.get(slug='supermarket-wholesale'))
        res = self.client.get('/api/admin/store-templates/shops/', {'template': 'supermarket-wholesale'})
        self.assertEqual([r['handle'] for r in res.data['results']], ['wholesale-co'])
        res = self.client.get('/api/admin/store-templates/shops/', {'template': 'default'})
        self.assertEqual([r['handle'] for r in res.data['results']], ['vshop'])
        res = self.client.get('/api/admin/store-templates/shops/', {'search': 'vsh'})
        self.assertEqual(res.data['count'], 1)

    def test_enable_disable_and_default_rules(self):
        url = '/api/admin/store-templates/{}/'
        self.assertEqual(self.client.patch(url.format('default'), {'is_active': False},
                                           format='json').status_code, 400)
        res = self.client.patch(url.format('modern-minimal'), {'is_active': False}, format='json')
        self.assertFalse(res.data['is_active'])
        # A disabled template can't become the default.
        self.assertEqual(self.client.patch(url.format('modern-minimal'), {'is_default': True},
                                           format='json').status_code, 400)
        res = self.client.patch(url.format('fashion-boutique'), {'is_default': True}, format='json')
        self.assertTrue(res.data['is_default'])
        self.assertEqual(list(StoreTemplate.objects.filter(is_default=True)
                              .values_list('slug', flat=True)), ['fashion-boutique'])
        # The current default can't be switched off.
        self.assertEqual(self.client.patch(url.format('fashion-boutique'), {'is_active': False},
                                           format='json').status_code, 400)

    def test_template_list_counts_unassigned_shops_under_standard(self):
        res = self.client.get('/api/admin/store-templates/')
        counts = {t['slug']: t['shop_count'] for t in res.data}
        self.assertEqual(counts['default'], VendorProfile.objects.count())

    def test_public_list_hides_disabled(self):
        StoreTemplate.objects.filter(slug='premium-brand').update(is_active=False)
        self.client.force_authenticate(None)
        slugs = [t['slug'] for t in self.client.get('/api/store-templates/').data]
        self.assertNotIn('premium-brand', slugs)
        self.assertIn('default', slugs)


class PlanRuleTests(SeededTestCase):
    """Previewing is free; applying a design is a plan feature."""
    URL = '/api/vendor/store-template/'

    def put_as(self, plan, slug, *, handle='p'):
        user, shop = make_vendor(f'{handle}{plan}@test.rw', f'{handle}{(plan or "none").lower()}', plan=plan)
        self.client.force_authenticate(user)
        return self.client.put(self.URL, {'template': slug}, format='json'), shop

    def test_free_vendor_must_subscribe_to_change_design(self):
        res, shop = self.put_as(None, 'modern-minimal')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'subscription_required')
        self.assertEqual(effective_template_slug(shop), LEGACY_SLUG)
        # …but the standard design stays free.
        self.assertEqual(self.client.put(self.URL, {'template': LEGACY_SLUG}, format='json').status_code, 200)

    def test_free_trial_is_not_a_paid_plan(self):
        res, _ = self.put_as('FREE_TRIAL', 'modern-minimal')
        self.assertEqual(res.data['code'], 'subscription_required')

    def test_basic_plan_gets_regular_but_not_premium_designs(self):
        res, shop = self.put_as('STANDARD', 'modern-minimal')
        self.assertEqual(res.status_code, 200)
        res = self.client.put(self.URL, {'template': 'premium-brand'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.data['code'], 'premium_required')
        self.assertEqual(effective_template_slug(shop), 'modern-minimal')

    def test_vip_and_enterprise_get_premium(self):
        for i, plan in enumerate(('PREMIUM', 'BUSINESS')):
            res, shop = self.put_as(plan, 'premium-brand', handle=f'q{i}')
            self.assertEqual(res.status_code, 200, plan)
            self.assertEqual(effective_template_slug(shop), 'premium-brand')

    def test_expired_plan_cannot_change(self):
        user, shop = make_vendor('ex@test.rw', 'expired', plan='PREMIUM')
        VendorProfile.objects.filter(pk=shop.pk).update(
            subscription_expiry=datetime.date.today() - datetime.timedelta(days=1))
        self.client.force_authenticate(user)
        res = self.client.put(self.URL, {'template': 'modern-minimal'}, format='json')
        self.assertEqual(res.data['code'], 'subscription_required')

    def test_resaving_current_design_is_always_allowed(self):
        user, shop = make_vendor('keep@test.rw', 'keep', plan=None)
        ShopTemplateAssignment.objects.update_or_create(
            shop=shop, defaults={'template': StoreTemplate.objects.get(slug='premium-brand')})
        self.client.force_authenticate(user)
        self.assertEqual(self.client.put(self.URL, {'template': 'premium-brand'}, format='json').status_code, 200)

    def test_get_reports_access_and_premium_flags(self):
        user, _ = make_vendor('g@test.rw', 'gshop', plan='STANDARD')
        self.client.force_authenticate(user)
        data = self.client.get(self.URL).data
        self.assertEqual(data['access'], {
            'plan': 'STANDARD', 'plan_label': 'Basic', 'can_change': True, 'can_use_premium': False,
            'subscription_expiry': data['access']['subscription_expiry']})
        premium = {t['slug'] for t in data['templates'] if t['is_premium']}
        self.assertIn('premium-brand', premium)
        self.assertNotIn(LEGACY_SLUG, premium)

    def test_admin_toggles_premium_and_still_assigns_anything(self):
        admin = User.objects.create_user(username='a@test.rw', email='a@test.rw', password='x', role='ADMIN')
        self.client.force_authenticate(admin)
        res = self.client.patch('/api/admin/store-templates/modern-minimal/', {'is_premium': True}, format='json')
        self.assertTrue(res.data['is_premium'])
        res = self.client.patch(f'/api/admin/store-templates/{LEGACY_SLUG}/', {'is_premium': True}, format='json')
        self.assertEqual(res.status_code, 400)
        res = self.client.patch('/api/admin/store-templates/premium-brand/', {'is_default': True}, format='json')
        self.assertEqual(res.status_code, 400)        # a premium design can't be the free default
        _, shop = make_vendor('free@test.rw', 'freeshop', plan=None)
        res = self.client.put(f'/api/admin/store-templates/shops/{shop.pk}/', {'template': 'premium-brand'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(effective_template_slug(shop), 'premium-brand')
