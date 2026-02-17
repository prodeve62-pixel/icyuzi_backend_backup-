from django.db import models

class Province(models.Model):
    name_en = models.CharField(max_length=255, unique=True)
    code = models.CharField(max_length=10, unique=True, null=True, blank=True)

    def __str__(self):
        return self.name_en

class District(models.Model):
    name_en = models.CharField(max_length=255)
    province = models.ForeignKey(Province, on_delete=models.CASCADE, related_name="districts")
    code = models.CharField(max_length=10, unique=True, null=True, blank=True)

    def __str__(self):
        return f"{self.name_en} - {self.province.name_en}"

class Sector(models.Model):
    name_en = models.CharField(max_length=255)
    district = models.ForeignKey(District, on_delete=models.CASCADE, related_name="sectors")
    code = models.CharField(max_length=10, unique=True, null=True, blank=True)

    def __str__(self):
        return f"{self.name_en} - {self.district.name_en}"
