from django.db import models


class Province(models.Model):
    """
    Rwanda provinces with English and Kinyarwanda names.
    """
    name_en = models.CharField(max_length=100)
    name_rw = models.CharField(max_length=100)
    code = models.CharField(max_length=10, unique=True)

    class Meta:
        verbose_name_plural = "Provinces"

    def __str__(self):
        return self.name_en


class District(models.Model):
    """
    Districts within a province.
    """
    province = models.ForeignKey(Province, on_delete=models.CASCADE, related_name='districts')
    name_en = models.CharField(max_length=100)
    name_rw = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True)

    class Meta:
        verbose_name_plural = "Districts"

    def __str__(self):
        return f"{self.name_en}, {self.province.name_en}"


class Sector(models.Model):
    """
    Sectors within a district.
    """
    district = models.ForeignKey(District, on_delete=models.CASCADE, related_name='sectors')
    name_en = models.CharField(max_length=100)
    name_rw = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True)

    class Meta:
        verbose_name_plural = "Sectors"

    def __str__(self):
        return f"{self.name_en}, {self.district.name_en}"
