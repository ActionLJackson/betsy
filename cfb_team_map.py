#!/usr/bin/env python3
"""
Comprehensive College Football (CFB / NCAAF) Team Translations & Dynamic Alias Generator
========================================================================================
Maps SBD 3/4-letter abbreviations, full market names, mascots, and sports betting conventions
(e.g., DraftKings, Circa, Pikkit, VSiN) into a unified set of matchable aliases.
"""

import re

# Comprehensive custom dictionary for FBS, FCS, and common Betting Naming Conventions
CFB_CUSTOM_MAP = {
    # SEC
    "ALA": ["ALABAMA", "CRIMSON TIDE", "BAMA", "ALA", "UA"],
    "UGA": ["GEORGIA", "BULLDOGS", "DAWGS", "UGA"],
    "TEX": ["TEXAS", "LONGHORNS", "HORNS", "TEX", "UT"],
    "OU": ["OKLAHOMA", "SOONERS", "OKLA", "OU"],
    "LSU": ["LSU", "LOUISIANA STATE", "TIGERS", "BAYOU BENGALS"],
    "TENN": ["TENNESSEE", "VOLUNTEERS", "VOLS", "TENN", "UT"],
    "AUB": ["AUBURN", "TIGERS", "WAR EAGLE", "AUB"],
    "FLA": ["FLORIDA", "GATORS", "FLA", "UF"],
    "TAMU": ["TEXAS A&M", "TEXAS A&M AGGIES", "AGGIES", "TAMU", "TX A&M", "TEXAS A & M"],
    "MSU": ["MISSISSIPPI STATE", "MISSISSIPPI ST", "MISS ST", "BULLDOGS", "MSU"],
    "MISS": ["MISSISSIPPI", "OLE MISS", "REBELS", "MISS"],
    "MIZ": ["MISSOURI", "TIGERS", "MIZZOU", "MIZ"],
    "UK": ["KENTUCKY", "WILDCATS", "UK"],
    "SCAR": ["SOUTH CAROLINA", "S CAROLINA", "GAMECOCKS", "SCAR", "USC"],
    "ARK": ["ARKANSAS", "RAZORBACKS", "HOGS", "ARK"],
    "VAND": ["VANDERBILT", "COMMODORES", "VANDY", "VAN", "VAND"],

    # Big Ten
    "OSU": ["OHIO STATE", "OHIO ST", "BUCKEYES", "OSU"],
    "MICH": ["MICHIGAN", "WOLVERINES", "MICH", "U-M"],
    "PSU": ["PENN STATE", "PENN ST", "NITTANY LIONS", "PSU"],
    "ORE": ["OREGON", "DUCKS", "ORE", "UO"],
    "USC": ["USC", "SOUTHERN CALIFORNIA", "TROJANS"],
    "WASH": ["WASHINGTON", "WASHINGTON U", "HUSKIES", "UW", "WASH"],
    "WIS": ["WISCONSIN", "BADGERS", "WISC", "WIS", "UW"],
    "IOWA": ["IOWA", "HAWKEYES", "IOWA HAWKEYES", "IOWA HAWKIES", "HAWKIES", "UI"],
    "NEB": ["NEBRASKA", "CORNHUSKERS", "HUSKERS", "NEB"],
    "MINN": ["MINNESOTA", "GOLDEN GOPHERS", "MINN"],
    "ILL": ["ILLINOIS", "FIGHTING ILLINI", "ILL", "UIUC"],
    "PUR": ["PURDUE", "BOILERMAKERS", "PUR"],
    "IND": ["INDIANA", "INDIANA U", "HOOSIERS", "IND", "IU"],
    "NW": ["NORTHWESTERN", "WILDCATS", "NW", "NU"],
    "MICHST": ["MICHIGAN STATE", "MICHIGAN ST", "SPARTANS", "MSU"],
    "MARY": ["MARYLAND", "TERRAPINS", "TERPS", "MD", "MARY", "UMD"],
    "RUTG": ["RUTGERS", "SCARLET KNIGHTS", "RUTG", "RU"],
    "UCLA": ["UCLA", "BRUINS", "UCLA"],

    # ACC & Notre Dame
    "ND": ["NOTRE DAME", "FIGHTING IRISH", "ND"],
    "FSU": ["FLORIDA STATE", "FLORIDA ST", "SEMINOLES", "NOLES", "FSU"],
    "CLEM": ["CLEMSON", "TIGERS", "CLEM"],
    "MIA": ["MIAMI", "MIAMI (FL)", "MIAMI FL", "MIAMI FLORIDA", "HURRICANES", "CANES", "MIA", "UM"],
    "UNC": ["NORTH CAROLINA", "N CAROLINA", "TAR HEELS", "UNC"],
    "NCST": ["NORTH CAROLINA STATE", "NORTH CAROLINA ST", "NC STATE", "NC ST", "WOLFPACK", "NCST"],
    "DUKE": ["DUKE", "BLUE DEVILS", "DUKE"],
    "WAKE": ["WAKE FOREST", "DEMON DEACONS", "WAKE", "WF"],
    "VA": ["VIRGINIA", "CAVALIERS", "HOOS", "VA", "UVA"],
    "VT": ["VIRGINIA TECH", "HOKIES", "VT"],
    "PITT": ["PITTSBURGH", "PITTSBURGH U", "PANTHERS", "PITT"],
    "GT": ["GEORGIA TECH", "YELLOW JACKETS", "GT"],
    "LOU": ["LOUISVILLE", "CARDINALS", "CARDS", "LOU"],
    "BC": ["BOSTON COLLEGE", "EAGLES", "BC"],
    "SYR": ["SYRACUSE", "ORANGE", "SYR"],
    "SMU": ["SMU", "SOUTHERN METHODIST", "MUSTANGS"],
    "STAN": ["STANFORD", "STANFORD CARDINAL", "CARDINAL", "STAN"],
    "CAL": ["CALIFORNIA", "GOLDEN BEARS", "CAL"],

    # Big 12
    "UTAH": ["UTAH", "UTES", "UTAH"],
    "COLO": ["COLORADO", "BUFFALOES", "BUFFS", "COLO", "CU"],
    "ARIZ": ["ARIZONA", "WILDCATS", "ARIZ", "UA"],
    "ASU": ["ARIZONA STATE", "ARIZONA ST", "SUN DEVILS", "ASU"],
    "KSU": ["KANSAS STATE", "KANSAS ST", "WILDCATS", "KSU"],
    "KU": ["KANSAS", "JAYHAWKS", "KU"],
    "ISU": ["IOWA STATE", "IOWA ST", "CYCLONES", "ISU"],
    "OKST": ["OKLAHOMA STATE", "OKLAHOMA ST", "COWBOYS", "OKST", "OSU"],
    "TCU": ["TCU", "TEXAS CHRISTIAN", "HORNED FROGS"],
    "BAY": ["BAYLOR", "BEARS", "BAY"],
    "TTU": ["TEXAS TECH", "RED RAIDERS", "TTU"],
    "WVU": ["WEST VIRGINIA", "W VIRGINIA", "MOUNTAINEERS", "WVU"],
    "CIN": ["CINCINNATI", "CINCINNATI U", "BEARCATS", "CIN", "UC"],
    "HOU": ["HOUSTON", "HOUSTON U", "COUGARS", "HOU", "UH"],
    "UCF": ["UCF", "CENTRAL FLORIDA", "C FLORIDA", "KNIGHTS"],
    "BYU": ["BYU", "BRIGHAM YOUNG", "COUGARS"],

    # Group of 5 & Pac-12
    "ORST": ["OREGON STATE", "OREGON ST", "BEAVERS", "ORST", "OSU"],
    "WSU": ["WASHINGTON STATE", "WASHINGTON ST", "COUGARS", "WSU", "WAZZU"],
    "BSU": ["BOISE STATE", "BOISE ST", "BRONCOS", "BSU"],
    "FRES": ["FRESNO STATE", "FRESNO ST", "BULLDOGS", "FRES", "FS"],
    "SDSU": ["SAN DIEGO STATE", "SAN DIEGO ST", "AZTECS", "SDSU"],
    "SJSU": ["SAN JOSE STATE", "SAN JOSE ST", "SPARTANS", "SJSU"],
    "UNLV": ["UNLV", "NEVADA LAS VEGAS", "REBELS"],
    "NEV": ["NEVADA", "WOLF PACK", "NEV"],
    "USU": ["UTAH STATE", "UTAH ST", "AGGIES", "USU"],
    "WYO": ["WYOMING", "COWBOYS", "WYO"],
    "HAW": ["HAWAII", "HAWAII RAINBOW WARRIORS", "RAINBOW WARRIORS", "HAW", "UH"],
    "EMU": ["EASTERN MICHIGAN", "E MICHIGAN", "EASTERN MICHIGAN EAGLES", "E MICHIGAN EAGLES", "EAGLES", "EMU"],
    "SAC": ["SACRAMENTO STATE", "SACRAMENTO ST", "SAC STATE", "CS SACRAMENTO", "CAL STATE SACRAMENTO", "HORNETS", "SAC"],
    "UCD": ["UC DAVIS", "UC-DAVIS", "UC - DAVIS", "AGGIES", "UCD", "DAVIS"],
    "ALST": ["ALABAMA STATE", "ALABAMA ST", "ALABAMA ST.", "HORNETS", "ALST"],
    "SOU": ["SOUTHERN", "SOUTHERN U", "SOUTHERN UNIVERSITY", "SOUTHERN U.", "JAGUARS", "SOU"],
    "STNH": ["STONEHILL", "STONEHILL COLLEGE", "SKYHAWKS", "STNH"],
    "BRY": ["BRYANT", "BRYANT BULLDOGS", "BULLDOGS", "BRY"],
    "TXSO": ["TEXAS SOUTHERN", "TIGERS", "TXSO", "TX SOUTHERN", "TEXAS SOUTHERN TIGERS"],
    "NCCU": ["NC CENTRAL", "N CAROLINA CENTRAL", "NORTH CAROLINA CENTRAL", "EAGLES", "NCCU", "NC CENTRAL EAGLES"],
    "CSU": ["COLORADO STATE", "COLORADO ST", "RAMS", "CSU"],
    "UNM": ["NEW MEXICO", "LOBOS", "UNM"],
    "AFA": ["AIR FORCE", "FALCONS", "AFA"],
    "MEM": ["MEMPHIS", "TIGERS", "MEM"],
    "TULN": ["TULANE", "GREEN WAVE", "TULN", "TU"],
    "UTSA": ["UTSA", "UT SAN ANTONIO", "TEXAS-SAN ANTONIO", "TEXAS SAN ANTONIO", "TX SAN ANTONIO", "ROADRUNNERS"],
    "USF": ["USF", "SOUTH FLORIDA", "S FLORIDA", "BULLS"],
    "FAU": ["FAU", "FLORIDA ATLANTIC", "FL ATLANTIC", "OWLS"],
    "ECU": ["EAST CAROLINA", "E CAROLINA", "PIRATES", "ECU"],
    "TEM": ["TEMPLE", "OWLS", "TEM"],
    "TUL": ["TULSA", "GOLDEN HURRICANE", "GOLDEN HURRICANES", "TUL"],
    "UAB": ["UAB", "ALABAMA-BIRMINGHAM", "ALABAMA BIRMINGHAM", "BLAZERS"],
    "UNT": ["NORTH TEXAS", "N TEXAS", "MEAN GREEN", "UNT"],
    "RICE": ["RICE", "OWLS", "RICE"],
    "CLT": ["CHARLOTTE", "49ERS", "CLT"],
    "APP": ["APP STATE", "APPALACHIAN STATE", "APPALACHIAN ST", "APP ST", "MOUNTAINEERS", "APP"],
    "CCU": ["COASTAL CAROLINA", "COASTAL CAR", "CHANTICLEERS", "CCU"],
    "JMU": ["JAMES MADISON", "DUKES", "JMU"],
    "MRSH": ["MARSHALL", "THUNDERING HERD", "MRSH", "MU"],
    "GASO": ["GEORGIA SOUTHERN", "GA SOUTHERN", "EAGLES", "GASO"],
    "GAST": ["GEORGIA STATE", "GEORGIA ST", "GA STATE", "PANTHERS", "GAST"],
    "ODU": ["OLD DOMINION", "MONARCHS", "ODU"],
    "TROY": ["TROY", "TROJANS", "TROY"],
    "USA": ["SOUTH ALABAMA", "S ALABAMA", "JAGUARS", "USA"],
    "ULL": ["LOUISIANA", "LOUISIANA-LAFAYETTE", "UL LAFAYETTE", "LA LAFAYETTE", "RAGIN CAJUNS", "RAGIN' CAJUNS", "LOUISIANA RAGIN CAJUNS", "LOUISIANA RAGIN' CAJUNS", "ULL", "LA"],
    "ULM": ["LOUISIANA-MONROE", "UL MONROE", "LA MONROE", "WARHAWKS", "ULM"],
    "TXST": ["TEXAS STATE", "TEXAS ST", "BOBCATS", "TXST"],
    "ARST": ["ARKANSAS STATE", "ARKANSAS ST", "RED WOLVES", "ARST", "ASU"],
    "SO-MS": ["SOUTHERN MISS", "SOUTHERN MISSISSIPPI", "S MISSISSIPPI", "S MISS", "GOLDEN EAGLES", "USM", "SO-MS"],
    "LIB": ["LIBERTY", "FLAMES", "LIB", "LIBERTY FLAMES"],
    "WKU": ["WESTERN KENTUCKY", "WESTERN KY", "W KENTUCKY", "HILLTOPPERS", "WKU"],
    "MTSU": ["MIDDLE TENNESSEE", "MIDDLE TENN ST", "MIDDLE TENNESSEE ST", "BLUE RAIDERS", "MTSU", "MT"],
    "LT": ["LOUISIANA TECH", "LA TECH", "BULLDOGS", "LT", "LATECH"],
    "UTEP": ["UTEP", "UT EL PASO", "TEXAS-EL PASO", "TEXAS EL PASO", "TX EL PASO", "MINERS"],
    "NMSU": ["NEW MEXICO STATE", "NEW MEXICO ST", "AGGIES", "NMSU"],
    "SHSU": ["SAM HOUSTON", "SAM HOUSTON STATE", "SAM HOUSTON ST", "BEARKATS", "SHSU"],
    "JSU": ["JACKSONVILLE STATE", "JACKSONVILLE ST", "GAMECOCKS", "JSU"],
    "KENN": ["KENNESAW STATE", "KENNESAW ST", "KENNESAW ST.", "OWLS", "KENN", "KSU", "KENNESAW STATE OWLS", "KENNESAW ST OWLS"],
    "KSU_GA": ["KENNESAW STATE", "KENNESAW ST", "KENNESAW ST.", "OWLS", "KSU", "KENN", "KENNESAW STATE OWLS", "KENNESAW ST OWLS"],
    "FIU": ["FIU", "FLORIDA INTERNATIONAL", "FL INTERNATIONAL", "FLORIDA INTL", "FL INTL", "PANTHERS", "GOLDEN PANTHERS", "FLORIDA INTL GOLDEN PANTHERS", "FLORIDA INTERNATIONAL GOLDEN PANTHERS", "FIU GOLDEN PANTHERS", "FIU PANTHERS"],
    "TOL": ["TOLEDO", "ROCKETS", "TOL"],
    "M-OH": ["MIAMI (OH)", "MIAMI OH", "MIAMI (OHIO)", "MIAMI OHIO", "REDHAWKS", "M-OH"],
    "OHIO": ["OHIO", "OHIO U", "BOBCATS", "OHIO"],
    "BGSU": ["BOWLING GREEN", "FALCONS", "BGSU", "BG"],
    "AKR": ["AKR", "AKRON", "ZIPS"],
    "BUFF": ["BUFFALO", "BULLS", "BUFF", "UB"],
    "NIU": ["NORTHERN ILLINOIS", "NORTHERN IL", "NO ILLINOIS", "N ILLINOIS", "HUSKIES", "NIU"],
    "WMU": ["WESTERN MICHIGAN", "W MICHIGAN", "BRONCOS", "WMU"],
    "CMU": ["CENTRAL MICHIGAN", "C MICHIGAN", "CHIPPEWAS", "CMU"],
    "BALL": ["BALL STATE", "BALL ST", "CARDINALS", "BALL", "BSU"],
    "KENT": ["KENT STATE", "KENT ST", "GOLDEN FLASHES", "KENT", "KSU"],
    "CONN": ["UCONN", "CONNECTICUT", "HUSKIES", "CONN"],
    "MASS": ["UMASS", "MASSACHUSETTS", "MINUTEMEN", "MASS"],
    "ARMY": ["ARMY", "BLACK KNIGHTS", "BLACK NIGHTS", "ARMY BLACK KNIGHTS", "ARMY BLACK NIGHTS", "ARMY WEST POINT"],
    "NAVY": ["NAVY", "MIDSHIPMEN", "NAVY"],

    # FCS & CBB Schools
    "NDSU": ["NORTH DAKOTA STATE", "NORTH DAKOTA ST", "N DAKOTA ST", "N DAKOTA STATE", "BISON", "NDSU"],
    "SDSU_FCS": ["SOUTH DAKOTA STATE", "SOUTH DAKOTA ST", "S DAKOTA ST", "S DAKOTA STATE", "JACKRABBITS", "SDSU", "SDST"],
    "SDST": ["SOUTH DAKOTA STATE", "SOUTH DAKOTA ST", "S DAKOTA ST", "S DAKOTA STATE", "JACKRABBITS", "SDSU", "SDST"],
    "UND": ["NORTH DAKOTA", "N DAKOTA", "FIGHTING HAWKS", "UND"],
    "USD": ["SOUTH DAKOTA", "S DAKOTA", "COYOTES", "USD", "SDAK", "SAN DIEGO", "TOREROS"],
    "SDAK": ["SOUTH DAKOTA", "S DAKOTA", "COYOTES", "USD", "SDAK"],
    "NKU": ["NORTHERN KENTUCKY", "N KENTUCKY", "NORSE", "NKU"],
    "UNF": ["NORTH FLORIDA", "N FLORIDA", "OSPREYS", "UNF"],
    "CBU": ["CALIFORNIA BAPTIST", "CAL BAPTIST", "LANCERS", "CBU"],
    "QUC": ["QUEENS UNIVERSITY", "QUEENS NC", "QUEENS (NC)", "QUEENS CHARLOTTE", "ROYALS", "QUC"],
    "LMU": ["LOYOLA MARYMOUNT", "LOYOLA-MARYMOUNT", "LIONS", "LMU"],
    "L-IL": ["LOYOLA CHICAGO", "LOYOLA-CHICAGO", "LOYOLA (IL)", "RAMBLERS", "L-IL", "LUC"],
    "MILW": ["MILWAUKEE", "UW-MILWAUKEE", "UW MILWAUKEE", "WISC MILWAUKEE", "WISC-MILWAUKEE", "WISCONSIN-MILWAUKEE", "PANTHERS", "MILW", "UWM"],
    "GB": ["GREEN BAY", "UW-GREEN BAY", "UW GREEN BAY", "WISC GREEN BAY", "WISC-GREEN BAY", "WISCONSIN-GREEN BAY", "PHOENIX", "GB", "UWGB"],
    "SMC": ["SAINT MARY'S", "SAINT MARYS", "SAINT MARY'S CA", "SAINT MARY'S (CA)", "ST. MARY'S", "ST. MARY'S (CA)", "ST. MARY'S CA", "ST MARY'S", "ST MARY'S (CA)", "ST MARY'S CA", "ST MARYS", "ST MARYS CA", "ST. MARYS", "GAELS", "SMC"],
    "JOES": ["SAINT JOSEPH'S", "SAINT JOSEPHS", "ST. JOSEPH'S", "ST JOSEPH'S", "ST JOSEPHS", "ST. JOSEPHS", "HAWKS", "JOES", "SJU"],
    "SPC": ["SAINT PETER'S", "SAINT PETERS", "ST. PETER'S", "ST PETER'S", "ST PETERS", "ST. PETERS", "PEACOCKS", "SPC"],
    "SJU": ["ST. JOHN'S", "ST JOHNS", "ST. JOHNS", "SAINT JOHN'S", "SAINT JOHNS", "RED STORM", "SJU"],
    "CSUN": ["CAL STATE NORTHRIDGE", "CSU NORTHRIDGE", "CSU-NORTHRIDGE", "CS NORTHRIDGE", "CS-NORTHRIDGE", "MATADORS", "CSUN", "CSN"],
    "CSN": ["CAL STATE NORTHRIDGE", "CSU NORTHRIDGE", "CSU-NORTHRIDGE", "CS NORTHRIDGE", "CS-NORTHRIDGE", "MATADORS", "CSUN", "CSN"],
    "CSUF": ["CAL STATE FULLERTON", "CSU FULLERTON", "CSU-FULLERTON", "CS FULLERTON", "CS-FULLERTON", "TITANS", "CSUF", "CSF"],
    "CSF": ["CAL STATE FULLERTON", "CSU FULLERTON", "CSU-FULLERTON", "CS FULLERTON", "CS-FULLERTON", "TITANS", "CSUF", "CSF"],
    "CSUB": ["CAL STATE BAKERSFIELD", "CSU BAKERSFIELD", "CSU-BAKERSFIELD", "CS BAKERSFIELD", "CS-BAKERSFIELD", "ROADRUNNERS", "CSUB", "CSB"],
    "CSB": ["CAL STATE BAKERSFIELD", "CSU BAKERSFIELD", "CSU-BAKERSFIELD", "CS BAKERSFIELD", "CS-BAKERSFIELD", "ROADRUNNERS", "CSUB", "CSB"],
    "LBS": ["LONG BEACH STATE", "LONG BEACH ST", "CAL STATE LONG BEACH", "CSU LONG BEACH", "CSU-LONG BEACH", "CS LONG BEACH", "BEACH", "49ERS", "LBS", "LBSU"],
    "UCSD": ["UC SAN DIEGO", "UC-SAN DIEGO", "UC - SAN DIEGO", "CALIFORNIA SAN DIEGO", "TRITONS", "UCSD"],
    "UCSB": ["UC SANTA BARBARA", "UC-SANTA BARBARA", "UC - SANTA BARBARA", "CALIFORNIA SANTA BARBARA", "GAUCHOS", "UCSB"],
    "UCI": ["UC IRVINE", "UC-IRVINE", "UC - IRVINE", "CALIFORNIA IRVINE", "ANTEATERS", "UCI"],
    "UCRV": ["UC RIVERSIDE", "UC-RIVERSIDE", "UC - RIVERSIDE", "CALIFORNIA RIVERSIDE", "HIGHLANDERS", "UCRV", "UCR"],
    "UMES": ["MARYLAND-EASTERN SHORE", "MARYLAND EASTERN SHORE", "MD-E SHORE", "MD EASTERN SHORE", "HAWKS", "UMES"],
    "ARPB": ["ARKANSAS-PINE BLUFF", "ARKANSAS PINE BLUFF", "ARK-PINE BLUFF", "ARK PINE BLUFF", "GOLDEN LIONS", "ARPB", "UAPB"],
    "PFW": ["PURDUE FORT WAYNE", "IPFW", "FORT WAYNE", "MASTODONS", "PFW"],
    "MASSL": ["UMASS LOWELL", "UMASS-LOWELL", "U MASS LOWELL", "U MASS-LOWELL", "MASS-LOWELL", "MASS LOWELL", "RIVER HAWKS", "MASSL", "UML"],
    "MRMK": ["MERRIMACK", "WARRIORS", "MRMK", "MEW"],
    "MEW": ["MERRIMACK", "WARRIORS", "MRMK", "MEW"],
    "ETAM": ["EAST TEXAS A&M", "TEXAS A&M-COMMERCE", "TEXAS A&M COMMERCE", "TX A&M-COMMERCE", "LIONS", "ETAM", "TAMUC"],
    "COOK": ["BETHUNE-COOKMAN", "BETHUNE COOKMAN", "WILDCATS", "COOK", "BCU"],
    "MONT": ["MONTANA", "GRIZZLIES", "GRIZ", "MONT"],
    "MTST": ["MONTANA STATE", "MONTANA ST", "BOBCATS", "MTST"],
    "IDHO": ["IDAHO", "VANDALS", "IDHO", "UI"],
    "IDST": ["IDAHO STATE", "IDAHO ST", "BENGALS", "IDST", "ISU"],
    "WEB": ["WEBER STATE", "WEBER ST", "WILDCATS", "WEB", "WSU"],
    "EWU": ["EASTERN WASHINGTON", "E WASHINGTON", "EAGLES", "EWU"],
    "NAU": ["NORTHERN ARIZONA", "N ARIZONA", "LUMBERJACKS", "NAU"],
    "UNCO": ["NORTHERN COLORADO", "N COLORADO", "BEARS", "UNCO", "UNC"],
    "PRST": ["PORTLAND STATE", "PORTLAND ST", "VIKINGS", "PRST", "PSU"],
    "CP": ["CAL POLY", "CAL POLY SLO", "CAL POLY-SLO", "MUSTANGS", "CP"],
    "SUU": ["SOUTHERN UTAH", "S UTAH", "THUNDERBIRDS", "SUU"],
    "UTU": ["UTAH TECH", "TRAILBLAZERS", "UTU"],
    "UVU": ["UTAH VALLEY", "UTAH VALLEY STATE", "UTAH VALLEY ST", "WOLVERINES", "UVU"],
    "TAR": ["TARLETON STATE", "TARLETON ST", "TARLETON", "TEXANS", "TAR"],
    "ACU": ["ABILENE CHRISTIAN", "ABILENE CHR", "WILDCATS", "ACU", "AC"],
    "AC": ["ABILENE CHRISTIAN", "ABILENE CHR", "WILDCATS", "ACU", "AC"],
    "SFA": ["STEPHEN F. AUSTIN", "STEPHEN F AUSTIN", "LUMBERJACKS", "SFA"],
    "CARK": ["CENTRAL ARKANSAS", "C ARKANSAS", "BEARS", "CARK", "UCA"],
    "EKU": ["EASTERN KENTUCKY", "E KENTUCKY", "COLONELS", "EKU"],
    "APSU": ["AUSTIN PEAY", "GOVERNORS", "APSU", "PEAY"],
    "UNA": ["NORTH ALABAMA", "N ALABAMA", "LIONS", "UNA"],
    "UTM": ["TENNESSEE-MARTIN", "TENNESSEE MARTIN", "UT MARTIN", "UT-MARTIN", "SKYHAWKS", "UTM"],
    "SEMO": ["SOUTHEAST MISSOURI", "SOUTHEAST MISSOURI STATE", "SOUTHEAST MISSOURI ST", "SE MISSOURI", "SE MISSOURI ST", "SE MISSOURI STATE", "SEMO", "REDHAWKS"],
    "EIU": ["EASTERN ILLINOIS", "E ILLINOIS", "PANTHERS", "EIU"],
    "SIU": ["SOUTHERN ILLINOIS", "S ILLINOIS", "SO ILLINOIS", "SALUKIS", "SIU"],
    "ILST": ["ILLINOIS STATE", "ILLINOIS ST", "REDBIRDS", "ILST", "ISU"],
    "INST": ["INDIANA STATE", "INDIANA ST", "SYCAMORES", "INST", "ISU"],
    "MOST": ["MISSOURI STATE", "MISSOURI ST", "MISSOURI ST.", "BEARS", "MOST", "MOSU", "MSU"],
    "MURR": ["MURRAY STATE", "MURRAY ST", "RACERS", "MURR"],
    "YSU": ["YOUNGSTOWN STATE", "YOUNGSTOWN ST", "PENGUINS", "YSU"],
    "UNI": ["NORTHERN IOWA", "N IOWA", "PANTHERS", "UNI"],
    "WIU": ["WESTERN ILLINOIS", "W ILLINOIS", "LEATHERNECKS", "WIU"],
    "CHAT": ["CHATTANOOGA", "TENN CHATTANOOGA", "TENN CHATANOOGA", "UT CHATTANOOGA", "TENNESSEE-CHATTANOOGA", "TENNESSEE CHATTANOOGA", "MOCS", "CHAT", "UTC"],
    "ETSU": ["ETSU", "EAST TENNESSEE STATE", "E TENNESSEE ST", "BUCCANEERS"],
    "FUR": ["FURMAN", "PALADINS", "FUR"],
    "MER": ["MERCER", "BEARS", "MER"],
    "SAM": ["SAMFORD", "BULLDOGS", "SAM"],
    "CIT": ["THE CITADEL", "CITADEL", "BULLDOGS", "CIT"],
    "WOF": ["WOFFORD", "TERRIERS", "WOF"],
    "WCU": ["WESTERN CAROLINA", "W CAROLINA", "CATAMOUNTS", "WCU"],
    "VMI": ["VMI", "VIRGINIA MILITARY", "VIRGINIA MILITARY INSTITUTE", "KEYDETS"],
    "VILL": ["VILLANOVA", "WILDCATS", "VILL"],
    "ALBY": ["ALBANY", "ALBANY NY", "ALBANY (NY)", "UNIVERSITY AT ALBANY", "GREAT DANES", "ALBY"],
    "UNH": ["NEW HAMPSHIRE", "WILDCATS", "UNH"],
    "URI": ["RHODE ISLAND", "RAMS", "URI"],
    "ME": ["MAINE", "BLACK BEARS", "ME"],
    "TOWS": ["TOWSON", "TIGERS", "TOWS"],
    "STON": ["STONY BROOK", "SEAWOLVES", "STON"],
    "MONM": ["MONMOUTH", "HAWKS", "MONM"],
    "ELON": ["ELON", "PHOENIX", "ELON"],
    "WM": ["WILLIAM & MARY", "WILLIAM AND MARY", "TRIBE", "WM", "W&M"],
    "RICH": ["RICHMOND", "SPIDERS", "RICH", "UR"],
    "DEL": ["DELAWARE", "FIGHTING BLUE HENS", "DEL", "UD"],
    "HAMP": ["HAMPTON", "PIRATES", "HAMP"],
    "NCAT": ["NORTH CAROLINA A&T", "N CAROLINA A&T", "N. CAROLINA A&T", "NORTH CAROLINA A&T STATE", "NORTH CAROLINA A&T ST", "NC A&T", "AGGIES", "NCAT"],
    "UNCA": ["UNC ASHEVILLE", "UNC-ASHEVILLE", "NC ASHEVILLE", "NORTH CAROLINA ASHEVILLE", "N CAROLINA ASHEVILLE", "BULLDOGS", "UNCA"],
    "UNCG": ["UNC GREENSBORO", "UNC-GREENSBORO", "NC GREENSBORO", "NORTH CAROLINA GREENSBORO", "N CAROLINA GREENSBORO", "SPARTANS", "UNCG"],
    "UNCW": ["UNC WILMINGTON", "UNC-WILMINGTON", "NC WILMINGTON", "NORTH CAROLINA WILMINGTON", "N CAROLINA WILMINGTON", "SEAHAWKS", "UNCW"],
    "CAMP": ["CAMPBELL", "FIGHTING CAMELS", "CAMP"],
    "LAF": ["LAFAYETTE", "LEOPARDS", "LAF"],
    "LEH": ["LEHIGH", "MOUNTAIN HAWKS", "LEH"],
    "HOLY": ["HOLY CROSS", "CRUSADERS", "HC", "HOLY"],
    "COLG": ["COLGATE", "RAIDERS", "COLG"],
    "FOR": ["FORDHAM", "RAMS", "FOR"],
    "BUCK": ["BUCKNELL", "BISON", "BUCK"],
    "GTWN": ["GEORGETOWN", "HOYAS", "GTWN"],
    "HCU": ["HOUSTON CHRISTIAN", "HOUSTON BAPTIST", "HUSKIES", "HCU", "HBU"],
    "SELA": ["SOUTHEASTERN LOUISIANA", "SE LOUISIANA", "LIONS", "SELA"],
    "MCN": ["MCNEESE", "MCNEESE STATE", "MCNEESE ST", "COWBOYS", "MCN"],
    "NICH": ["NICHOLLS", "NICHOLLS STATE", "NICHOLLS ST", "COLONELS", "NICH"],
    "NWST": ["NORTHWESTERN STATE", "NORTHWESTERN ST", "NW STATE", "NW ST", "DEMONS", "NWST"],
    "UIW": ["INCARNATE WORD", "CARDINALS", "UIW"],
    "LAM": ["LAMAR", "CARDINALS", "LAM"],
    "TAMUC": ["TEXAS A&M-COMMERCE", "TEXAS A&M COMMERCE", "EAST TEXAS A&M", "LIONS", "TAMUC"],
    "AMCC": ["TEXAS A&M-CORPUS CHRISTI", "TEXAS A&M CORPUS CHRISTI", "TEXAS A&M CORPUS", "TEXAS A&M CC", "TEXAS A&M-CC", "TX A&M-CORPUS CHRISTI", "TX A&M CORPUS CHRISTI", "TX A&M-CC", "TX A&M CC", "ISLANDERS", "AMCC", "TAMUCC"],
    "UTA": ["UT ARLINGTON", "UT-ARLINGTON", "TEXAS-ARLINGTON", "TEXAS ARLINGTON", "TX-ARLINGTON", "TX ARLINGTON", "MAVERICKS", "UTA"],
    "UTRGV": ["UT RIO GRANDE VALLEY", "UT RIO GRAND VALLEY", "UT-RIO GRANDE VALLEY", "TEXAS-RIO GRANDE VALLEY", "TEXAS RIO GRANDE VALLEY", "UTRGV", "VAQUEROS"],
    "WEBB": ["GARDNER-WEBB", "GARDNER WEBB", "RUNNIN' BULLDOGS", "RUNNIN BULLDOGS", "WEBB", "GWU"],
    "CHSO": ["CHARLESTON SOUTHERN", "BUCCANEERS", "CHSO", "CSU"],
    "COFC": ["CHARLESTON", "COLLEGE OF CHARLESTON", "COLL OF CHARLESTON", "COUGARS", "COFC", "CHAR"],
    "LINW": ["LINDENWOOD", "LIONS", "LINW"],
    "MHU": ["MERCY HURST", "MERCYHURST", "LAKERS", "MHU"],
    "MVSU": ["MISSISSIPPI VALLEY STATE", "MISS VALLEY ST", "MISS VALLEY STATE", "MISSISSIPPI VALLEY ST", "DELTA DEVILS", "MVSU"],
    "UWGA": ["WEST GEORGIA", "W GEORGIA", "W. GEORGIA", "WOLVES", "UWGA"],
    "WFA": ["WEST FLORIDA", "W FLORIDA", "W. FLORIDA", "ARGONAUTS", "WFA"],
    "NORF": ["NORFOLK STATE", "NORFOLK ST", "SPARTANS", "NORF", "NSU"],
    "BOWIE": ["BOWIE STATE", "BOWIE ST", "BULLDOGS", "BOWIE", "BSU"],
    "STET": ["STETSON", "HATTERS", "STET"],
    "BCU": ["BETHUNE-COOKMAN", "BETHUNE COOKMAN", "WILDCATS", "BCU"],
    "DSU": ["DELAWARE STATE", "DELAWARE ST", "HORNETS", "DSU"],
    "PENN": ["PENN", "PENNSYLVANIA", "PENN QUAKERS", "PENNSYLVANIA QUAKERS", "UPENN", "U OF PENN"],
    "UST": ["ST. THOMAS", "ST THOMAS", "ST. THOMAS (MN)", "ST THOMAS (MN)", "ST. THOMAS-MN", "ST THOMAS-MN", "ST THOMAS MN", "SAINT THOMAS", "TOMMIES", "UST"],
    "LIU": ["LONG ISLAND", "LIU", "LIU-POST", "LIU POST", "LIU-BROOKLYN", "LIU BROOKLYN", "LONG ISLAND UNIVERSITY", "SHARKS", "LIU SHARKS"],
    "GRAM": ["GRAMBLING", "GRAMBLING STATE", "GRAMBLING ST", "TIGERS", "GRAM"],
    "PV": ["PRAIRIE VIEW", "PRAIRIE VIEW A&M", "PRAIRIE VIEW AM", "PANTHERS", "PV", "PVAMU"],
    "SEA": ["SEATTLE", "SEATTLE U", "SEATTLE U.", "SEATTLE UNIVERSITY", "REDHAWKS", "SEA"],
    "IUIN": ["IU INDY", "IUPUI", "IU INDIANAPOLIS", "INDIANA-PURDUE INDIANAPOLIS", "JAGUARS", "IUIN"],
    "UALR": ["LITTLE ROCK", "ARKANSAS-LITTLE ROCK", "ARKANSAS LITTLE ROCK", "ARK-LITTLE ROCK", "ARK LITTLE ROCK", "TROJANS", "UALR", "LR"],
    "CCSU": ["CENTRAL CONNECTICUT STATE", "CENTRAL CONNECTICUT ST", "CENTRAL CONNECTICUT", "CENTRAL CONN. ST", "CENTRAL CONN ST", "CENTRAL CONN.", "CENTRAL CONN", "C CONN ST", "C CONNECTICUT ST", "BLUE DEVILS", "CCSU"],
    "FDU": ["FAIRLEIGH DICKINSON", "FAIRLEIGH-DICKINSON", "KNIGHTS", "FDU"],
    "UIC": ["UIC", "ILLINOIS-CHICAGO", "ILLINOIS CHICAGO", "IL CHICAGO", "FLAMES"],
    "UMBC": ["UMBC", "MD BALTIMORE CO", "MD-BALTIMORE CO", "MARYLAND-BALTIMORE COUNTY", "MARYLAND BALTIMORE COUNTY", "RETRIEVERS"],
    "MSM": ["MOUNT ST. MARY'S", "MOUNT ST MARY'S", "MOUNT ST MARYS", "MOUNT SAINT MARY'S", "MT. ST. MARY'S", "MT ST MARY'S", "MT ST MARYS", "MOUNTAINEERS", "MSM"],
    "NJIT": ["NJIT", "NJ TECH", "NEW JERSEY TECH", "NEW JERSEY INSTITUTE OF TECHNOLOGY", "HIGHLANDERS"],
    "OMA": ["OMAHA", "NEBRASKA-OMAHA", "NEBRASKA OMAHA", "NEB-OMAHA", "NEB OMAHA", "MAVERICKS", "OMA"],
    "UNO": ["NEW ORLEANS", "LSU NEW ORLEANS", "PRIVATEERS", "UNO"],
    "SFPA": ["SAINT FRANCIS", "SAINT FRANCIS (PA)", "SAINT FRANCIS PA", "SAINT FRANCIS-PA", "ST. FRANCIS (PA)", "ST FRANCIS (PA)", "ST. FRANCIS-PA", "ST FRANCIS-PA", "ST. FRANCIS PA", "ST FRANCIS PA", "RED FLASH", "SFPA", "SFU"],
    "WICH": ["WICHITA STATE", "WICHITA ST", "WICHITA ST.", "SHOCKERS", "WICH", "WSU"],
}

