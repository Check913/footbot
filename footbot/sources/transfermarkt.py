# -*- coding: utf-8 -*-
"""Source Transfermarkt — EXPERIMENTALE, desactivee par defaut.

Transfermarkt est accessible (200 verifie le 2026-11-26) mais ses CGU
interdisent le scraping automatique : l'adapteur est fourni pour un usage
prive, a faible frequence (cache 12h), et desactive par defaut
(sources.transfermarkt.enabled=false). Il recupere la liste des joueurs
blesses/suspendus d'un club via la recherche du club puis sa page profil.
"""
import re
from typing import Dict, List, Optional
from urllib.parse import quote

from bs4 import BeautifulSoup

from ..normalize import norm_team
from .base import SourceAdapter

BASE = "https://www.transfermarkt.com"


class TransfermarktSource(SourceAdapter):
    name = "transfermarkt"
    priority = 30

    def _search_club(self, team_name: str) -> Optional[str]:
        url = f"{BASE}/schnellsuche/schnellsuche?query={quote(team_name)}&SpaId=3"
        res = self.fetch.get(url, kind="tm_absences", respect_robots=False)
        if res is None:
            return None
        m = re.search(r'href="(/[^"]*/startseite/verein/(\d+))"', res.text)
        if m:
            return m.group(1)
        return None

    def fetch_injuries(self, match) -> Optional[dict]:
        out: Dict[str, List[dict]] = {}
        for side_name in (match.home, match.away):
            club_path = self._search_club(side_name)
            if not club_path:
                continue
            res = self.fetch.get(BASE + club_path, kind="tm_absences", respect_robots=False)
            if res is None:
                continue
            soup = BeautifulSoup(res.text, "html.parser")
            players = []
            # Boite "Ausfaelle / absences" : tables dont l'en-tete mentionne raison/blessure
            for table in soup.find_all("table"):
                txt = table.get_text(" ", strip=True).lower()
                if ("blessure" in txt or "injury" in txt or "suspension" in txt
                        or "ausfall" in txt or "verletzt" in txt or "rot" in txt):
                    for tr in table.find_all("tr")[:30]:
                        tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                        if len(tds) >= 2 and tds[0]:
                            players.append({"player": tds[0], "status": " | ".join(tds[1:4])})
            if players:
                out[norm_team(side_name)] = players[:20]
        return out or None
