import random
import string
from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector

class Command(BaseCommand):
    help = 'Seeds Rwanda Provinces, Districts, and Sectors with hardcoded data.'

    def generate_code(self, prefix):
        chars = string.ascii_uppercase + string.digits
        return f"{prefix[:3].upper()}-{''.join(random.choices(chars, k=3))}"

    def handle(self, *args, **kwargs):
        self.stdout.write("Seeding Rwanda location data...")
        
        RWANDA_DATA = {
            "Kigali": {
                "Gasabo": ["Bumbogo", "Gisozi", "Gitwamdudu", "Kacyiru", "Kibagabaga", "Kimironko", "Kinigi", "Kinyinya", "Ndera", "Rusororo"],
                "Kicukiro": ["Bugesera", "Gatenga", "Kagarama", "Kanombe", "Kicukiro", "Masaka", "Niboye"],
                "Nyarugenge": ["Akagali", "Cyungo", "Gitega", "Kagugu", "Kageyo", "Kamatamu", "Kamukubwa", "Nyamirabo", "Nyamulinda", "Nyarugenge"]
            },
            "South Province": {
                "Bugesera": ["Bugara", "Bugesera", "Gisagara", "Kamabuye", "Kamonyi", "Kayonza", "Maraba", "Nyabihu", "Ruhuha", "Rufunzo"],
                "Gisagara": ["Buruhukiro", "Gisagara", "Kabiza", "Karasansya", "Mugom", "Murama", "Nkombo", "Ruharambiza", "Ruhashya", "Rusizo"],
                "Huye": ["Gisagara", "Huye", "Kigoma", "Kinazi", "Kinihira", "Kishore", "Kumbugaby", "Ruhashya", "Rusiziro", "Taba"],
                "Isingiro": ["Bushenge", "Gashobora", "Gashora", "Kigeyo", "Kigoma", "Kirambi", "Ngambi", "Rudaciro", "Rugenda", "Ruharambiza"],
                "Kamonyi": ["Gacurabwenge", "Gashora", "Kamonyi", "Karugarama", "Kayonza", "Kinazi", "Mataba", "Rukozo", "Rusororo", "Shyira"],
                "Kansi": ["Gasaka", "Gathara", "Gisagara", "Gitongoji", "Indatwa", "Kansi", "Kibayi", "Kigoma", "Rubona", "Ruharambiza"],
                "Karezi": ["Gisagara", "Giteranyi", "Kagina", "Kamonyi", "Karezi", "Kayonza", "Rubona", "Ruhashya", "Ruliba", "Rutshiro"],
                "Kirehe": ["Cyato", "Gasaka", "Gishora", "Gitega", "Kansi", "Karezi", "Kayonza", "Kigarama", "Kirehe", "Kirigiti"],
                "Muhanga": ["Gakenke", "Gicumbi", "Gisagara", "Gituro", "Kabuye", "Kagarama", "Kanombe", "Kanyago", "Karama", "Kayonza"]
            },
            "North Province": {
                "Burera": ["Butaro", "Byumba", "Gacaca", "Gakenke", "Gatebe", "Gitongoji", "Janja", "Kigali", "Matimba", "Musanze"],
                "Gakenke": ["Bugabarite", "Gicumbi", "Gitarama", "Gituro", "Kabat", "Kabuye", "Kagoma", "Kanombe", "Kanuba", "Karaba"],
                "Gicumbi": ["Gacaca", "Gakoma", "Gashora", "Gateke", "Gishwati", "Gitare", "Gitega", "Gitoki", "Janja", "Kaniga"],
                "Musanze": ["Birara", "Bugabire", "Busogo", "Busondo", "Gashora", "Gashugi", "Gasiza", "Gatebe", "Gatsibu", "Gitsizira"],
                "Ruhengeri": ["Bugoyi", "Bugabarite", "Burera", "Bwisige", "Gicumbi", "Gitaba", "Gituza", "Janja", "Kinigi", "Kinoza"]
            },
            "East Province": {
                "Bugesera": ["Bugara", "Bugesera", "Gisagara", "Kamabuye", "Kamonyi", "Kayonza", "Maraba", "Nyabihu", "Ruhuha", "Rufunzo"],
                "Gatsibo": ["Bugesera", "Gahini", "Gakenke", "Gitara", "Gitega", "Kayonza", "Kinihira", "Kinyami", "Kiziguro", "Nyagatare"],
                "Kayonza": ["Bushenge", "Gashora", "Gasiza", "Gitara", "Kabare", "Kabuye", "Kagarama", "Kanyago", "Kayonza", "Kirehe"],
                "Kirehe": ["Cyato", "Gasaka", "Gishora", "Gitega", "Kansi", "Karezi", "Kayonza", "Kigarama", "Kirehe", "Kirigiti"],
                "Ngoma": ["Gashora", "Gitabi", "Gitara", "Gitega", "Kanombe", "Karama", "Kayonza", "Kirehe", "Kiziguro", "Nyagatare"],
                "Nyagatare": ["Bugesera", "Gahini", "Gasashi", "Gasiza", "Gitara", "Gitega", "Kabuye", "Kanyiga", "Kayonza", "Nyagatare"],
                "Rwamagana": ["Gashora", "Gitara", "Gitega", "Kabare", "Kabeza", "Kagarama", "Kagohe", "Kanombe", "Kayonza", "Rwamagana"]
            },
            "West Province": {
                "Buundi": ["Bugarama", "Bugene", "Bukungu", "Gitanga", "Gitarama", "Gitaramuka", "Giteka", "Gitwe", "Kagote", "Karongi"],
                "Gakenke": ["Bugabarite", "Gicumbi", "Gitarama", "Gituro", "Kabat", "Kabuye", "Kagoma", "Kanombe", "Kanuba", "Karaba"],
                "Gitarama": ["Bugesera", "Gashora", "Gitarama", "Gitaramuka", "Giteka", "Gitwe", "Kagote", "Kamonyi", "Kanombe", "Kayonza"],
                "Kabale": ["Bugera", "Bugomora", "Bukungu", "Busungu", "Gakenke", "Gashora", "Gatwe", "Kabarole", "Kabara", "Kabazinduka"],
                "Karongi": ["Bugarama", "Bugene", "Bukungu", "Gitanga", "Gitare", "Gitaramo", "Giteka", "Gitwe", "Kagote", "Karongi"],
                "Karongi": ["Bugarama", "Bugene", "Bukungu", "Gitanga", "Gitare", "Gitarama", "Giteka", "Gitwe", "Kagote", "Karongi"],
                "Kisoro": ["Bguma", "Bukimbiri", "Bukombe", "Busanza", "Busiro", "Gakenke", "Gashora", "Gatera", "Kabale", "Kabisira"],
                "Muhanga": ["Gakenke", "Gicumbi", "Gisagara", "Gituro", "Kabuye", "Kagarama", "Kanombe", "Kanyago", "Karama", "Kayonza"],
                "Nyamasheke": ["Bugara", "Bugene", "Bukungu", "Bunyogasani", "Bushenge", "Busire", "Gitarama", "Giteka", "Gitwe", "Kagote"],
                "Nyaruguru": ["Bugara", "Bukoma", "Bukungu", "Bushenge", "Busire", "Butare", "Gatwe", "Giteka", "Gitwe", "Kagote"],
                "Nyungwe": ["Bugara", "Bugene", "Bukungu", "Bunyogasani", "Bushenge", "Busire", "Gitarama", "Giteka", "Gitwe", "Kagote"],
                "Rubavu": ["Bugarama", "Bugene", "Bukungu", "Gitanga", "Gitare", "Gitarama", "Giteka", "Gitwe", "Kagote", "Karongi"],
                "Rutsiro": ["Bugara", "Bugene", "Bukungu", "Bunyogasani", "Bushenge", "Busire", "Gitarama", "Giteka", "Gitwe", "Kagote"],
                "Rusizi": ["Bugara", "Bugene", "Bukungu", "Gitanga", "Gitare", "Gitarama", "Giteka", "Gitwe", "Kagote", "Rusizi"]
            }
        }
        
        province_count = 0
        district_count = 0
        sector_count = 0
        
        for province_name, districts in RWANDA_DATA.items():
            province, _ = Province.objects.get_or_create(
                name_en=province_name,
                defaults={'code': self.generate_code(province_name)}
            )
            province_count += 1
            
            for district_name, sectors in districts.items():
                district, _ = District.objects.get_or_create(
                    name_en=district_name,
                    province=province,
                    defaults={'code': self.generate_code(district_name)}
                )
                district_count += 1
                
                for sector_name in sectors:
                    sector, _ = Sector.objects.get_or_create(
                        name_en=sector_name,
                        district=district,
                        defaults={'code': self.generate_code(sector_name)}
                    )
                    sector_count += 1
        
        self.stdout.write(self.style.SUCCESS(f"✅ DONE! Provinces: {province_count}, Districts: {district_count}, Sectors: {sector_count}"))
