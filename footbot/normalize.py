# -*- coding: utf-8 -*-
"""Normalisation des noms d'equipes et de competitions pour fusionner les sources."""
import re
import unicodedata

# Alias : cle normalisee -> forme canonique "footbot"
ALIASES = {
    "man utd": "manchester utd", "man united": "manchester utd",
    "manchester united": "manchester utd", "man utd fc": "manchester utd",
    "man city": "manchester city", "manchester city": "manchester city",
    "wolves": "wolverhampton", "wolverhampton": "wolverhampton",
    "spurs": "tottenham", "tottenham": "tottenham", "tottenham hotspur": "tottenham",
    "newcastle": "newcastle utd", "newcastle united": "newcastle utd",
    "nottingham forest": "nottingham forest", "nottm forest": "nottingham forest",
    "nott'le forest": "nottingham forest",
    "west ham": "west ham utd", "west ham united": "west ham utd",
    "leeds": "leeds utd", "leeds united": "leeds utd",
    "brighton": "brighton", "brighton hove albion": "brighton",
    "brighton and hove albion": "brighton",
    "arsenal": "arsenal", "liverpool": "liverpool", "chelsea": "chelsea",
    "paris sg": "paris saint germain", "paris saint germain": "paris saint germain",
    "paris saint-germain": "paris saint germain", "psg": "paris saint germain",
    "st etienne": "saint etienne", "saint etienne": "saint etienne",
    "paris fc": "paris fc",
    "internazionale": "inter", "inter": "inter", "inter milan": "inter",
    "internacional": "internacional",
    "atletico madrid": "atletico madrid", "atletico": "atletico madrid",
    "real betis": "betis", "betis": "betis",
    "deportivo la coruna": "deportivo la coruna",
    "fc koln": "cologne", "koln": "cologne", "cologne": "cologne",
    "bayern munich": "bayern munich", "bayern": "bayern munich",
    "borussia dortmund": "dortmund", "dortmund": "dortmund",
    "borussia monchengladbach": "monchengladbach", "monchengladbach": "monchengladbach",
    "borussia mg": "monchengladbach",
    "eintracht frankfurt": "francfort", "francfort": "francfort",
    "leverkusen": "leverkusen", "bayer leverkusen": "leverkusen",
    "rb leipzig": "rb leipzig", "leipzig": "rb leipzig",
    "hangzhou": "hangzhou",
    "ath bilbao": "athletic bilbao", "athletic bilbao": "athletic bilbao",
    "athletic club": "athletic bilbao",
    "real sociedad": "real sociedad", "celta vigo": "celta vigo",
    "villarreal": "villarreal", "valencia": "valencia", "sevilla": "sevilla",
    "alaves": "alaves", "alaves": "alaves", "deportivo alaves": "alaves",
    "getafe": "getafe", "osasuna": "osasuna", "mallorca": "mallorca",
    "real madrid": "real madrid", "barcelona": "barcelona",
    "girona": "girona", "rayo vallecano": "rayo vallecano",
    "getafe": "getafe", "espanyol": "espanyol", "espanyol": "espanyol",
    "huesca": "huesca", "cadiz": "cadiz", "granada": "granada",
    "elche": "elche", "levante": "levante", "eibar": "eibar",
    "napoli": "napoli", "juventus": "juventus", "lazio": "lazio",
    "as roma": "roma", "roma": "roma", "ac milan": "ac milan", "milan": "ac milan",
    "fiorentina": "fiorentina", "atalanta": "atalanta", "bologna": "bologna",
    "torino": "torino", "udinese": "udinese", "genoa": "genoa", "genoa": "genoa",
    "sampdoria": "sampdoria", "sassuolo": "sassuolo", "empoli": "empoli",
    "lecce": "lecce", "monza": "monza", "cagliari": "cagliari", "verona": "verona",
    "como": "como", "parma": "parma",
    "lyon": "lyon", "lens": "lens", "lille": "lille", "marseille": "marseille",
    "monaco": "monaco", "nice": "nice", "rennes": "rennes", "strasbourg": "strasbourg",
    "nantes": "nantes", "toulouse": "toulouse", "brest": "brest",
    "montpellier": "montpellier", "reims": "reims", "le havre": "le havre",
    "auxerre": "auxerre", "angers": "angers", "metz": "metz", "lorient": "lorient",
    "ajax": "ajax", "psv": "psv", "psv eindhoven": "psv", "feyenoord": "feyenoord",
    "az alkmaar": "az alkmaar", "az": "az alkmaar", "fc utrecht": "utrecht",
    "benfica": "benfica", "porto": "porto", "sporting cp": "sporting lisbonne",
    "sporting lisbon": "sporting lisbonne", "sporting": "sporting lisbonne",
    "braga": "braga", "familicao": "familicao",
    "galatasaray": "galatasaray", "fenerbahce": "fenerbahce",
    "besiktas": "besiktas", "trabzonspor": "trabzonspor",
    "celtic": "celtic", "celtic fc": "celtic", "rangers": "rangers",
    "club brugge": "club brugge", "anderlecht": "anderlecht",
    "genk": "genk", "union saint gilloise": "union saint gilloise",
    "st gilloise": "union saint gilloise", "union sg": "union saint gilloise",
    # --- alias etendus (croisement ClubElo / Understat / FBref / TheSportsDB) ---
    "everton": "everton", "fulham": "fulham", "crystal palace": "crystal palace",
    "brentford": "brentford", "wolverhampton wanderers": "wolverhampton",
    "bournemouth": "bournemouth", "afc bournemouth": "bournemouth",
    "luton town": "luton", "burnley": "burnley", "sunderland": "sunderland",
    "coventry city": "coventry", "west bromwich albion": "west bromwich albion",
    "west brom": "west bromwich albion",
    "stoke city": "stoke city", "norwich city": "norwich",
    "queens park rangers": "queens park rangers", "qpr": "queens park rangers",
    "swansea city": "swansea", "cardiff city": "cardiff",
    "preston north end": "preston north end", "blackburn rovers": "blackburn",
    "hull city": "hull city", "sheffield united": "sheffield utd",
    "sheffield wednesday": "sheffield wednesday", "wigan athletic": "wigan",
    "derby county": "derby", "plymouth argyle": "plymouth",
    "oxford united": "oxford utd",
    "hamburger sv": "hamburger sv", "hamburg": "hamburger sv",
    "hannover 96": "hannover", "hertha bsc": "hertha berlin",
    "hertha berlin": "hertha berlin", "schalke 04": "schalke 04",
    "werder bremen": "werder bremen", "mainz 05": "mainz",
    "vfb stuttgart": "stuttgart", "fc augsburg": "augsburg",
    "fc heidenheim": "heidenheim", "karlsruher sc": "karlsruhe",
    "fortuna dusseldorf": "dusseldorf", "bayern munchen": "bayern munich",
    "bayer 04 leverkusen": "leverkusen", "m gladbach": "monchengladbach",
    "hellas verona": "verona", "as monaco": "monaco", "lille osc": "lille",
    "olympique lyonnais": "lyon", "olympique de marseille": "marseille",
    "stade rennais": "rennes", "stade brestois": "brest", "toulouse fc": "toulouse",
    "fc nantes": "nantes", "rc lens": "lens", "montpellier hsc": "montpellier",
    "le havre ac": "le havre", "aj auxerre": "auxerre", "angers sco": "angers",
    "fc metz": "metz", "stade de reims": "reims", "rc strasbourg": "strasbourg",
    "ca osasuna": "osasuna", "rcd mallorca": "mallorca", "sevilla fc": "sevilla",
    "valencia cf": "valencia", "deportivo": "deportivo la coruna",
    "fc twente": "twente", "sc heerenveen": "heerenveen",
    "nec nijmegen": "nec", "vitoria guimaraes": "guimaraes",
    "vitoria sc": "guimaraes", "kv mechelen": "mechelen",
    "standard liege": "standard", "dundee united": "dundee united",
    "hibernian": "hibernian", "hibs": "hibernian",
    "vasco da gama": "vasco", "atletico paranaense": "athletico paranaense",
    "club america": "america", "guadalajara": "chivas", "chivas": "chivas",
    "tigres uanl": "tigres", "pumas unam": "pumas",
    "newells old boys": "newells old boys", "inter miami": "inter miami",
    "seattle sounders": "seattle sounders", "columbus crew": "columbus crew",
    "atlanta utd": "atlanta utd", "la galaxy": "la galaxy",
    # --- alias noms abreges football-data <-> noms complets Pinnacle/ESPN ---
    # Angleterre
    "hull": "hull city", "ipswich": "ipswich town",
    "nott m forest": "nottingham forest",
    "birmingham": "birmingham city", "bolton": "bolton wanderers",
    "charlton": "charlton athletic", "lincoln": "lincoln city",
    "preston": "preston north end", "stoke": "stoke city",
    # Allemagne
    "ein frankfurt": "francfort",
    # Espagne
    "ath madrid": "atletico madrid", "celta": "celta vigo",
    "la coruna": "deportivo la coruna", "santander": "racing santander",
    "sociedad": "real sociedad", "vallecano": "rayo vallecano",
    # Belgique
    "antwerp": "royal antwerp", "kortrijk": "kv kortrijk",
    "st truiden": "sint truidense", "waregem": "zulte waregem",
    "westerlo": "kvc westerlo",
    "royal charleroi": "charleroi", "oh leuven": "oud heverlee leuven",
    "waasland beveren": "beveren",
    # Pays-Bas
    "cambuur": "cambuur leeuwarden", "den haag": "ado den haag",
    "for sittard": "fortuna sittard", "zwolle": "pec zwolle",
    "nijmegen": "nec",
    # Portugal
    "sp lisbon": "sporting lisbonne", "sp braga": "braga",
    "estrela": "estrela da amadora", "nacional": "nacional da madeira",
    # Turquie
    "rizespor": "caykur rizespor", "corum": "corum belediyespor",
    "buyuksehyr": "istanbul basaksehir",
}

