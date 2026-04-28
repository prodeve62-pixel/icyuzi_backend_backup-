from storages.backends.s3boto3 import S3Boto3Storage


class R2MediaStorage(S3Boto3Storage):
    def url(self, name):
        # Absolute URLs stored in the DB (e.g. old Cloudinary uploads) are
        # returned unchanged — never prefix them with the R2 custom domain.
        name_str = str(name) if name else ''
        if name_str.startswith(('http://', 'https://')):
            return name_str
        return super().url(name)
