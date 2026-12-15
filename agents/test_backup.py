"""Tests for the CSV database backup: export format, restore, and access."""

import csv
import io
import json
import zipfile

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from agents import backup_core as core
from products.models import Category, Product
from users.models import VendorProfile

User = get_user_model()


class BackupCoreTests(APITestCase):
    """The serialisation layer, independent of HTTP."""

    def setUp(self):
        self.category = Category.objects.create(
            name_en='Phones', name_rw='Telefoni', slug='phones',
        )
        self.vendor_user = User.objects.create_user(
            username='vendor@test.rw', email='vendor@test.rw',
            password='pw-12345', role='VENDOR',
        )
        self.vendor = VendorProfile.objects.get_or_create(
            user=self.vendor_user, defaults={'shop_name': 'Test Shop'},
        )[0]
        self.product = Product.objects.create(
            vendor=self.vendor_user, category=self.category,
            name_en='Phone', name_rw='Telefoni', price=100000, stock=5,
        )

    def test_excluded_apps_are_not_offered(self):
        labels = {core.model_label(m) for m in core.backup_models()}
        self.assertIn('products.Product', labels)
        self.assertNotIn('sessions.Session', labels)
        self.assertNotIn('contenttypes.ContentType', labels)

    def test_parents_are_ordered_before_children(self):
        order = [core.model_label(m) for m in core.backup_models()]
        self.assertLess(order.index('users.User'), order.index('users.VendorProfile'))
        self.assertLess(order.index('products.Category'), order.index('products.Product'))

    def test_foreign_keys_export_as_id_columns(self):
        rows = list(csv.reader(io.StringIO(core.export_to_string(Product))))
        header, first = rows[0], rows[1]
        self.assertIn('vendor_id', header)
        self.assertIn('category_id', header)
        self.assertNotIn('vendor', header)
        self.assertEqual(first[header.index('vendor_id')], str(self.vendor_user.id))

    def test_null_and_empty_string_stay_distinct(self):
        """Without a NULL marker a nullable text column cannot round trip."""
        self.product.tagline_en = ''
        self.product.original_price = None
        self.product.save()

        rows = list(csv.reader(io.StringIO(core.export_to_string(Product))))
        header, row = rows[0], rows[1]
        self.assertEqual(row[header.index('tagline_en')], '')
        self.assertEqual(row[header.index('original_price')], core.NULL)

    def test_secrets_are_redacted_by_default(self):
        text = core.export_to_string(User)
        self.assertIn(core.REDACTED, text)
        self.assertNotIn(self.vendor_user.password, text)

    def test_secrets_included_on_request(self):
        text = core.export_to_string(User, include_secrets=True)
        self.assertIn(self.vendor_user.password, text)
        self.assertNotIn(core.REDACTED, text)

    def test_restore_recreates_deleted_rows(self):
        text = core.export_to_string(Product)
        product_id, created_at = self.product.id, self.product.created_at
        Product.objects.all().delete()

        result = core.import_csv(Product, text)

        self.assertEqual(result['created'], 1)
        self.assertEqual(result['failed'], 0)
        restored = Product.objects.get(pk=product_id)
        self.assertEqual(restored.name_en, 'Phone')
        self.assertEqual(restored.vendor_id, self.vendor_user.id)
        # auto_now_add must not be reset to "now" by the restore
        self.assertEqual(restored.created_at, created_at)

    def test_restored_shop_keeps_its_own_template(self):
        # A new shop normally gets the default design from a post_save signal.
        # During a restore its real design row is in the backup, so the signal
        # must stay out of the way or the two collide on the unique shop_id.
        from store_templates.models import ShopTemplateAssignment, StoreTemplate
        default = StoreTemplate.objects.create(
            slug='plain', name='Plain', is_default=True, is_active=True)
        chosen = StoreTemplate.objects.create(slug='bold', name='Bold', is_active=True)
        ShopTemplateAssignment.objects.update_or_create(
            shop=self.vendor, defaults={'template': chosen})
        shops = core.export_to_string(VendorProfile)
        designs = core.export_to_string(ShopTemplateAssignment)
        VendorProfile.objects.all().delete()

        r1 = core.import_csv(VendorProfile, shops)
        r2 = core.import_csv(ShopTemplateAssignment, designs)
        self.assertEqual((r1['failed'], r2['failed']), (0, 0), r2['errors'])

        self.assertEqual(
            ShopTemplateAssignment.objects.get(shop=self.vendor).template, chosen)
        self.assertNotEqual(chosen, default)

        # Outside a restore a new shop still starts on the default design.
        other = User.objects.create_user(
            username='v2@test.rw', email='v2@test.rw', password='pw-12345', role='VENDOR')
        shop = VendorProfile.objects.get_or_create(
            user=other, defaults={'shop_name': 'Two'})[0]
        self.assertEqual(ShopTemplateAssignment.objects.get(shop=shop).template, default)

    def test_restore_preserves_null_versus_empty(self):
        self.product.tagline_en = ''
        self.product.original_price = None
        self.product.save()
        text = core.export_to_string(Product)
        Product.objects.all().delete()

        core.import_csv(Product, text)

        restored = Product.objects.get(pk=self.product.id)
        self.assertEqual(restored.tagline_en, '')
        self.assertIsNone(restored.original_price)

    def test_upsert_overwrites_existing_row(self):
        text = core.export_to_string(Product)
        Product.objects.filter(pk=self.product.pk).update(name_en='Edited')

        result = core.import_csv(Product, text, mode=core.MODE_UPSERT)

        self.assertEqual(result['updated'], 1)
        self.assertEqual(Product.objects.get(pk=self.product.pk).name_en, 'Phone')

    def test_skip_existing_leaves_current_row_alone(self):
        text = core.export_to_string(Product)
        Product.objects.filter(pk=self.product.pk).update(name_en='Edited')

        result = core.import_csv(Product, text, mode=core.MODE_SKIP_EXISTING)

        self.assertEqual(result['skipped'], 1)
        self.assertEqual(result['updated'], 0)
        self.assertEqual(Product.objects.get(pk=self.product.pk).name_en, 'Edited')

    def test_redacted_secret_never_overwrites_the_real_one(self):
        text = core.export_to_string(User)   # redacted
        original_hash = self.vendor_user.password

        core.import_csv(User, text)

        self.vendor_user.refresh_from_db()
        self.assertEqual(self.vendor_user.password, original_hash)

    def test_dry_run_reports_without_writing(self):
        text = core.export_to_string(Product)
        Product.objects.all().delete()

        result = core.import_csv(Product, text, dry_run=True)

        self.assertEqual(result['created'], 1)
        self.assertTrue(result['dry_run'])
        self.assertEqual(Product.objects.count(), 0)

    def test_bad_row_is_reported_and_the_rest_still_load(self):
        rows = core.export_to_string(Product).rstrip('\r\n').split('\r\n')
        header = rows[0].split(',')
        broken = list(rows[1].split(','))
        broken[header.index('category_id')] = '999999'   # missing FK target
        good = list(rows[1].split(','))
        good[header.index('id')] = '4242'
        text = '\r\n'.join([rows[0], ','.join(broken), ','.join(good)]) + '\r\n'
        Product.objects.all().delete()

        result = core.import_csv(Product, text)

        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['created'], 1)
        self.assertTrue(result['errors'])
        self.assertTrue(Product.objects.filter(pk=4242).exists())

    def test_missing_primary_key_column_is_rejected(self):
        result = core.import_csv(Product, 'name_en\r\nPhone\r\n')
        self.assertEqual(result['failed'], 1)
        self.assertIn('id', result['errors'][0]['error'])