_STRIP = re.compile(r"[^a-z0-9 ]+")


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def _tokens(s: str) -> str:
    s = strip_accents(s or "").lower()
    s = s.replace("-", " ").replace(".", " ").replace("'", " ")
    s = _STRIP.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_team(name: str) -> str:
    """Cle de fusion : accents/ponctuation supprimes + alias appliques."""
    t = _tokens(name)
    if not t:
        return ""
    if t in ALIASES:
        return ALIASES[t]
    # gerundia courantes : "fc X", "X fc", "cf X"...
    t2 = re.sub(r"\b(fc|cf|afc|sc|sk|ac|as|ssd|calcio)\b", " ", t)
    t2 = re.sub(r"\s+", " ", t2).strip()
    return ALIASES.get(t2, t2 or t)


def similar(a: str, b: str) -> float:
    import difflib
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


LEAGUE_LABELS = {
    "E0": "Premier League (ANG)", "E1": "Championship (ANG)",
    "D1": "Bundesliga (ALL)", "I1": "Serie A (ITA)", "SP1": "La Liga (ESP)",
    "F1": "Ligue 1 (FRA)", "B1": "Jupiler Pro League (BEL)", "N1": "Eredivisie (PAYS-BAS)",
    "P1": "Liga Portugal", "T1": "Super Lig (TUR)", "G1": "Super League (GRE)",
    "SC0": "Premiership (ECO)",
    "eng.1": "Premier League (ANG)", "eng.2": "Championship (ANG)",
    "esp.1": "La Liga (ESP)", "ita.1": "Serie A (ITA)", "ger.1": "Bundesliga (ALL)",
    "fra.1": "Ligue 1 (FRA)", "ned.1": "Eredivisie", "por.1": "Liga Portugal",
    "tur.1": "Super Lig (TUR)", "sco.1": "Premiership (ECO)", "bel.1": "Pro League (BEL)",
    "bra.1": "Brasileirao", "arg.1": "Liga Profesional (ARG)", "usa.1": "MLS",
    "mex.1": "Liga MX", "uefa.champions": "Ligue des Champions",
    "uefa.europa": "Ligue Europa", "uefa.europa.conf": "Conference Europeenne",
}


def league_label(code: str) -> str:
    return LEAGUE_LABELS.get(code, code)
