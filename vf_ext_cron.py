# -*- coding: utf-8 -*-
"""Cron externe de secours pour les workflows GitHub Actions.

Contexte : les crons GitHub (schedule) ne tirent plus (incident plateforme
connu nov. 2026, cf. community discussions 206019 / 207346). Le contournement
recommande par la communaute = un scheduler externe qui appelle
workflow_dispatch. Ce script est appele par le Planificateur Windows :
  - s'il n'y a PAS de run recent du workflow -> il le dispatche ;
  - s'il y a un run recent (cron GitHub reparti, ou run en cours) -> il saute.

Usage:
  python vf_ext_cron.py <repo> <workflow_file> <min_gap_minutes> [--check-only]

Exemples:
  python vf_ext_cron.py Check913/viralforge viralforge.yml 25
  python vf_ext_cron.py Check913/footbot footbot.yml 105
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

LOG = r"C:\Users\check\footbot\vf_extcron.log"
CREATE_NO_WINDOW = 0x08000000  # Windows : pas de fenetre console


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (ts, msg))
    except OSError:
        pass


def gh_runs(repo, workflow):
    out = subprocess.run(
        ["gh", "run", "list", "-R", repo, "--workflow", workflow,
         "--limit", "5", "--json", "createdAt,status,conclusion,event"],
        capture_output=True, text=True, timeout=90,
        stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
    )
    if out.returncode != 0:
        raise RuntimeError("gh run list rc=%s: %s" % (out.returncode, out.stderr.strip()[:200]))
    return json.loads(out.stdout or "[]")


def main():
    argv = sys.argv[1:]
    check_only = "--check-only" in argv
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 3:
        print("usage: vf_ext_cron.py <repo> <workflow> <min_gap_minutes> [--check-only]")
        return 2
    repo, workflow, gap_min = args[0], args[1], int(args[2])

    try:
        runs = gh_runs(repo, workflow)
    except Exception as exc:  # noqa: BLE001
        log("ERREUR list %s %s: %r" % (repo, workflow, exc))
        return 1

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=gap_min)
    running = [r for r in runs if r.get("status") not in (None, "completed")]
    recent = []
    for r in runs:
        created = r.get("createdAt")
        if not created:
            continue
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt > cutoff:
            recent.append(created)

    if running or recent:
        log("SKIP %s (%s): %d run(s) en cours, dernier run recent %s (garde %d min)"
            % (workflow, repo, len(running), recent[0] if recent else "-", gap_min))
        return 0

    if check_only:
        log("CHECK %s (%s): dispatcherait maintenant" % (workflow, repo))
        return 0

    try:
        r = subprocess.run(
            ["gh", "workflow", "run", workflow, "-R", repo],
            capture_output=True, text=True, timeout=90,
            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        log("DISPATCH ERREUR %s (%s): %r" % (workflow, repo, exc))
        return 1
    if r.returncode == 0:
        log("DISPATCH OK %s (%s) via cron externe" % (workflow, repo))
        return 0
    log("DISPATCH KO %s (%s): rc=%s %s" % (workflow, repo, r.returncode, r.stderr.strip()[:200]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
