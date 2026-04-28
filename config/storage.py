from storages.backends.s3boto3 import S3Boto3Storage


class R2MediaStorage(S3Boto3Storage):
    def url(self, name):
        # Existing Cloudinary (or any absolute) URLs stored in the DB are
        # returned as-is so old media keeps working without re-uploading.
        if name and (name.startswith('http://') or name.startswith('https://')):
            return name
        return super().url(name)
