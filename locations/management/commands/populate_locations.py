from django.core.management.base import BaseCommand
from locations.models import Province, District, Sector


class Command(BaseCommand):
    help = "Populate Rwanda Provinces, Districts, and Sectors (Official & Accurate)"

    def handle(self, *args, **options):
        # Clear existing data
        Sector.objects.all().delete()
        District.objects.all().delete()
        Province.objects.all().delete()

        # Provinces
        provinces_data = {
            "Kigali City": {
                "rw": "Umujyi wa Kigali",
                "districts": {
                    "Gasabo": [
                        "Bumbogo", "Gatsata", "Jali", "Gikomero", "Gisozi",
                        "Jabana", "Kacyiru", "Kimihurura", "Kimironko",
                        "Kinyinya", "Ndera", "Nduba", "Remera",
                        "Rusororo", "Rutunga"
                    ],
                    "Kicukiro": [
                        "Gahanga", "Gatenga", "Gikondo", "Kagarama",
                        "Kanombe", "Kicukiro", "Kigarama",
                        "Masaka", "Niboye", "Nyarugunga"
                    ],
                    "Nyarugenge": [
                        "Gitega", "Kanyinya", "Kigali", "Kimisagara",
                        "Mageragere", "Muhima", "Nyakabanda",
                        "Nyamirambo", "Nyarugenge", "Rwezamenyo"
                    ]
                }
            },

            "Northern Province": {
                "rw": "Intara y'Amajyaruguru",
                "districts": {
                    "Burera": [
                        "Bungwe", "Butaro", "Cyanika", "Gahunga",
                        "Gatebe", "Gitovu", "Kagogo", "Kinoni",
                        "Kinyababa", "Kivuye", "Nemba",
                        "Rugarama", "Rugengabari", "Ruhunde",
                        "Rusarabuye", "Rwerere"
                    ],
                    "Gakenke": [
                        "Busengo", "Coko", "Cyabingo", "Gakenke",
                        "Gashenyi", "Janja", "Kamubuga",
                        "Karambo", "Kivuruga", "Mataba",
                        "Minazi", "Mugunga", "Muhondo",
                        "Muyongwe", "Muzo", "Nemba",
                        "Ruli", "Rusasa", "Rushashi"
                    ],
                    "Gicumbi": [
                        "Bukure", "Bwisige", "Byumba", "Cyumba",
                        "Giti", "Kaniga", "Manyagiro",
                        "Miyove", "Kageyo", "Mukarange",
                        "Mutete", "Nyamiyaga", "Nyankenke",
                        "Rubaya", "Rukomo", "Rushaki",
                        "Rutare", "Ruvune", "Rwamiko",
                        "Shangasha"
                    ],
                    "Musanze": [
                        "Busogo", "Cyuve", "Gacaca", "Gashaki",
                        "Gataraga", "Kimonyi", "Kinigi",
                        "Muhoza", "Muko", "Musanze",
                        "Nkotsi", "Nyange", "Remera",
                        "Rwaza", "Shingiro"
                    ],
                    "Rulindo": [
                        "Base", "Burega", "Bushoki", "Buyoga",
                        "Cyinzuzi", "Cyungo", "Kinihira",
                        "Kisaro", "Masoro", "Mbogo",
                        "Murambi", "Ngoma", "Ntarabana",
                        "Rukozo", "Rusiga", "Shyorongi",
                        "Tumba"
                    ]
                }
            },

            "Southern Province": {
                "rw": "Intara y'Amajyepfo",
                "districts": {
                    "Gisagara": [
                        "Gikonko", "Gishubi", "Kansi", "Kibilizi",
                        "Kigembe", "Mamba", "Muganza",
                        "Mugombwa", "Mukindo", "Musha",
                        "Ndora", "Nyanza", "Save"
                    ],
                    "Huye": [
                        "Gishamvu", "Huye", "Karama", "Kigoma",
                        "Kinazi", "Maraba", "Mbazi",
                        "Mukura", "Ngoma", "Ruhashya",
                        "Rusatira", "Rwaniro", "Simbi",
                        "Tumba"
                    ],
                    "Kamonyi": [
                        "Gacurabwenge", "Karama", "Kayenzi",
                        "Kayumbu", "Mugina", "Musambira",
                        "Ngamba", "Nyamiyaga", "Nyarubaka",
                        "Rugalika", "Rukoma", "Runda"
                    ],
                    "Muhanga": [
                        "Cyeza", "Kabacuzi", "Kibangu",
                        "Kiyumba", "Muhanga", "Mushishiro",
                        "Nyabinoni", "Nyamabuye",
                        "Nyarusange", "Rongi", "Rugendabari",
                        "Shyogwe"
                    ],
                    "Nyamagabe": [
                        "Buruhukiro", "Cyanika", "Gatare",
                        "Kaduha", "Kamegeri", "Kibirizi",
                        "Kibumbwe", "Kitabi", "Mbazi",
                        "Mugano", "Musange", "Musebeya",
                        "Nkomane", "Tare", "Uwinkingi"
                    ],
                    "Nyanza": [
                        "Busasamana", "Busoro", "Cyabakamyi",
                        "Kibirizi", "Kigoma", "Mukingo",
                        "Muyira", "Ntyazo", "Nyagisozi",
                        "Rwabicuma"
                    ],
                    "Nyaruguru": [
                        "Busanze", "Cyahinda", "Kibeho",
                        "Kivu", "Mata", "Muganza",
                        "Munini", "Ngera", "Ngoma",
                        "Nyabimata", "Nyagisozi",
                        "Ruheru", "Ruramba", "Rusenge"
                    ],
                    "Ruhango": [
                        "Bweramana", "Byimana", "Kabagari",
                        "Kinazi", "Kinihira", "Mbuye",
                        "Mwendo", "Ntongwe", "Ruhango"
                    ]
                }
            },

            "Eastern Province": {
                "rw": "Intara y'Iburasirazuba",
                "districts": {
                    "Bugesera": [
                        "Gashora", "Juru", "Kamabuye", "Mareba",
                        "Mayange", "Musenyi", "Mwogo",
                        "Ngeruka", "Ntarama", "Nyamata",
                        "Nyarugenge", "Rilima", "Ruhuha",
                        "Rweru", "Shyara"
                    ],
                    "Gatsibo": [
                        "Gasange", "Gatsibo", "Gitoki",
                        "Kabarore", "Kageyo", "Kiramuruzi",
                        "Kiziguro", "Muhura", "Murambi",
                        "Ngarama", "Nyagihanga", "Remera",
                        "Rugarama", "Rwimbogo"
                    ],
                    "Kayonza": [
                        "Gahini", "Kabare", "Kabarondo",
                        "Mukarange", "Murama", "Murundi",
                        "Mwiri", "Ndego", "Nyamirama",
                        "Rukara", "Ruramira"
                    ],
                    "Kirehe": [
                        "Gahara", "Gatore", "Kigarama",
                        "Kigina", "Kirehe", "Mahama",
                        "Mpanga", "Musaza", "Mushikiri",
                        "Nasho", "Nyamugari", "Nyarubuye"
                    ],
                    "Ngoma": [
                        "Gashanda", "Jarama", "Karembo",
                        "Kazo", "Kibungo", "Mugesera",
                        "Murama", "Mutenderi", "Remera",
                        "Rukira", "Rukumberi",
                        "Rurenge", "Sake", "Zaza"
                    ],
                    "Nyagatare": [
                        "Gatunda", "Karama", "Karangazi",
                        "Katabagemu", "Kiyombe",
                        "Matimba", "Mimuri", "Mukama",
                        "Musheli", "Nyagatare",
                        "Rukomo", "Rwempasha",
                        "Rwimiyaga", "Tabagwe"
                    ],
                    "Rwamagana": [
                        "Fumbwe", "Gahengeri", "Gishali",
                        "Karenge", "Kigabiro", "Muhazi",
                        "Munyaga", "Munyiginya",
                        "Musha", "Muyumbu", "Mwulire",
                        "Nyakariro", "Nzige", "Rubona"
                    ]
                }
            },

            "Western Province": {
                "rw": "Intara y'Iburengerazuba",
                "districts": {
                    "Karongi": [
                        "Bwishyura", "Gashali", "Gishyita",
                        "Gitesi", "Mubuga", "Murambi",
                        "Murundi", "Mutuntu", "Rubengera",
                        "Rugabano", "Ruganda", "Rwankuba",
                        "Twumba"
                    ],
                    "Ngororero": [
                        "Bwira", "Gatumba", "Hindiro",
                        "Kabaya", "Kageyo", "Kavumu",
                        "Matyazo", "Muhanda", "Muhororo",
                        "Ndaro", "Ngororero", "Nyange",
                        "Sovu"
                    ],
                    "Nyabihu": [
                        "Bigogwe", "Jenda", "Jomba",
                        "Kabatwa", "Karago", "Kintobo",
                        "Mukamira", "Muringa",
                        "Rambura", "Rugera",
                        "Rurembo", "Shyira"
                    ],
                    "Nyamasheke": [
                        "Bushekeri", "Bushenge", "Cyato",
                        "Gihombo", "Kagano", "Kanjongo",
                        "Karambi", "Karengera",
                        "Kirimbi", "Macuba",
                        "Mahembe", "Nyabitekeri",
                        "Rangiro", "Ruharambuga",
                        "Shangi"
                    ],
                    "Rubavu": [
                        "Bugeshi", "Busasamana", "Cyanzarwe",
                        "Gisenyi", "Kanama", "Kanzenze",
                        "Mudende", "Nyakiriba",
                        "Nyamyumba", "Nyundo",
                        "Rubavu", "Rugerero"
                    ],
                    "Rutsiro": [
                        "Boneza", "Gihango", "Kigeyo",
                        "Kivumu", "Manihira", "Mukura",
                        "Murunda", "Musasa",
                        "Mushonyi", "Mushubati",
                        "Nyabirasi", "Ruhango",
                        "Rusebeya"
                    ],
                    "Rusizi": [
                        "Bugarama", "Butare", "Bweyeye",
                        "Gashonga", "Giheke", "Gihundwe",
                        "Gikundamvura", "Gitambi",
                        "Kamembe", "Muganza",
                        "Mururu", "Nkanka", "Nkombo",
                        "Nkungu", "Nyakabuye",
                        "Nyakarenzo", "Nzahaha",
                        "Rwimbogo"
                    ]
                }
            }
        }

        sector_counter = 1
        province_counter = 1
        district_counter = 1

        for prov_en, prov_data in provinces_data.items():
            province = Province.objects.create(
                name_en=prov_en,
                name_rw=prov_data["rw"],
                code=f"PRV{province_counter:02d}"
            )
            province_counter += 1

            for dist_en, sectors in prov_data["districts"].items():
                district = District.objects.create(
                    province=province,
                    name_en=dist_en,
                    name_rw=dist_en,
                    code=f"DST{district_counter:03d}"
                )
                district_counter += 1

                for sector in sectors:
                    Sector.objects.create(
                        district=district,
                        name_en=sector,
                        name_rw=sector,
                        code=f"SEC{sector_counter:05d}"
                    )
                    sector_counter += 1

        self.stdout.write(self.style.SUCCESS(
            f"✅ Rwanda locations populated successfully:\n"
            f"- 5 Provinces\n"
            f"- 30 Districts\n"
            f"- {sector_counter - 1} Sectors"
        ))


