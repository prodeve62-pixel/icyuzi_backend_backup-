import json
import urllib.request
import random
import string
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds Sectors with strict error handling to prevent crashes.'

    def generate_code(self, prefix):
        chars = string.ascii_uppercase + string.digits
        suffix = ''.join(random.choices(chars, k=3))
        return f"{prefix[:3].upper()}-{suffix}"

    def handle(self, *args, **kwargs):
        self.stdout.write("Downloading Sector data...")
        url = "https://raw.githubusercontent.com/ngabovictor/Rwanda/master/data.json"
        
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                data = json.loads(response.read().decode())
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"Download failed: {e}"))
            return

        self.stdout.write("Data downloaded. Processing...")

        for p_data in data:
            # FIX: Skip if the item is not a dictionary (prevents 'str' object has no attribute 'get' error)
            if not isinstance(p_data, dict):
                continue
            
            p_name = p_data.get('name', p_data.get('province'))
            try:
                province = Province.objects.get(name_en__iexact=p_name)
            except Province.DoesNotExist:
                continue 

            for d_data in p_data.get('districts', []):
                if not isinstance(d_data, dict):
                    continue
                
                d_name = d_data.get('name', d_data.get('district'))
                try:
                    district = District.objects.get(name_en__iexact=d_name, province=province)
                except District.DoesNotExist:
                    continue

                for s_entry in d_data.get('sectors', []):
                    # Handle both strings and objects safely
                    if isinstance(s_entry, str):
                        s_name = s_entry
                    elif isinstance(s_entry, dict):
                        s_name = s_entry.get('name', s_entry.get('sector'))
                    else:
                        continue

                    Sector.objects.get_or_create(
                        name_en=s_name, 
                        district=district,
                        defaults={'code': self.generate_code(s_name)}
                    )

        self.stdout.write(self.style.SUCCESS(f"✅ FIXED! Total Sectors: {Sector.objects.count()}"))
