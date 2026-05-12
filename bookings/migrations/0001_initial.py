from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Initial migration for the bookings app. Creates the ServiceBooking
    table — separate from orders.Order because services are scheduled
    appointments / commissions, not shipped goods. Booking fields capture
    date / time / location / requirements that don't fit on an order.

    ADD TABLE is metadata-only and contains no FULLTEXT index, so no
    ALGORITHM=COPY workaround is needed.
    """

    initial = True

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ServiceBooking',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('guest_name',  models.CharField(blank=True, default='', max_length=255)),
                ('guest_email', models.EmailField(blank=True, default='', max_length=254)),
                ('guest_phone', models.CharField(blank=True, default='', max_length=20)),
                ('package_name', models.CharField(blank=True, default='', max_length=100)),
                ('package_price', models.DecimalField(blank=True, decimal_places=2, help_text='Quoted price for the selected package at booking time.', max_digits=12, null=True)),
                ('service_date', models.DateField(blank=True, help_text='Requested date for the service.', null=True)),
                ('service_time', models.TimeField(blank=True, help_text='Optional start time within the requested date.', null=True)),
                ('duration_hours', models.PositiveSmallIntegerField(blank=True, help_text='Estimated duration in hours (vendor-set or customer-requested).', null=True)),
                ('service_location', models.TextField(blank=True, default='', help_text='Address / venue where the service is performed.')),
                ('requirements', models.TextField(blank=True, default='', help_text='Customer-supplied details: style, colors, head count, etc.')),
                ('status', models.CharField(
                    choices=[
                        ('PENDING', 'Pending — awaiting vendor response'),
                        ('CONFIRMED', 'Confirmed by vendor'),
                        ('REJECTED', 'Rejected by vendor'),
                        ('IN_PROGRESS', 'In progress'),
                        ('COMPLETED', 'Completed'),
                        ('CANCELLED', 'Cancelled'),
                    ],
                    default='PENDING', max_length=15,
                )),
                ('source', models.CharField(
                    choices=[
                        ('WEBSITE', 'Website (system booking)'),
                        ('WHATSAPP', 'WhatsApp'),
                        ('PHONE', 'Phone'),
                    ],
                    default='WEBSITE',
                    help_text='How the booking reached the vendor. WhatsApp/Phone are vendor-logged.',
                    max_length=10,
                )),
                ('vendor_response', models.TextField(blank=True, default='', help_text='Optional vendor note when confirming/rejecting.')),
                ('cancellation_reason', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('confirmed_at', models.DateTimeField(blank=True, null=True)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('cancelled_at', models.DateTimeField(blank=True, null=True)),
                ('customer', models.ForeignKey(
                    blank=True, help_text='Authenticated customer, or null for guest bookings.',
                    null=True, on_delete=models.deletion.SET_NULL,
                    related_name='service_bookings', to=settings.AUTH_USER_MODEL,
                )),
                ('product', models.ForeignKey(
                    help_text='The service product being booked.',
                    on_delete=models.deletion.PROTECT,
                    related_name='bookings', to='products.product',
                )),
                ('vendor', models.ForeignKey(
                    help_text='Vendor user — cached from product.vendor for fast vendor queries.',
                    on_delete=models.deletion.CASCADE,
                    related_name='received_bookings', to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'verbose_name': 'Service Booking',
                'verbose_name_plural': 'Service Bookings',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='servicebooking',
            index=models.Index(fields=['vendor', 'status'], name='booking_vendor_status_idx'),
        ),
        migrations.AddIndex(
            model_name='servicebooking',
            index=models.Index(fields=['customer', 'status'], name='booking_customer_status_idx'),
        ),
        migrations.AddIndex(
            model_name='servicebooking',
            index=models.Index(fields=['service_date'], name='booking_service_date_idx'),
        ),
    ]
