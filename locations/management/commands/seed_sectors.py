import json
import urllib.request
import random
import string
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds all Rwanda Sectors with robust error handling and unique codes.'

    def generate_code(self, prefix):
        """Generates a unique code like KIG-8X2 to avoid IntegrityError"""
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
            if isinstance(p_data, str):
                continue  # Skip bad data
            
            # Find Province
            p_name = p_data.get('name', p_data.get('province'))
            try:
                province = Province.objects.get(name_en__iexact=p_name)
            except Province.DoesNotExist:
                continue 

            for d_data in p_data.get('districts', []):
                if isinstance(d_data, str):
                    continue
                
                # Find District
                d_name = d_data.get('name', d_data.get('district'))
                try:
                    district = District.objects.get(name_en__iexact=d_name, province=province)
                except District.DoesNotExist:
                    continue

                # Add Sectors
                for s_entry in d_data.get('sectors', []):
                    # Handle both "SectorName" strings and {"name": "SectorName"} objects
                    if isinstance(s_entry, str):
                        s_name = s_entry
                    else:
                        s_name = s_entry.get('name', s_entry.get('sector'))
                    
                    # Create with Unique Code
                    Sector.objects.get_or_create(
                        name_en=s_name, 
                        district=district,
                        defaults={'code': self.generate_code(s_name)}
                    )

        self.stdout.write(self.style.SUCCESS(f"✅ Success! Sectors populated."))
