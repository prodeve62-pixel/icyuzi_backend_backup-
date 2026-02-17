import json
import urllib.request
import random
import string
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds Provinces, Districts, and Sectors safely.'

    def generate_code(self, prefix):
        chars = string.ascii_uppercase + string.digits
        return f"{prefix[:3].upper()}-{''.join(random.choices(chars, k=3))}"

    def handle(self, *args, **kwargs):
        self.stdout.write("Downloading full location data...")
        url = "https://raw.githubusercontent.com/ngabovictor/Rwanda/master/data.json"
        
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                data = json.loads(response.read().decode())
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"Download failed: {e}"))
            return

        for p_data in data:
            if not isinstance(p_data, dict):
                continue
            
            # 1. Create Province (Required for Districts)
            p_name = p_data.get('name', p_data.get('province'))
            province, _ = Province.objects.get_or_create(
                name_en=p_name,
                defaults={'code': self.generate_code(p_name)}
            )

            for d_data in p_data.get('districts', []):
                if not isinstance(d_data, dict):
                    continue
                
                # 2. Create District (Required for Sectors)
                d_name = d_data.get('name', d_data.get('district'))
                district, _ = District.objects.get_or_create(
                    name_en=d_name, 
                    province=province,
                    defaults={'code': self.generate_code(d_name)}
                )

                # 3. Create Sectors
                for s_entry in d_data.get('sectors', []):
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

        self.stdout.write(self.style.SUCCESS(f"✅ DONE! P: {Province.objects.count()}, D: {District.objects.count()}, S: {Sector.objects.count()}"))