class BackupAPITests(APITestCase):
    """HTTP surface: who may call it, and what comes back."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
        )
        self.admin = User.objects.create_user(
            username='admin@test.rw', email='admin@test.rw',
            password='pw-12345', role='ADMIN',
        )
        self.customer = User.objects.create_user(
            username='cust@test.rw', email='cust@test.rw',
            password='pw-12345', role='CUSTOMER',
        )
        Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')

        self.tables_url = reverse('admin_backup_tables')
        self.export_url = reverse('admin_backup_export')
        self.export_all_url = reverse('admin_backup_export_all')
        self.import_url = reverse('admin_backup_import')

    def test_anonymous_is_rejected(self):
        self.assertEqual(self.client.get(self.tables_url).status_code,
                         status.HTTP_401_UNAUTHORIZED)

    def test_customer_is_rejected(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(self.tables_url).status_code,
                         status.HTTP_403_FORBIDDEN)

    def test_admin_role_alone_is_not_enough(self):
        """A whole-database copy needs more than the ADMIN role."""
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get(self.tables_url).status_code,
                         status.HTTP_403_FORBIDDEN)

    def test_superuser_lists_tables(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.tables_url)

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        labels = {t['label'] for t in res.data['tables']}
        self.assertIn('products.Category', labels)
        self.assertNotIn('sessions.Session', labels)
        category = next(t for t in res.data['tables'] if t['label'] == 'products.Category')
        self.assertEqual(category['rows'], 1)

    def test_export_streams_a_csv_attachment(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_url, {'table': 'products.Category'})

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn('text/csv', res['Content-Type'])
        self.assertIn('products.Category.csv', res['Content-Disposition'])
        body = b''.join(res.streaming_content).decode()
        self.assertIn('name_en', body.splitlines()[0])
        self.assertIn('Phones', body)

    def test_download_filename_is_readable_cross_origin(self):
        """The dashboard reads Content-Disposition from JS on another origin."""
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_url, {'table': 'products.Category'})
        self.assertIn('Content-Disposition', res['Access-Control-Expose-Headers'])

        res = self.client.get(self.export_all_url, {'tables': 'products.Category'})
        self.assertIn('Content-Disposition', res['Access-Control-Expose-Headers'])
        self.assertRegex(res['Content-Disposition'], r'icyuzi-backup-\d{8}-\d{4}\.zip')

    def test_export_rejects_an_unknown_table(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_url, {'table': 'sessions.Session'})
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_export_all_returns_a_zip_with_a_manifest(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_all_url)

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        archive = zipfile.ZipFile(io.BytesIO(b''.join(res.streaming_content)))
        names = archive.namelist()
        self.assertIn('manifest.json', names)
        self.assertIn('products.Category.csv', names)

        manifest = json.loads(archive.read('manifest.json'))
        self.assertEqual(manifest['format'], 'icyuzi-csv-backup')
        self.assertFalse(manifest['includes_secrets'])
        self.assertIn('Phones', archive.read('products.Category.csv').decode())

    def test_export_all_can_be_narrowed_to_chosen_tables(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_all_url, {'tables': 'products.Category'})

        archive = zipfile.ZipFile(io.BytesIO(b''.join(res.streaming_content)))
        csvs = [n for n in archive.namelist() if n.endswith('.csv')]
        self.assertEqual(csvs, ['products.Category.csv'])

    def test_round_trip_through_the_api_restores_deleted_rows(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_url, {'table': 'products.Category'})
        payload = b''.join(res.streaming_content)
        Category.objects.all().delete()

        upload = io.BytesIO(payload)
        upload.name = 'products.Category.csv'
        res = self.client.post(self.import_url, {
            'file': upload, 'table': 'products.Category', 'dry_run': 'false',
        }, format='multipart')

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['totals']['created'], 1)
        self.assertTrue(Category.objects.filter(slug='phones').exists())

    def test_zip_restore_needs_no_table_argument(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_all_url, {'tables': 'products.Category'})
        payload = b''.join(res.streaming_content)
        Category.objects.all().delete()

        upload = io.BytesIO(payload)
        upload.name = 'backup.zip'
        res = self.client.post(self.import_url,
                               {'file': upload, 'dry_run': 'false'},
                               format='multipart')

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['totals']['created'], 1)
        self.assertTrue(Category.objects.filter(slug='phones').exists())

    def test_import_defaults_to_a_dry_run(self):
        """A mis-click must never write. The caller has to ask for it."""
        self.client.force_authenticate(self.superuser)
        res = self.client.get(self.export_url, {'table': 'products.Category'})
        payload = b''.join(res.streaming_content)
        Category.objects.all().delete()

        upload = io.BytesIO(payload)
        upload.name = 'products.Category.csv'
        res = self.client.post(self.import_url,
                               {'file': upload, 'table': 'products.Category'},
                               format='multipart')

        self.assertTrue(res.data['dry_run'])
        self.assertEqual(Category.objects.count(), 0)

    def test_single_csv_without_a_table_is_rejected(self):
        self.client.force_authenticate(self.superuser)
        upload = io.BytesIO(b'id,name_en\r\n1,Phones\r\n')
        upload.name = 'mystery.csv'
        res = self.client.post(self.import_url, {'file': upload}, format='multipart')

        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('table', res.data['error'])

    def test_import_rejects_an_unknown_mode(self):
        self.client.force_authenticate(self.superuser)
        upload = io.BytesIO(b'id\r\n1\r\n')
        upload.name = 'x.csv'
        res = self.client.post(self.import_url, {
            'file': upload, 'table': 'products.Category', 'mode': 'delete-everything',
        }, format='multipart')

        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_import_without_a_file_is_rejected(self):
        self.client.force_authenticate(self.superuser)
        res = self.client.post(self.import_url, {}, format='multipart')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
