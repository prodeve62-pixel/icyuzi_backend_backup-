"""Tests for background database restores (POST …/backup/import/ background=true)."""

import io
import os
import shutil
import tempfile
import time
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from agents import backup_core as core
from agents import backup_jobs as jobs
from products.models import Category, Product

User = get_user_model()


@override_settings(BACKUP_JOBS_INLINE=True)
class BackgroundRestoreTests(APITestCase):

    def setUp(self):
        self.job_dir = tempfile.mkdtemp(prefix='restore-jobs-test-')
        patcher = mock.patch.object(jobs, 'JOB_DIR', self.job_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.job_dir, ignore_errors=True)

        self.superuser = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
        )
        self.admin = User.objects.create_user(
            username='admin@test.rw', email='admin@test.rw',
            password='pw-12345', role='ADMIN',
        )
        Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.import_url = reverse('admin_backup_import')
        self.client.force_authenticate(self.superuser)

    # -- helpers ----------------------------------------------------------

    def _export_categories_zip(self):
        res = self.client.get(reverse('admin_backup_export_all'), {'tables': 'products.Category'})
        return b''.join(res.streaming_content)

    def _post(self, payload, name, **fields):
        upload = io.BytesIO(payload)
        upload.name = name
        return self.client.post(self.import_url, {'file': upload, **fields}, format='multipart')

    def _status(self, job_id):
        return self.client.get(reverse('admin_backup_import_status', args=[job_id]))

    def _fake_job(self, **fields):
        job_id = uuid.uuid4().hex
        jobs._write_status(job_id, {'state': 'running', 'pid': os.getpid(), **fields})
        return job_id

    # -- tests ------------------------------------------------------------

    def test_background_restore_runs_and_reports_done(self):
        payload = self._export_categories_zip()
        Category.objects.all().delete()

        res = self._post(payload, 'backup.zip', dry_run='false', background='true')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        job_id = res.data['job_id']
        self.assertRegex(job_id, r'^[0-9a-f]{32}$')

        res = self._status(job_id)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['state'], 'done')
        self.assertEqual(res.data['tables_done'], res.data['tables_total'])
        self.assertEqual(res.data['totals']['created'], 1)
        self.assertEqual(res.data['results'][0]['table'], 'products.Category')
        self.assertTrue(Category.objects.filter(slug='phones').exists())
        # The upload is removed once the job finishes.
        self.assertFalse(os.path.exists(os.path.join(self.job_dir, f'{job_id}.upload')))

    def test_background_single_csv_restore(self):
        res = self.client.get(reverse('admin_backup_export'), {'table': 'products.Category'})
        payload = b''.join(res.streaming_content)
        Category.objects.all().delete()

        res = self._post(payload, 'products.Category.csv', table='products.Category',
                         dry_run='false', background='true')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(self._status(res.data['job_id']).data['state'], 'done')
        self.assertEqual(Category.objects.count(), 1)

    def test_background_dry_run_writes_nothing(self):
        payload = self._export_categories_zip()
        Category.objects.all().delete()

        res = self._post(payload, 'backup.zip', background='true')  # dry_run defaults to true
        job = self._status(res.data['job_id']).data
        self.assertEqual(job['state'], 'done')
        self.assertTrue(job['dry_run'])
        self.assertEqual(job['totals']['created'], 1)
        self.assertEqual(Category.objects.count(), 0)

    def test_background_single_csv_needs_a_table(self):
        res = self._post(b'id,name_en\r\n1,Phones\r\n', 'mystery.csv', background='true')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('table', res.data['error'])

    def test_conflict_while_another_job_runs(self):
        running = self._fake_job()
        res = self._post(self._export_categories_zip(), 'backup.zip', background='true')
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['job_id'], running)
        self.assertEqual(res.data['job']['state'], 'running')

    def test_stalled_when_heartbeat_is_old(self):
        job_id = self._fake_job()
        with mock.patch.object(jobs.time, 'time',
                               return_value=time.time() + jobs.STALL_SECONDS + 5):
            job = self._status(job_id).data
        self.assertEqual(job['state'], 'stalled')
        self.assertIn('Overwrite', job['error'])

    def test_stalled_when_process_is_dead(self):
        job_id = self._fake_job()
        with mock.patch.object(jobs, '_pid_alive', return_value=False):
            self.assertEqual(self._status(job_id).data['state'], 'stalled')
        # A stalled job no longer blocks a new restore.
        with mock.patch.object(jobs, '_pid_alive', return_value=False):
            self.assertIsNone(jobs.active_job())

    def test_live_job_is_reported_running(self):
        job_id = self._fake_job()
        self.assertEqual(self._status(job_id).data['state'], 'running')

    def test_dead_and_zombie_pids_detected(self):
        self.assertTrue(jobs._pid_alive(os.getpid()))
        self.assertFalse(jobs._pid_alive(2 ** 22 + 12345))

    def test_status_is_superuser_only(self):
        job_id = self._fake_job()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self._status(job_id).status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(None)
        self.assertEqual(self._status(job_id).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_unknown_and_malformed_ids_are_404(self):
        self.assertEqual(self._status(uuid.uuid4().hex).status_code, status.HTTP_404_NOT_FOUND)
        for bad in ('nope', '..', 'A' * 32, '0' * 31):
            self.assertEqual(self._status(bad).status_code, status.HTTP_404_NOT_FOUND, bad)
        self.assertIsNone(jobs.read_status('../../etc/passwd'))

    def test_without_background_flag_the_old_sync_response_is_kept(self):
        payload = self._export_categories_zip()
        Category.objects.all().delete()
        res = self._post(payload, 'backup.zip', dry_run='false')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertNotIn('job_id', res.data)
        self.assertEqual(res.data['totals']['created'], 1)

    @override_settings(BACKUP_JOBS_INLINE=False)
    def test_job_is_launched_detached(self):
        with mock.patch.object(jobs.subprocess, 'Popen') as popen:
            res = self._post(self._export_categories_zip(), 'backup.zip', background='true')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        args, kwargs = popen.call_args
        self.assertEqual(args[0][-2:], ['run_restore_job', res.data['job_id']])
        self.assertTrue(kwargs['start_new_session'])
        self.assertEqual(res.data['job']['state'], 'queued')

    def test_old_job_files_are_cleaned_up(self):
        job_id = self._fake_job(state='done')
        path = os.path.join(self.job_dir, f'{job_id}.json')
        old = time.time() - jobs.KEEP_SECONDS - 60
        os.utime(path, (old, old))
        jobs.active_job()
        self.assertFalse(os.path.exists(path))


class ImportProgressTests(APITestCase):

    def test_import_csv_progress_callback_fires(self):
        lines = ['id,name_en,name_rw,slug']
        lines += [f'{i},Cat {i},Cat {i},cat-{i}' for i in range(1, 251)]
        calls = []
        result = core.import_csv(Category, '\r\n'.join(lines) + '\r\n',
                                 dry_run=True, progress=calls.append, progress_every=100)
        self.assertEqual(calls, [100, 200])
        self.assertEqual(result['created'], 250)


@override_settings(BACKUP_JOBS_INLINE=True)
class DryRunSeesEarlierTablesTests(APITestCase):
    """A dry run of a whole backup must check children against the parents
    the same run would create — not against an empty database."""

    def setUp(self):
        self.job_dir = tempfile.mkdtemp(prefix='restore-jobs-test-')
        patcher = mock.patch.object(jobs, 'JOB_DIR', self.job_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.job_dir, ignore_errors=True)

        self.superuser = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
        )
        self.client.force_authenticate(self.superuser)
        cat = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        vendor = User.objects.create_user(
            username='vendor@test.rw', email='vendor@test.rw', password='pw-12345', role='VENDOR',
        )
        Product.objects.create(vendor=vendor, category=cat, name_en='Phone',
                               name_rw='Telefoni', price=1000, stock=1)
        res = self.client.get(reverse('admin_backup_export_all'),
                              {'tables': 'users.User,products.Category,products.Product'})
        self.payload = b''.join(res.streaming_content)
        Product.objects.all().delete()
        Category.objects.all().delete()
        User.objects.exclude(pk=self.superuser.pk).delete()

    def _post(self, **fields):
        upload = io.BytesIO(self.payload)
        upload.name = 'backup.zip'
        return self.client.post(reverse('admin_backup_import'),
                                {'file': upload, **fields}, format='multipart')

    def _check(self, data):
        by_table = {r['table']: r for r in data['results']}
        self.assertEqual(by_table['products.Product']['failed'], 0,
                         by_table['products.Product']['errors'])
        self.assertEqual(by_table['products.Product']['created'], 1)
        self.assertTrue(all(r['dry_run'] for r in data['results']))
        # …and still nothing written.
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(Category.objects.count(), 0)
        self.assertFalse(User.objects.filter(username='vendor@test.rw').exists())

    def test_sync_dry_run(self):
        res = self._post(dry_run='true')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self._check(res.data)

    def test_background_dry_run(self):
        res = self._post(dry_run='true', background='true')
        job = self.client.get(reverse('admin_backup_import_status',
                                      args=[res.data['job_id']])).data
        self.assertEqual(job['state'], 'done')
        self._check(job)
