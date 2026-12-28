"""Mała baza lotnisk i regionów.

Służy do trzech rzeczy:
* ładnych nazw w powiadomieniach (BKK -> "Bangkok, Tajlandia"),
* rozpoznawania regionu (limity cenowe radaru czarterów),
* dopasowania ofert opisanych tylko tekstem ("Tajlandia - Phuket") do kierunków.

Tabela jest celowo ręczna i niewielka - obejmuje lotniska wylotowe w zasięgu
Polski oraz popularne kierunki dalekie. Nieznany kod nie jest błędem: oferta
po prostu pokaże sam kod IATA.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Tuple

# Regiony używane w limitach cenowych
EUROPE = "EUROPE"
NEAR = "NEAR"                    # Turcja, Egipt, Maroko, Kaukaz... (średni dystans)
MIDDLE_EAST = "MIDDLE_EAST"
ASIA = "ASIA"
AFRICA = "AFRICA"
NORTH_AMERICA = "NORTH_AMERICA"
CARIBBEAN = "CARIBBEAN"
LATIN_AMERICA = "LATIN_AMERICA"
OCEANIA = "OCEANIA"

LONG_HAUL_REGIONS = {
    MIDDLE_EAST, ASIA, AFRICA, NORTH_AMERICA, CARIBBEAN, LATIN_AMERICA, OCEANIA,
}

REGION_LABELS: Dict[str, str] = {
    EUROPE: "🇪🇺 Europa",
    NEAR: "🌅 Bliski zasięg",
    MIDDLE_EAST: "🕌 Bliski Wschód",
    ASIA: "🌏 Azja",
    AFRICA: "🌍 Afryka",
    NORTH_AMERICA: "🗽 Ameryka Północna",
    CARIBBEAN: "🏝 Karaiby",
    LATIN_AMERICA: "🌎 Ameryka Łacińska",
    OCEANIA: "🦘 Oceania",
}

# IATA -> (miasto, kraj, region)
AIRPORTS: Dict[str, Tuple[str, str, str]] = {
    # --- Polska ---
    "WAW": ("Warszawa", "Polska", EUROPE),
    "WMI": ("Warszawa-Modlin", "Polska", EUROPE),
    "RDO": ("Warszawa-Radom", "Polska", EUROPE),
    "KRK": ("Kraków", "Polska", EUROPE),
    "KTW": ("Katowice", "Polska", EUROPE),
    "GDN": ("Gdańsk", "Polska", EUROPE),
    "WRO": ("Wrocław", "Polska", EUROPE),
    "POZ": ("Poznań", "Polska", EUROPE),
    "RZE": ("Rzeszów", "Polska", EUROPE),
    "LUZ": ("Lublin", "Polska", EUROPE),
    "SZZ": ("Szczecin", "Polska", EUROPE),
    "BZG": ("Bydgoszcz", "Polska", EUROPE),
    "LCJ": ("Łódź", "Polska", EUROPE),
    "SZY": ("Olsztyn-Szymany", "Polska", EUROPE),
    "IEG": ("Zielona Góra", "Polska", EUROPE),
    # --- Huby w zasięgu Polski ---
    "BER": ("Berlin", "Niemcy", EUROPE),
    "LEJ": ("Lipsk", "Niemcy", EUROPE),
    "DRS": ("Drezno", "Niemcy", EUROPE),
    "HAM": ("Hamburg", "Niemcy", EUROPE),
    "FRA": ("Frankfurt", "Niemcy", EUROPE),
    "HHN": ("Frankfurt-Hahn", "Niemcy", EUROPE),
    "MUC": ("Monachium", "Niemcy", EUROPE),
    "DUS": ("Düsseldorf", "Niemcy", EUROPE),
    "CGN": ("Kolonia", "Niemcy", EUROPE),
    "STR": ("Stuttgart", "Niemcy", EUROPE),
    "HAJ": ("Hanower", "Niemcy", EUROPE),
    "NUE": ("Norymberga", "Niemcy", EUROPE),
    "PRG": ("Praga", "Czechy", EUROPE),
    "BRQ": ("Brno", "Czechy", EUROPE),
    "OSR": ("Ostrawa", "Czechy", EUROPE),
    "VIE": ("Wiedeń", "Austria", EUROPE),
    "BTS": ("Bratysława", "Słowacja", EUROPE),
    "KSC": ("Koszyce", "Słowacja", EUROPE),
    "BUD": ("Budapeszt", "Węgry", EUROPE),
    "VNO": ("Wilno", "Litwa", EUROPE),
    "KUN": ("Kowno", "Litwa", EUROPE),
    "RIX": ("Ryga", "Łotwa", EUROPE),
    "CPH": ("Kopenhaga", "Dania", EUROPE),
    "ARN": ("Sztokholm", "Szwecja", EUROPE),
    "OSL": ("Oslo", "Norwegia", EUROPE),
    "HEL": ("Helsinki", "Finlandia", EUROPE),
    "AMS": ("Amsterdam", "Holandia", EUROPE),
    "EIN": ("Eindhoven", "Holandia", EUROPE),
    "BRU": ("Bruksela", "Belgia", EUROPE),
    "CRL": ("Bruksela-Charleroi", "Belgia", EUROPE),
    "CDG": ("Paryż", "Francja", EUROPE),
    "ORY": ("Paryż-Orly", "Francja", EUROPE),
    "BVA": ("Paryż-Beauvais", "Francja", EUROPE),
    "LHR": ("Londyn Heathrow", "Wielka Brytania", EUROPE),
    "LGW": ("Londyn Gatwick", "Wielka Brytania", EUROPE),
    "STN": ("Londyn Stansted", "Wielka Brytania", EUROPE),
    "LTN": ("Londyn Luton", "Wielka Brytania", EUROPE),
    "MAN": ("Manchester", "Wielka Brytania", EUROPE),
    "DUB": ("Dublin", "Irlandia", EUROPE),
    "ZRH": ("Zurych", "Szwajcaria", EUROPE),
    "GVA": ("Genewa", "Szwajcaria", EUROPE),
    "MXP": ("Mediolan", "Włochy", EUROPE),
    "BGY": ("Mediolan-Bergamo", "Włochy", EUROPE),
    "FCO": ("Rzym", "Włochy", EUROPE),
    "CIA": ("Rzym-Ciampino", "Włochy", EUROPE),
    "VCE": ("Wenecja", "Włochy", EUROPE),
    "BLQ": ("Bolonia", "Włochy", EUROPE),
    "NAP": ("Neapol", "Włochy", EUROPE),
    "MAD": ("Madryt", "Hiszpania", EUROPE),
    "BCN": ("Barcelona", "Hiszpania", EUROPE),
    "AGP": ("Malaga", "Hiszpania", EUROPE),
    "ALC": ("Alicante", "Hiszpania", EUROPE),
    "PMI": ("Majorka", "Hiszpania", EUROPE),
    "LIS": ("Lizbona", "Portugalia", EUROPE),
    "OPO": ("Porto", "Portugalia", EUROPE),
    "ATH": ("Ateny", "Grecja", EUROPE),
    "HER": ("Heraklion", "Grecja", EUROPE),
    "RHO": ("Rodos", "Grecja", EUROPE),
    "ZTH": ("Zakynthos", "Grecja", EUROPE),
    "KGS": ("Kos", "Grecja", EUROPE),
    "CFU": ("Korfu", "Grecja", EUROPE),
    "CHQ": ("Chania", "Grecja", EUROPE),
    "SMI": ("Samos", "Grecja", EUROPE),
    "MJT": ("Lesbos", "Grecja", EUROPE),
    "AOE": ("Eskisehir", "Turcja", EUROPE),
    "VRN": ("Werona", "Włochy", EUROPE),
    "CTA": ("Katania", "Włochy", EUROPE),
    "PMO": ("Palermo", "Włochy", EUROPE),
    "SUF": ("Lamezia Terme", "Włochy", EUROPE),
    "OLB": ("Olbia", "Włochy", EUROPE),
    "BRI": ("Bari", "Włochy", EUROPE),
    "TRN": ("Turyn", "Włochy", EUROPE),
    "PSA": ("Piza", "Włochy", EUROPE),
    "VAR": ("Warna", "Bułgaria", EUROPE),
    "BOJ": ("Burgas", "Bułgaria", EUROPE),
    "FAO": ("Faro", "Portugalia", EUROPE),
    "LEI": ("Almeria", "Hiszpania", EUROPE),
    "GRO": ("Gerona", "Hiszpania", EUROPE),
    "VLC": ("Walencja", "Hiszpania", EUROPE),
    "BIO": ("Bilbao", "Hiszpania", EUROPE),
    "SCQ": ("Santiago de Compostela", "Hiszpania", EUROPE),
    "SPU": ("Split", "Chorwacja", EUROPE),
    "DBV": ("Dubrownik", "Chorwacja", EUROPE),
    "RJK": ("Rijeka", "Chorwacja", EUROPE),
    "TIV": ("Tivat", "Czarnogóra", EUROPE),
    "TGD": ("Podgorica", "Czarnogóra", EUROPE),
    "CND": ("Konstanca", "Rumunia", EUROPE),
    "CLJ": ("Kluż", "Rumunia", EUROPE),
    "BBU": ("Bukareszt-Baneasa", "Rumunia", EUROPE),
    "SCV": ("Suczawa", "Rumunia", EUROPE),
    "SKP": ("Skopje", "Macedonia Północna", EUROPE),
    "PRN": ("Prisztina", "Kosowo", EUROPE),
    "SJJ": ("Sarajewo", "Bośnia i Hercegowina", EUROPE),
    "TZL": ("Tuzla", "Bośnia i Hercegowina", EUROPE),
    "TLL": ("Tallinn", "Estonia", EUROPE),
    "INN": ("Innsbruck", "Austria", EUROPE),
    "GRZ": ("Graz", "Austria", EUROPE),
    "LNZ": ("Linz", "Austria", EUROPE),
    "BSL": ("Bazylea", "Szwajcaria", EUROPE),
    "LYS": ("Lyon", "Francja", EUROPE),
    "NCE": ("Nicea", "Francja", EUROPE),
    "GNB": ("Grenoble", "Francja", EUROPE),
    "DTM": ("Dortmund", "Niemcy", EUROPE),
    "FMM": ("Memmingen", "Niemcy", EUROPE),
    "MST": ("Maastricht", "Holandia", EUROPE),
    "RTM": ("Rotterdam", "Holandia", EUROPE),
    "BLL": ("Billund", "Dania", EUROPE),
    "GOT": ("Göteborg", "Szwecja", EUROPE),
    "NYO": ("Sztokholm-Skavsta", "Szwecja", EUROPE),
    "VXE": ("Växjö", "Szwecja", EUROPE),
    "SCR": ("Sälen", "Szwecja", EUROPE),
    "BGO": ("Bergen", "Norwegia", EUROPE),
    "SVG": ("Stavanger", "Norwegia", EUROPE),
    "HAU": ("Haugesund", "Norwegia", EUROPE),
    "AES": ("Ålesund", "Norwegia", EUROPE),
    "TRF": ("Oslo-Torp", "Norwegia", EUROPE),
    "TKU": ("Turku", "Finlandia", EUROPE),
    "KTT": ("Kittilä", "Finlandia", EUROPE),
    "IVL": ("Ivalo", "Finlandia", EUROPE),
    "KAO": ("Kuusamo", "Finlandia", EUROPE),
    "KAJ": ("Kajaani", "Finlandia", EUROPE),
    "GLA": ("Glasgow", "Wielka Brytania", EUROPE),
    "NCL": ("Newcastle", "Wielka Brytania", EUROPE),
    "TAT": ("Poprad", "Słowacja", EUROPE),
    "RMO": ("Kiszyniów", "Mołdawia", EUROPE),
    "RBA": ("Rabat", "Maroko", NEAR),
    "TNG": ("Tanger", "Maroko", NEAR),
    "NDR": ("Nador", "Maroko", NEAR),
    "OUD": ("Wadżda", "Maroko", NEAR),
    "AHU": ("Al-Husajma", "Maroko", NEAR),
    "ORN": ("Oran", "Algieria", NEAR),
    "ALG": ("Algier", "Algieria", NEAR),
    "ASR": ("Kayseri", "Turcja", NEAR),
    "GZP": ("Gazipasa", "Turcja", NEAR),
    "SKG": ("Saloniki", "Grecja", EUROPE),
    "SOF": ("Sofia", "Bułgaria", EUROPE),
    "OTP": ("Bukareszt", "Rumunia", EUROPE),
    "BEG": ("Belgrad", "Serbia", EUROPE),
    "ZAG": ("Zagrzeb", "Chorwacja", EUROPE),
    "TIA": ("Tirana", "Albania", EUROPE),
    "MLA": ("Malta", "Malta", EUROPE),
    "LCA": ("Larnaka", "Cypr", EUROPE),
    "PFO": ("Pafos", "Cypr", EUROPE),
    "KEF": ("Reykjavik", "Islandia", EUROPE),
    # --- Bliski zasięg ---
    "IST": ("Stambuł", "Turcja", NEAR),
    "SAW": ("Stambuł-Sabiha", "Turcja", NEAR),
    "AYT": ("Antalya", "Turcja", NEAR),
    "ADB": ("Izmir", "Turcja", NEAR),
    "BJV": ("Bodrum", "Turcja", NEAR),
    "DLM": ("Dalaman", "Turcja", NEAR),
    "ESB": ("Ankara", "Turcja", NEAR),
    "HRG": ("Hurghada", "Egipt", NEAR),
    "SSH": ("Szarm el-Szejk", "Egipt", NEAR),
    "RMF": ("Marsa Alam", "Egipt", NEAR),
    "CAI": ("Kair", "Egipt", NEAR),
    "SPX": ("Kair-Giza", "Egipt", NEAR),
    "AGA": ("Agadir", "Maroko", NEAR),
    "RAK": ("Marrakesz", "Maroko", NEAR),
    "CMN": ("Casablanca", "Maroko", NEAR),
    "TUN": ("Tunis", "Tunezja", NEAR),
    "DJE": ("Dżerba", "Tunezja", NEAR),
    "NBE": ("Enfidha", "Tunezja", NEAR),
    "MIR": ("Monastyr", "Tunezja", NEAR),
    "TLV": ("Tel Awiw", "Izrael", NEAR),
    "AMM": ("Amman", "Jordania", NEAR),
    "AQJ": ("Akaba", "Jordania", NEAR),
    "TBS": ("Tbilisi", "Gruzja", NEAR),
    "KUT": ("Kutaisi", "Gruzja", NEAR),
    "BUS": ("Batumi", "Gruzja", NEAR),
    "EVN": ("Erywań", "Armenia", NEAR),
    "GYD": ("Baku", "Azerbejdżan", NEAR),
    "TFS": ("Teneryfa", "Hiszpania", NEAR),
    "LPA": ("Gran Canaria", "Hiszpania", NEAR),
    "FUE": ("Fuerteventura", "Hiszpania", NEAR),
    "ACE": ("Lanzarote", "Hiszpania", NEAR),
    "FNC": ("Madera", "Portugalia", NEAR),
    # --- Bliski Wschód ---
    "DXB": ("Dubaj", "ZEA", MIDDLE_EAST),
    "DWC": ("Dubaj-Al Maktoum", "ZEA", MIDDLE_EAST),
    "AUH": ("Abu Zabi", "ZEA", MIDDLE_EAST),
    "SHJ": ("Szardża", "ZEA", MIDDLE_EAST),
    "RKT": ("Ras al-Chajma", "ZEA", MIDDLE_EAST),
    "DOH": ("Doha", "Katar", MIDDLE_EAST),
    "MCT": ("Maskat", "Oman", MIDDLE_EAST),
    "SLL": ("Salala", "Oman", MIDDLE_EAST),
    "BAH": ("Bahrajn", "Bahrajn", MIDDLE_EAST),
    "KWI": ("Kuwejt", "Kuwejt", MIDDLE_EAST),
    "RUH": ("Rijad", "Arabia Saudyjska", MIDDLE_EAST),
    "JED": ("Dżudda", "Arabia Saudyjska", MIDDLE_EAST),
    "DMM": ("Dammam", "Arabia Saudyjska", MIDDLE_EAST),
    "MED": ("Medyna", "Arabia Saudyjska", MIDDLE_EAST),
    # --- Azja ---
    "BKK": ("Bangkok", "Tajlandia", ASIA),
    "DMK": ("Bangkok-Don Mueang", "Tajlandia", ASIA),
    "HKT": ("Phuket", "Tajlandia", ASIA),
    "KBV": ("Krabi", "Tajlandia", ASIA),
    "USM": ("Koh Samui", "Tajlandia", ASIA),
    "CNX": ("Chiang Mai", "Tajlandia", ASIA),
    "UTP": ("Pattaya", "Tajlandia", ASIA),
    "SGN": ("Ho Chi Minh", "Wietnam", ASIA),
    "HAN": ("Hanoi", "Wietnam", ASIA),
    "DAD": ("Da Nang", "Wietnam", ASIA),
    "CXR": ("Nha Trang", "Wietnam", ASIA),
    "PQC": ("Phu Quoc", "Wietnam", ASIA),
    "PNH": ("Phnom Penh", "Kambodża", ASIA),
    "KTI": ("Phnom Penh-Techo", "Kambodża", ASIA),
    "SAI": ("Siem Reap", "Kambodża", ASIA),
    "VTE": ("Wientian", "Laos", ASIA),
    "LPQ": ("Luang Prabang", "Laos", ASIA),
    "RGN": ("Rangun", "Mjanma", ASIA),
    "KUL": ("Kuala Lumpur", "Malezja", ASIA),
    "PEN": ("Penang", "Malezja", ASIA),
    "LGK": ("Langkawi", "Malezja", ASIA),
    "SIN": ("Singapur", "Singapur", ASIA),
    "DPS": ("Bali", "Indonezja", ASIA),
    "CGK": ("Dżakarta", "Indonezja", ASIA),
    "LOP": ("Lombok", "Indonezja", ASIA),
    "MNL": ("Manila", "Filipiny", ASIA),
    "CEB": ("Cebu", "Filipiny", ASIA),
    "HKG": ("Hongkong", "Hongkong", ASIA),
    "MFM": ("Makau", "Makau", ASIA),
    "TPE": ("Tajpej", "Tajwan", ASIA),
    "NRT": ("Tokio Narita", "Japonia", ASIA),
    "HND": ("Tokio Haneda", "Japonia", ASIA),
    "KIX": ("Osaka", "Japonia", ASIA),
    "NGO": ("Nagoja", "Japonia", ASIA),
    "FUK": ("Fukuoka", "Japonia", ASIA),
    "CTS": ("Sapporo", "Japonia", ASIA),
    "OKA": ("Okinawa", "Japonia", ASIA),
    "ICN": ("Seul", "Korea Południowa", ASIA),
    "PUS": ("Pusan", "Korea Południowa", ASIA),
    "PEK": ("Pekin", "Chiny", ASIA),
    "PKX": ("Pekin-Daxing", "Chiny", ASIA),
    "PVG": ("Szanghaj", "Chiny", ASIA),
    "CAN": ("Kanton", "Chiny", ASIA),
    "SZX": ("Shenzhen", "Chiny", ASIA),
    "CTU": ("Chengdu", "Chiny", ASIA),
    "TFU": ("Chengdu-Tianfu", "Chiny", ASIA),
    "XIY": ("Xi'an", "Chiny", ASIA),
    "KMG": ("Kunming", "Chiny", ASIA),
    "CKG": ("Chongqing", "Chiny", ASIA),
    "HGH": ("Hangzhou", "Chiny", ASIA),
    "SHA": ("Szanghaj-Hongqiao", "Chiny", ASIA),
    "DEL": ("Delhi", "Indie", ASIA),
    "BOM": ("Mumbaj", "Indie", ASIA),
    "GOI": ("Goa", "Indie", ASIA),
    "GOX": ("Goa-Mopa", "Indie", ASIA),
    "BLR": ("Bangalore", "Indie", ASIA),
    "MAA": ("Ćennaj", "Indie", ASIA),
    "COK": ("Koczin", "Indie", ASIA),
    "CCU": ("Kalkuta", "Indie", ASIA),
    "CMB": ("Kolombo", "Sri Lanka", ASIA),
    "HRI": ("Hambantota", "Sri Lanka", ASIA),
    "MLE": ("Male", "Malediwy", ASIA),
    "KTM": ("Katmandu", "Nepal", ASIA),
    "DAC": ("Dhaka", "Bangladesz", ASIA),
    "ISB": ("Islamabad", "Pakistan", ASIA),
    "TAS": ("Taszkent", "Uzbekistan", ASIA),
    "SKD": ("Samarkanda", "Uzbekistan", ASIA),
    "ALA": ("Ałmaty", "Kazachstan", ASIA),
    "NQZ": ("Astana", "Kazachstan", ASIA),
    "FRU": ("Biszkek", "Kirgistan", ASIA),
    "UBN": ("Ułan Bator", "Mongolia", ASIA),
    # --- Afryka ---
    "ZNZ": ("Zanzibar", "Tanzania", AFRICA),
    "DAR": ("Dar es Salaam", "Tanzania", AFRICA),
    "JRO": ("Kilimandżaro", "Tanzania", AFRICA),
    "MBA": ("Mombasa", "Kenia", AFRICA),
    "NBO": ("Nairobi", "Kenia", AFRICA),
    "ADD": ("Addis Abeba", "Etiopia", AFRICA),
    "EBB": ("Entebbe", "Uganda", AFRICA),
    "KGL": ("Kigali", "Rwanda", AFRICA),
    "MRU": ("Mauritius", "Mauritius", AFRICA),
    "SEZ": ("Mahé", "Seszele", AFRICA),
    "RUN": ("Reunion", "Reunion", AFRICA),
    "TNR": ("Antananarywa", "Madagaskar", AFRICA),
    "NOS": ("Nosy Be", "Madagaskar", AFRICA),
    "CPT": ("Kapsztad", "RPA", AFRICA),
    "JNB": ("Johannesburg", "RPA", AFRICA),
    "WDH": ("Windhuk", "Namibia", AFRICA),
    "VFA": ("Wodospady Wiktorii", "Zimbabwe", AFRICA),
    "SID": ("Sal", "Wyspy Zielonego Przylądka", AFRICA),
    "BVC": ("Boa Vista", "Wyspy Zielonego Przylądka", AFRICA),
    "RAI": ("Praia", "Wyspy Zielonego Przylądka", AFRICA),
    "DSS": ("Dakar", "Senegal", AFRICA),
    "BJL": ("Bandżul", "Gambia", AFRICA),
    "ACC": ("Akra", "Ghana", AFRICA),
    "LOS": ("Lagos", "Nigeria", AFRICA),
    # --- Ameryka Północna ---
    "JFK": ("Nowy Jork JFK", "USA", NORTH_AMERICA),
    "EWR": ("Nowy Jork Newark", "USA", NORTH_AMERICA),
    "SWF": ("Nowy Jork Stewart", "USA", NORTH_AMERICA),
    "BOS": ("Boston", "USA", NORTH_AMERICA),
    "ORD": ("Chicago", "USA", NORTH_AMERICA),
    "MIA": ("Miami", "USA", NORTH_AMERICA),
    "FLL": ("Fort Lauderdale", "USA", NORTH_AMERICA),
    "MCO": ("Orlando", "USA", NORTH_AMERICA),
    "IAD": ("Waszyngton", "USA", NORTH_AMERICA),
    "LAX": ("Los Angeles", "USA", NORTH_AMERICA),
    "SFO": ("San Francisco", "USA", NORTH_AMERICA),
    "LAS": ("Las Vegas", "USA", NORTH_AMERICA),
    "SEA": ("Seattle", "USA", NORTH_AMERICA),
    "HNL": ("Honolulu", "USA", NORTH_AMERICA),
    "YYZ": ("Toronto", "Kanada", NORTH_AMERICA),
    "YUL": ("Montreal", "Kanada", NORTH_AMERICA),
    "YVR": ("Vancouver", "Kanada", NORTH_AMERICA),
    "YYC": ("Calgary", "Kanada", NORTH_AMERICA),
    # --- Karaiby ---
    "PUJ": ("Punta Cana", "Dominikana", CARIBBEAN),
    "POP": ("Puerto Plata", "Dominikana", CARIBBEAN),
    "SDQ": ("Santo Domingo", "Dominikana", CARIBBEAN),
    "LRM": ("La Romana", "Dominikana", CARIBBEAN),
    "VRA": ("Varadero", "Kuba", CARIBBEAN),
    "HAV": ("Hawana", "Kuba", CARIBBEAN),
    "CCC": ("Cayo Coco", "Kuba", CARIBBEAN),
    "HOG": ("Holguin", "Kuba", CARIBBEAN),
    "SNU": ("Santa Clara", "Kuba", CARIBBEAN),
    "MBJ": ("Montego Bay", "Jamajka", CARIBBEAN),
    "CUR": ("Curaçao", "Curaçao", CARIBBEAN),
    "AUA": ("Aruba", "Aruba", CARIBBEAN),
    "BON": ("Bonaire", "Bonaire", CARIBBEAN),
    "SXM": ("Sint Maarten", "Sint Maarten", CARIBBEAN),
    "BGI": ("Barbados", "Barbados", CARIBBEAN),
    "PTP": ("Gwadelupa", "Gwadelupa", CARIBBEAN),
    "FDF": ("Martynika", "Martynika", CARIBBEAN),
    "NAS": ("Nassau", "Bahamy", CARIBBEAN),
    "SJU": ("San Juan", "Portoryko", CARIBBEAN),
    "POS": ("Port-of-Spain", "Trynidad i Tobago", CARIBBEAN),
    # --- Ameryka Łacińska ---
    "CUN": ("Cancún", "Meksyk", LATIN_AMERICA),
    "MEX": ("Meksyk", "Meksyk", LATIN_AMERICA),
    "TQO": ("Tulum", "Meksyk", LATIN_AMERICA),
    "SJO": ("San José", "Kostaryka", LATIN_AMERICA),
    "LIR": ("Liberia", "Kostaryka", LATIN_AMERICA),
    "PTY": ("Panama", "Panama", LATIN_AMERICA),
    "BOG": ("Bogota", "Kolumbia", LATIN_AMERICA),
    "CTG": ("Cartagena", "Kolumbia", LATIN_AMERICA),
    "MDE": ("Medellín", "Kolumbia", LATIN_AMERICA),
    "UIO": ("Quito", "Ekwador", LATIN_AMERICA),
    "LIM": ("Lima", "Peru", LATIN_AMERICA),
    "SCL": ("Santiago", "Chile", LATIN_AMERICA),
    "EZE": ("Buenos Aires", "Argentyna", LATIN_AMERICA),
    "GRU": ("São Paulo", "Brazylia", LATIN_AMERICA),
    "GIG": ("Rio de Janeiro", "Brazylia", LATIN_AMERICA),
    "FOR": ("Fortaleza", "Brazylia", LATIN_AMERICA),
    "REC": ("Recife", "Brazylia", LATIN_AMERICA),
    "SSA": ("Salvador", "Brazylia", LATIN_AMERICA),
    "NAT": ("Natal", "Brazylia", LATIN_AMERICA),
    "CCS": ("Caracas", "Wenezuela", LATIN_AMERICA),
    "PMV": ("Margarita", "Wenezuela", LATIN_AMERICA),
    # --- Oceania ---
    "SYD": ("Sydney", "Australia", OCEANIA),
    "MEL": ("Melbourne", "Australia", OCEANIA),
    "PER": ("Perth", "Australia", OCEANIA),
    "BNE": ("Brisbane", "Australia", OCEANIA),
    "AKL": ("Auckland", "Nowa Zelandia", OCEANIA),
    "NAN": ("Nadi", "Fidżi", OCEANIA),
    "PPT": ("Papeete", "Polinezja Francuska", OCEANIA),
}

# Kody miast / grup lotnisk -> lotniska (używane przy podawaniu kierunków)
CITY_CODES: Dict[str, List[str]] = {
    "TYO": ["NRT", "HND"],
    "OSA": ["KIX"],
    "NYC": ["JFK", "EWR"],
    "LON": ["LHR", "LGW", "STN", "LTN"],
    "PAR": ["CDG", "ORY"],
    "MIL": ["MXP", "BGY"],
    "ROM": ["FCO", "CIA"],
    "BJS": ["PEK", "PKX"],
    "SEL": ["ICN"],
    "JKT": ["CGK"],
    "RIO": ["GIG"],
    "SAO": ["GRU"],
    "BUE": ["EZE"],
    "DXB": ["DXB", "DWC"],
    "BKK": ["BKK", "DMK"],
    "WAW": ["WAW", "WMI"],
}

# Nazwy krajów/kierunków (PL i EN, bez ogonków, małe litery) -> region.
# Używane dla źródeł, które opisują kierunek tylko tekstem (czartery, blogi).
PLACE_REGIONS: Dict[str, str] = {}


def _register(region: str, names: Iterable[str]) -> None:
    for name in names:
        PLACE_REGIONS[normalize(name)] = region


def normalize(text: str) -> str:
    """Małe litery, bez polskich znaków i akcentów - do porównań tekstowych."""
    text = text.replace("ł", "l").replace("Ł", "L")
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


_register(ASIA, [
    "Tajlandia", "Thailand", "Wietnam", "Vietnam", "Kambodża", "Cambodia", "Laos",
    "Malezja", "Malaysia", "Singapur", "Singapore", "Indonezja", "Indonesia", "Bali",
    "Filipiny", "Philippines", "Japonia", "Japan", "Korea Południowa", "South Korea",
    "Chiny", "China", "Hongkong", "Hong Kong", "Tajwan", "Taiwan", "Indie", "India",
    "Goa", "Sri Lanka", "Malediwy", "Maldives", "Nepal", "Uzbekistan", "Kazachstan",
    "Kazakhstan", "Kirgistan", "Kyrgyzstan", "Mongolia", "Bangladesz", "Mjanma",
    "Phuket", "Krabi", "Bangkok", "Phu Quoc", "Azja", "Asia",
])
_register(MIDDLE_EAST, [
    "Zjednoczone Emiraty Arabskie", "Emiraty Arabskie", "Emiraty", "ZEA", "UAE",
    "United Arab Emirates", "Dubaj", "Dubai", "Abu Dhabi", "Abu Zabi", "Katar",
    "Qatar", "Oman", "Bahrajn", "Bahrain", "Kuwejt", "Kuwait", "Arabia Saudyjska",
    "Saudi Arabia",
])
_register(AFRICA, [
    "Tanzania", "Zanzibar", "Kenia", "Kenya", "Madagaskar", "Madagascar", "Mauritius",
    "Seszele", "Seychelles", "Wyspy Zielonego Przylądka", "Republika Zielonego Przylądka",
    "Cape Verde", "Cabo Verde", "RPA", "Republika Południowej Afryki", "South Africa",
    "Namibia", "Senegal", "Gambia", "Etiopia", "Ethiopia", "Uganda", "Rwanda", "Ghana",
    "Nigeria", "Zimbabwe", "Reunion", "Afryka", "Africa",
])
_register(NORTH_AMERICA, [
    "USA", "Stany Zjednoczone", "United States", "Kanada", "Canada", "Hawaje", "Hawaii",
])
_register(CARIBBEAN, [
    "Dominikana", "Dominican Republic", "Kuba", "Cuba", "Jamajka", "Jamaica",
    "Curacao", "Aruba", "Bonaire", "Barbados", "Bahamy", "Bahamas", "Gwadelupa",
    "Guadeloupe", "Martynika", "Martinique", "Sint Maarten", "Portoryko", "Puerto Rico",
    "Trynidad i Tobago", "Karaiby", "Caribbean",
])
_register(LATIN_AMERICA, [
    "Meksyk", "Mexico", "Kostaryka", "Costa Rica", "Panama", "Kolumbia", "Colombia",
    "Ekwador", "Ecuador", "Peru", "Chile", "Argentyna", "Argentina", "Brazylia",
    "Brazil", "Wenezuela", "Venezuela",
])
_register(OCEANIA, [
    "Australia", "Nowa Zelandia", "New Zealand", "Fidżi", "Fiji", "Polinezja Francuska",
])
_register(NEAR, [
    "Turcja", "Turkey", "Egipt", "Egypt", "Tunezja", "Tunisia", "Maroko", "Morocco",
    "Izrael", "Israel", "Jordania", "Jordan", "Gruzja", "Georgia", "Armenia",
    "Azerbejdżan", "Azerbaijan", "Wyspy Kanaryjskie", "Canary Islands", "Teneryfa",
    "Fuerteventura", "Lanzarote", "Gran Canaria", "Madera", "Madeira",
])
_register(EUROPE, [
    "Hiszpania", "Spain", "Portugalia", "Portugal", "Grecja", "Greece", "Cypr", "Cyprus",
    "Włochy", "Italy", "Albania", "Bułgaria", "Bulgaria", "Czarnogóra", "Montenegro",
    "Chorwacja", "Croatia", "Malta", "Francja", "France", "Niemcy", "Germany",
    "Wielka Brytania", "United Kingdom", "Islandia", "Iceland", "Polska", "Poland",
    "Majorka", "Kreta", "Rodos", "Zakynthos", "Korfu", "Kos", "Sycylia", "Sardynia",
])


# Obcojęzyczne nazwy kierunków - blogi z okazjami piszą po angielsku, niemiecku,
# czesku i słowacku. Klucz: polska nazwa z tabeli lotnisk (miasto lub kraj).
PLACE_ALIASES: Dict[str, List[str]] = {
    "Tajlandia": ["Thailand", "Thajsko", "Thajska"],
    "Bangkok": ["Bangkoku"],
    "Wietnam": ["Vietnam"],
    "Kambodża": ["Cambodia", "Kambodscha", "Kambodza"],
    "Malezja": ["Malaysia", "Malajsie"],
    "Singapur": ["Singapore", "Singapuru"],
    "Indonezja": ["Indonesia", "Indonesien", "Indonesie"],
    "Bali": ["Denpasar"],
    "Filipiny": ["Philippines", "Philippinen", "Filipiny"],
    "Japonia": ["Japan", "Japonsko", "Japonska"],
    "Tokio Narita": ["Tokio", "Tokyo"],
    "Tokio Haneda": ["Tokio", "Tokyo"],
    "Korea Południowa": ["South Korea", "Korea", "Sudkorea"],
    "Seul": ["Seoul"],
    "Chiny": ["China", "Cina"],
    "Pekin": ["Beijing", "Peking"],
    "Szanghaj": ["Shanghai"],
    "Hongkong": ["Hong Kong"],
    "Tajwan": ["Taiwan"],
    "Tajpej": ["Taipei"],
    "Indie": ["India", "Indien"],
    "Mumbaj": ["Mumbai", "Bombaj"],
    "Sri Lanka": ["Srilanka", "Sri Lance", "Cejlon"],
    "Kolombo": ["Colombo"],
    "Malediwy": ["Maldives", "Malediven", "Maledivy"],
    "ZEA": ["Emiraty", "Emirates", "UAE", "Emirate"],
    "Dubaj": ["Dubai", "Dubaje"],
    "Abu Zabi": ["Abu Dhabi", "Abu Dhabi"],
    "Katar": ["Qatar"],
    "Tanzania": ["Tansania", "Tanzanie"],
    "Zanzibar": ["Sansibar"],
    "Kenia": ["Kenya", "Kena", "Keni"],
    "Seszele": ["Seychelles", "Seychellen", "Seychely"],
    "Mauritius": ["Mauricius"],
    "Madagaskar": ["Madagascar"],
    "RPA": ["South Africa", "Sudafrika", "Republika Południowej Afryki", "Jihoafricka"],
    "Kapsztad": ["Cape Town", "Kapstadt"],
    "Wyspy Zielonego Przylądka": ["Cape Verde", "Cabo Verde", "Kapverden", "Kapverdy"],
    "USA": ["Stany Zjednoczone", "United States", "Stanow Zjednoczonych"],
    "Nowy Jork JFK": ["Nowy Jork", "New York", "Nowego Jorku"],
    "Nowy Jork Newark": ["Nowy Jork", "New York", "Nowego Jorku"],
    "Kanada": ["Canada"],
    "Dominikana": ["Dominican Republic", "Dominikanische Republik", "Dominikanska"],
    "Kuba": ["Cuba"],
    "Hawana": ["Havana", "Havanna"],
    "Jamajka": ["Jamaica", "Jamaika"],
    "Meksyk": ["Mexico", "Mexiko"],
    "Cancún": ["Cancun"],
    "Kostaryka": ["Costa Rica", "Kostarika"],
    "Kolumbia": ["Colombia", "Kolumbien", "Kolumbie"],
    "Brazylia": ["Brazil", "Brasilien", "Brazilie"],
    "Argentyna": ["Argentina", "Argentinien"],
    "Australia": ["Australien", "Australie"],
    "Nowa Zelandia": ["New Zealand", "Neuseeland"],
}

# Nazwy miast, które po zdjęciu ogonków są zwykłymi słowami ("Male" = "małe").
AMBIGUOUS_NAMES = {"male", "sal", "liberia", "natal", "panama", "salvador", "santiago"}


def keywords_for(codes: Iterable[str], name: str = "") -> List[str]:
    """Słowa kluczowe opisujące kierunek: nazwa, miasta, kraje i ich aliasy."""
    base: List[str] = [name] if name else []
    for code in codes:
        info = AIRPORTS.get(code.upper())
        if info:
            base.extend([info[0], info[1]])
    out: List[str] = []
    for word in base:
        for candidate in [word] + PLACE_ALIASES.get(word, []):
            if candidate and normalize(candidate) not in AMBIGUOUS_NAMES and candidate not in out:
                out.append(candidate)
    return out


def _stem_pattern(keyword: str) -> str:
    """Wzorzec łapiący odmianę: 'Tajlandia' -> tajlandii, 'Bangkok' -> Bangkoku."""
    norm = normalize(keyword)
    if len(norm) <= 4:
        return rf"(?<!\w){re.escape(norm)}(?!\w)"
    words = norm.split(" ")
    last = words[-1]
    if len(last) >= 5 and last[-1] in "aeiouy":
        last = last[:-1]
    head = " ".join(words[:-1] + [last])
    return rf"(?<!\w){re.escape(head)}\w{{0,3}}(?!\w)"


#: słowa, które wyglądają jak odmiana nazwy kierunku, a znaczą coś innego
#: (Colombo na Sri Lance kontra Kolumbia)
FALSE_FRIENDS = {
    "colombia", "colombian", "colombie", "colombien", "colombiana", "kolombia",
    "kraby", "krabow",
}


def text_mentions_inflected(haystack: str, needles: Iterable[str]) -> bool:
    """Jak ``text_mentions``, ale toleruje końcówki fleksyjne (PL/EN/DE/CZ)."""
    norm = normalize(haystack)
    for needle in needles:
        if not str(needle).strip():
            continue
        for match in re.finditer(_stem_pattern(str(needle)), norm):
            if match.group(0) not in FALSE_FRIENDS:
                return True
    return False


def expand_codes(codes: Iterable[str]) -> List[str]:
    """Rozwija kody miast (TYO, NYC...) na konkretne lotniska, bez duplikatów."""
    out: List[str] = []
    for raw in codes:
        code = str(raw).strip().upper()
        if not code:
            continue
        for item in CITY_CODES.get(code, [code]):
            if item not in out:
                out.append(item)
    return out


def airport_city(code: str) -> str:
    info = AIRPORTS.get((code or "").upper())
    return info[0] if info else ""


def airport_country(code: str) -> str:
    info = AIRPORTS.get((code or "").upper())
    return info[1] if info else ""


def airport_label(code: str, fallback_name: str = "") -> str:
    """'Bangkok (BKK)' albo sam kod / nazwa awaryjna, gdy lotniska nie ma w tabeli."""
    code = (code or "").upper()
    city = airport_city(code) or fallback_name
    if city and code:
        return f"{city} ({code})"
    return city or code or "?"


def region_of(code: str = "", *texts: str) -> str:
    """Region kierunku: najpierw po kodzie IATA, potem po nazwach w tekście."""
    info = AIRPORTS.get((code or "").upper())
    if info:
        return info[2]
    return region_from_text(*texts)


def region_from_text(*texts: str) -> str:
    haystack = normalize(" ".join(t for t in texts if t))
    if not haystack:
        return ""
    best: Optional[Tuple[int, str]] = None
    for name, region in PLACE_REGIONS.items():
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", haystack):
            # dłuższa nazwa wygrywa ("republika poludniowej afryki" > "afryka")
            if best is None or len(name) > best[0]:
                best = (len(name), region)
    return best[1] if best else ""


def text_mentions(haystack: str, needles: Iterable[str]) -> bool:
    """Czy tekst zawiera którekolwiek ze słów/fraz (całe słowa, bez ogonków)."""
    norm = normalize(haystack)
    for needle in needles:
        n = normalize(str(needle))
        if n and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", norm):
            return True
    return False
