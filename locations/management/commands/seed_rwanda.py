import json
import urllib.request
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds the database with Rwanda Provinces, Districts, and Sectors.'

    def handle(self, *args, **kwargs):
        self.stdout.write("Starting data seeding...")

        # --- PART 1: HARDCODED DATA (Guaranteed to work) ---
        # This ensures the main structure exists even if internet fails.

        rwanda_structure = {
            "Kigali City": {
                "Gasabo": ["Bumbogo", "Gatsata", "Gikomero", "Gisozi", "Jabana", "Jali", "Kacyiru", "Kimihurura", "Kimironko", "Kinyinya", "Ndera", "Nduba", "Remera", "Rusororo", "Rutunga"],
                "Kicukiro": ["Gahanga", "Gatenga", "Gikondo", "Kagarama", "Kanombe", "Kicukiro", "Kigarama", "Masaka", "Niboye", "Nyarugunga"],
                "Nyarugenge": ["Gitega", "Kanyinya", "Kigali", "Kimisagara", "Mageragere", "Muhima", "Nyakabanda", "Nyamirambo", "Nyarugenge", "Rwezamenyo"]
            },
            "Northern Province": {
                "Burera": [], "Gakenke": [], "Gicumbi": [], "Musanze": [], "Rulindo": []
            },
            "Southern Province": {
                "Gisagara": [], "Huye": [], "Kamonyi": [], "Muhanga": [], "Nyamagabe": [], "Nyanza": [], "Nyaruguru": [], "Ruhango": []
            },
            "Eastern Province": {
                "Bugesera": [], "Gatsibo": [], "Kayonza": [], "Kirehe": [], "Ngoma": [], "Nyagatare": [], "Rwamagana": []
            },
            "Western Province": {
                "Karongi": [], "Ngororero": [], "Nyabihu": [], "Nyamasheke": [], "Rubavu": [], "Rusizi": [], "Rutsiro": []
            }
        }

        # 1. Create Hardcoded Locations
        for prov_name, districts in rwanda_structure.items():
            province, _ = Province.objects.get_or_create(name_en=prov_name)
            self.stdout.write(f"Processing Province: {prov_name}")

            for dist_name, sectors in districts.items():
                district, _ = District.objects.get_or_create(name_en=dist_name, province=province)

                # Create the hardcoded sectors (Kigali)
                for sect_name in sectors:
                    Sector.objects.get_or_create(name_en=sect_name, district=district)

        self.stdout.write(self.style.SUCCESS("✅ Basic Structure (Provinces/Districts/Kigali) created."))

        # --- PART 2: DOWNLOAD FULL DATA (For the remaining 380+ sectors) ---
        self.stdout.write("Attempting to download full sector list for remaining provinces...")

        url = "https://raw.githubusercontent.com/ngabovictor/Rwanda/master/data.json"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                data = json.loads(response.read().decode())

                for p_data in data:
                    # Handle flexible key names (some JSONs use 'name', some 'province')
                    p_name = p_data.get('name', p_data.get('province'))
                    if not p_name:
                        continue

                    # We match existing provinces by name
                    try:
                        province = Province.objects.get(name_en__iexact=p_name)
                    except Province.DoesNotExist:
                        continue  # Skip if province name doesn't match our hardcoded list

                    for d_data in p_data.get('districts', []):
                        d_name = d_data.get('name', d_data.get('district'))
                        try:
                            district = District.objects.get(name_en__iexact=d_name, province=province)
                        except District.DoesNotExist:
                            continue

                        # Create Sectors
                        for s_entry in d_data.get('sectors', []):
                            s_name = s_entry if isinstance(s_entry, str) else s_entry.get('name', s_entry.get('sector'))
                            Sector.objects.get_or_create(name_en=s_name, district=district)

            self.stdout.write(self.style.SUCCESS("✅ Full Sector List Downloaded & Merged!"))

        except Exception as e:
            self.stdout.write(self.style.WARNING(f"⚠️ Could not download full list ({e}). Using hardcoded data only."))

        # Final Stats
        p_count = Province.objects.count()
        d_count = District.objects.count()
        s_count = Sector.objects.count()
        self.stdout.write(self.style.SUCCESS(f"Final Counts: {p_count} Provinces, {d_count} Districts, {s_count} Sectors."))