CFB_DIR_MAPS = [
    ("EASTERN", "E"), ("WESTERN", "W"), ("SOUTHERN", "S"),
    ("NORTHERN", "N"), ("CENTRAL", "C"), ("SOUTHEASTERN", "SE"),
    ("NORTHWESTERN", "NW"), ("NORTHEASTERN", "NE"), ("SOUTHWESTERN", "SW"),
    ("SOUTHEAST", "SE"), ("NORTHWEST", "NW"), ("NORTHEAST", "NE"), ("SOUTHWEST", "SW"),
    ("SOUTHERN", "SO"), ("NORTHERN", "NO"),
    ("EAST", "E"), ("WEST", "W"), ("SOUTH", "S"), ("NORTH", "N")
]


def generate_dynamic_cfb_aliases(market, name, abbr):
    """
    Generates all plausible string representations of a CFB team given market, mascot name, and abbreviation.
    """
    aliases = set()
    abbr_clean = str(abbr or "").upper().strip()
    market_clean = str(market or "").upper().strip()
    name_clean = str(name or "").upper().strip()

    # Disambiguate SBD's LOU (used for Louisiana Ragin' Cajuns) vs Louisville
    if abbr_clean == "LOU" and ("LOUISIANA" in market_clean or "CAJUN" in name_clean):
        abbr_clean = "ULL"

    if abbr_clean:
        aliases.add(abbr_clean)

    name_no_apos = re.sub(r"['\"]", "", name_clean)
    if name_clean:
        aliases.add(name_clean)
        clean_n = re.sub(r"[^\w\s]", " ", name_clean)
        aliases.add(" ".join(clean_n.split()))
        if name_no_apos != name_clean:
            aliases.add(name_no_apos)
            aliases.add(" ".join(re.sub(r"[^\w\s]", " ", name_no_apos).split()))
        if "HAWKEYE" in name_clean:
            aliases.add("HAWKIES")

    market_variants = set()
    if market_clean:
        market_variants.add(market_clean)
        clean_m = re.sub(r"[^\w\s]", " ", market_clean)
        clean_m = " ".join(clean_m.split())
        market_variants.add(clean_m)

        # Handle parenthetical state/region (e.g. "St. Thomas (MN)" -> "ST THOMAS-MN", "ST. THOMAS-MN", "ST THOMAS")
        m_paren = re.search(r"\(([^)]+)\)", market_clean)
        if m_paren:
            base_m = re.sub(r"\([^)]+\)", "", market_clean).strip()
            st_code = m_paren.group(1).strip()
            market_variants.add(base_m)
            market_variants.add(f"{base_m}-{st_code}")
            market_variants.add(f"{base_m} {st_code}")
            market_variants.add(f"{base_m}-{st_code}".replace(".", ""))
            market_variants.add(f"{base_m}".replace(".", ""))

        # Handle UC / UNC / Cal State / UT prefix conventions used by DraftKings & Circa
        for m in list(market_variants):
            m_uc = re.match(r"^UC\s+(.+)$", m)
            if m_uc:
                rest = m_uc.group(1).strip()
                market_variants.add(f"UC-{rest}")
                market_variants.add(f"UC - {rest}")
                market_variants.add(f"CALIFORNIA {rest}")
                market_variants.add(f"CAL-{rest}")
            m_unc = re.match(r"^UNC\s+(.+)$", m)
            if m_unc:
                rest = m_unc.group(1).strip()
                market_variants.add(f"UNC-{rest}")
                market_variants.add(f"NC {rest}")
                market_variants.add(f"NC-{rest}")
                market_variants.add(f"NORTH CAROLINA {rest}")
                market_variants.add(f"N CAROLINA {rest}")
            m_csu = re.match(r"^CAL(?:IFORNIA)?\s+STATE\s+(.+)$", m)
            if m_csu:
                rest = m_csu.group(1).strip()
                market_variants.add(f"CSU-{rest}")
                market_variants.add(f"CSU {rest}")
                market_variants.add(f"CS-{rest}")
                market_variants.add(f"CS {rest}")
                market_variants.add(f"CAL ST {rest}")
            m_ut = re.match(r"^UT\s+(.+)$", m)
            if m_ut:
                rest = m_ut.group(1).strip()
                market_variants.add(f"UT-{rest}")
                market_variants.add(f"TEXAS-{rest}")
                market_variants.add(f"TEXAS {rest}")
                market_variants.add(f"TX-{rest}")
                market_variants.add(f"TX {rest}")

        # State & Saint variants
        for m in list(market_variants):
            if re.search(r"\bSTATE\b", m):
                market_variants.add(re.sub(r"\bSTATE\b", "ST", m))
                market_variants.add(re.sub(r"\bSTATE\b", "ST.", m))
            if re.search(r"\bST\.?\b", m):
                market_variants.add(re.sub(r"\bST\.?\b", "STATE", m))
            if re.search(r"^SAINT\b", m):
                no_apos = m.replace("'", "")
                market_variants.add(re.sub(r"^SAINT\b", "ST", no_apos))
                market_variants.add(re.sub(r"^SAINT\b", "ST.", no_apos))
                market_variants.add(re.sub(r"^SAINT\b", "ST", m))
            if re.search(r"^ST\.?\s", m):
                no_apos = m.replace("'", "").replace(".", "")
                market_variants.add(no_apos)
                market_variants.add(re.sub(r"^ST\b", "SAINT", no_apos))
            if " " in m:
                market_variants.add(m.replace(" ", "-"))
            if "-" in m:
                market_variants.add(m.replace("-", " "))

        # Florida / FL variants
        for m in list(market_variants):
            if "FLORIDA" in m:
                market_variants.add(m.replace("FLORIDA", "FL"))
            if re.search(r"\bFL\b", m):
                market_variants.add(re.sub(r"\bFL\b", "FLORIDA", m))

        # Directional variants (prefix-only or word-boundary)
        for m in list(market_variants):
            for full_dir, short_dir in CFB_DIR_MAPS:
                if re.match(r"^" + full_dir + r"\b", m):
                    market_variants.add(re.sub(r"^" + full_dir + r"\b", short_dir, m))
                    market_variants.add(re.sub(r"^" + full_dir + r"\b", short_dir + ".", m))
                if re.match(r"^" + short_dir + r"\b", m):
                    market_variants.add(re.sub(r"^" + short_dir + r"\b", full_dir, m))

        # Re-apply state variants on directional results
        for m in list(market_variants):
            if re.search(r"\bSTATE\b", m):
                market_variants.add(re.sub(r"\bSTATE\b", "ST", m))
                market_variants.add(re.sub(r"\bSTATE\b", "ST.", m))
            if re.search(r"\bST\.?\b", m):
                market_variants.add(re.sub(r"\bST\.?\b", "STATE", m))

        # Add "<Market> U" variant used by Circa/DraftKings (e.g. Seattle U, Minnesota U, Utah U)
        for m in list(market_variants):
            if not m.endswith(" U") and not m.endswith(" ST") and not m.endswith(" STATE"):
                market_variants.add(f"{m} U")

    for m in market_variants:
        aliases.add(m)
        if name_clean:
            aliases.add(f"{m} {name_clean}")
            if name_no_apos != name_clean:
                aliases.add(f"{m} {name_no_apos}")
            if "HAWKEYE" in name_clean:
                aliases.add(f"{m} HAWKIES")

    # Check custom CFB mappings
    for k, custom_list in CFB_CUSTOM_MAP.items():
        matched = False
        if abbr_clean and abbr_clean == k:
            matched = True
        elif market_variants and any(item.upper() in market_variants for item in custom_list):
            matched = True
        if matched:
            for item in custom_list:
                item_u = item.upper()
                aliases.add(item_u)
                if name_clean and not any(part in item_u for part in name_clean.split()):
                    aliases.add(f"{item_u} {name_clean}")
                    if name_no_apos != name_clean:
                        aliases.add(f"{item_u} {name_no_apos}")

    return sorted([a for a in aliases if a])
