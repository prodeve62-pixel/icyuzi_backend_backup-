import json
import urllib.request
import random
import string
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds Rwanda Locations with UNIQUE codes to prevent IntegrityError.'

    def generate_code(self, prefix):
        """Generates a random code like 'KIG-X92' to ensure uniqueness."""
        chars = string.ascii_uppercase + string.digits
        suffix = ''.join(random.choices(chars, k=4))
        return f"{prefix[:3].upper()}-{suffix}"

    def handle(self, *args, **kwargs):
        self.stdout.write("Starting seed process with unique codes...")

        # --- PART 1: HARDCODED DATA (Kigali & Structures) ---
        rwanda_structure = {
            "Kigali City": ["Gasabo", "Kicukiro", "Nyarugenge"],
            "Northern Province": ["Burera", "Gakenke", "Gicumbi", "Musanze", "Rulindo"],
            "Southern Province": ["Gisagara", "Huye", "Kamonyi", "Muhanga", "Nyamagabe", "Nyanza", "Nyaruguru", "Ruhango"],
            "Eastern Province": ["Bugesera", "Gatsibo", "Kayonza", "Kirehe", "Ngoma", "Nyagatare", "Rwamagana"],
            "Western Province": ["Karongi", "Ngororero", "Nyabihu", "Nyamasheke", "Rubavu", "Rusizi", "Rutsiro"]
        }

        # 1. Create Structure
        for prov_name, districts in rwanda_structure.items():
            province, _ = Province.objects.get_or_create(
                name_en=prov_name,
                defaults={'code': self.generate_code(prov_name)}
            )
            
            for dist_name in districts:
                District.objects.get_or_create(
                    name_en=dist_name, 
                    province=province,
                    defaults={'code': self.generate_code(dist_name)}
                )

        self.stdout.write(self.style.SUCCESS("✅ Provinces and Districts created."))

        # --- PART 2: DOWNLOAD FULL SECTOR LIST ---
        url = "https://raw.githubusercontent.com/ngabovictor/Rwanda/master/data.json"
        
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                data = json.loads(response.read().decode())
                
                for p_data in data:
                    # SAFETY CHECK: If p_data is just a string, skip it
                    if isinstance(p_data, str): continue
                    
                    p_name = p_data.get('name', p_data.get('province'))
                    # Match Province
                    try:
                        province = Province.objects.get(name_en__iexact=p_name)
                    except Province.DoesNotExist:
                        continue 

                    for d_data in p_data.get('districts', []):
                        # SAFETY CHECK: If district data is a string, skip it
                        if isinstance(d_data, str): continue

                        d_name = d_data.get('name', d_data.get('district'))
                        # Match District
                        try:
                            district = District.objects.get(name_en__iexact=d_name, province=province)
                        except District.DoesNotExist:
                            continue

                        # Create Sectors with UNIQUE CODES
                        for s_entry in d_data.get('sectors', []):
                            # SAFETY CHECK: Handle both strings and objects
                            if isinstance(s_entry, str):
                                s_name = s_entry
                            else:
                                s_name = s_entry.get('name', s_entry.get('sector'))
                            
                            Sector.objects.get_or_create(
                                name_en=s_name, 
                                district=district,
                                defaults={'code': self.generate_code(s_name)}
                            )
                            
            self.stdout.write(self.style.SUCCESS(f"✅ Full Sector List Populated! Total Sectors: {Sector.objects.count()}"))
            
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"⚠️ Download failed: {e}"))

        # Final Stats
        p_count = Province.objects.count()
        d_count = District.objects.count()
        s_count = Sector.objects.count()
        self.stdout.write(self.style.SUCCESS(f"✅ Final counts: {p_count} Provinces, {d_count} Districts, {s_count} Sectors"))
