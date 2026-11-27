# -*- coding: utf-8 -*-
"""Source ClubElo (api.clubelo.com) — ratings Elo publiques et gratuits pour ~700 clubs
européens. C'est LA plateforme « peu connue mais immense » : un Elo comparable
INTER-championnats, que l'Elo interne du bot ne peut pas produire seul (il ne relie
les ligues que par les matchs UEFA ESPN). Données consommées :
  - ratings quotidiens (Rank,Club,Country,Level,Elo,From,To) -> table external_elos ;
  - blend avec l'Elo interne dans le pipeline (moteur de supériorité).
Dégradation gracieuse : l'hôte peut être lent/injoignable selon le réseau ; un seul
appel par jour (marqueur kv côté pipeline) avec timeout court côté routeur."""
import csv
import io
from datetime import date, timedelta
from typing import List, Optional

from .base import SourceAdapter

BASE = "https://api.clubelo.com"


def parse_ratings_csv(text: str) -> List[dict]:
    """Parse le CSV ClubElo -> liste de dicts {club, norm, country, level, elo, rank}."""
    from ..normalize import norm_team
    rows: List[dict] = []
    rdr = csv.DictReader(io.StringIO(text))
    for r in rdr:
        try:
            club = (r.get("Club") or "").strip()
            elo = float((r.get("Elo") or "0").strip() or 0)
            if not club or elo <= 0:
                continue
            rank = None
            raw_rank = (r.get("Rank") or "").strip()
            if raw_rank.isdigit():
                rank = int(raw_rank)
            rows.append({
                "club": club,
                "norm": norm_team(club),
                "country": (r.get("Country") or "").strip(),
                "level": (r.get("Level") or "").strip(),
                "elo": elo,
                "rank": rank,
            })
        except Exception:
            continue
    return rows


class ClubEloSource(SourceAdapter):
    """Source de ratings uniquement (pas de découverture de matchs)."""
    name = "clubelo"
    priority = 60

    def refresh_ratings(self) -> int:
        """Snapshot du jour (avec fallback sur les 3 derniers jours). -> nb clubs."""
        today = date.today()
        rows: List[dict] = []
        for d in (today, today - timedelta(days=1), today - timedelta(days=2)):
            res = self.fetch.get(f"{BASE}/{d.isoformat()}", kind="clubelo",
                                 respect_robots=False)
            if res is not None and res.status == 200 and res.text.strip():
                rows = parse_ratings_csv(res.text)
                if rows:
                    break
        if not rows:
            self._fail("snapshot ClubElo vide/injoignable")
            return 0
        self.db.upsert_external_elos("clubelo", rows)
        self._ok()
        return len(rows)

    def fetch_odds(self, match) -> list:
        return []

    def fetch_injuries(self, match) -> Optional[dict]:
        return None
