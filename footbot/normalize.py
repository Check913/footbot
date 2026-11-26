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
