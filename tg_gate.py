# -*- coding: utf-8 -*-
"""ViralForge - passerelle Telegram LOCALE (independante des horaires GitHub).

Execute par une tache Windows toutes les 1 minute (schtasks). Lit les
commandes Telegram du bot @Youtube555000_bot (getUpdates, short-poll) et,
quand le proprietaire (8745002877) envoie /generate :
  1. accuse de reception IMMEDIAT envoye a l'utilisateur ;
  2. `gh workflow run tg-commander.yml -R Check913/viralforge` -> GitHub
     genere la video (depot public = minutes gratuites) et l'envoie par
     Telegram, SANS publication ;
  3. l'offset Telegram avance pour marquer la commande lue.

Un seul passage par execution (la tache rappelle le script chaque minute).
Confirmation d'offset AVANT le dispatch GitHub -> pas de double declenchement
avec le capteur GitHub (tg-commander) : si GitHub a deja confirme l'update,
le serveur Telegram ne le renvoie de toute facon pas.
Fichiers : vf_tg_token.txt (token du bot), vf_gate_offset.json (offset),
vf_gate.log (journal horodate). Exit toujours 0 (la tache ne doit pas error).
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
TOKEN_FILE = BASE / "vf_tg_token.txt"
OFFSET_FILE = BASE / "vf_gate_offset.json"
LOG_FILE = BASE / "vf_gate.log"
PENDING_FILE = BASE / "vf_gate_pending.json"
OWNER = "8745002877"
SUPPORTED = ("/generate",)
GH_EXE = r"C:\Program Files\GitHub CLI\gh.exe"


def log(msg):
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def tg(token, method, payload):
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (token, method),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def dispatch_workflow():
    """gh workflow run tg-commander. Retourne True si enfile avec succes.
    Sous tache planifiee (pas de console), subprocess DOIT utiliser DEVNULL
    partout sinon OSError(9, 'Descripteur non valide')."""
    gh = GH_EXE if os.path.exists(GH_EXE) else "gh"
    try:
        proc = subprocess.run(
            [gh, "workflow", "run", "tg-commander.yml",
             "-R", "Check913/viralforge"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
            timeout=90)
        return proc.returncode == 0
    except Exception as exc:
        log("dispatch gh exception: %r" % (exc,))
        return False


def load_pending():
    try:
        return json.loads(PENDING_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_pending(items):
    try:
        PENDING_FILE.write_text(json.dumps(items), encoding="utf-8")
    except Exception as exc:
        log("ERREUR ecriture pending: %r" % (exc,))


def main():
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        log("ERREUR: vf_tg_token.txt absent/illisible")
        return 0
    try:
        offset = int(json.loads(OFFSET_FILE.read_text(encoding="utf-8"))
                     .get("offset", 0))
    except Exception:
        offset = 0

    # 0) REPRISE D'ABORD, a CHAQUE passage, meme sans nouvel update
    #    Telegram (sinon la file n'est jamais re tentee : bug corrige).
    pending = load_pending()
    if pending:
        if dispatch_workflow():
            log("retry dispatch OK (%d en attente)" % len(pending))
            save_pending([])
        else:
            log("retry dispatch KO (%d en attente, re-tentative dans 1 min)"
                % len(pending))

    try:
        res = tg(token, "getUpdates",
                 {"offset": offset, "timeout": 0,
                  "allowed_updates": ["message"]})
    except Exception as exc:
        log("getUpdates KO: %r" % (exc,))
        return 0
    ups = res.get("result", [])
    if not ups:
        return 0

    new_offset = ups[-1]["update_id"] + 1
    demands = []
    for upd in ups:
        msg = upd.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip().lower()
        if chat != OWNER:
            log("update chat inconnu %s -> ignore" % chat)
            continue
        if any(text.startswith(c) for c in SUPPORTED):
            demands.append(chat)

    # Confirmation d'offset D'ABORD (pas de double declenchement possible).
    try:
        OFFSET_FILE.write_text(json.dumps({"offset": new_offset}),
                               encoding="utf-8")
    except Exception as exc:
        log("ERREUR ecriture offset: %r" % (exc,))

    # 1) Reprise : deja tentee avant getUpdates ; rechargement pour la file.
    pending = load_pending()

    # 2) Nouvelles commandes : ack + dispatch ; si le dispatch echoue,
    #    la demande est mise en file et re-tentee au prochain passage.
    for chat in demands:
        try:
            tg(token, "sendMessage", {"chat_id": chat, "text":
                "🎬 Génération demandée — c'est parti !\n\n"
                "• AUCUNE publication sur la chaîne\n"
                "• La vidéo arrive ICI en direct (~15-25 min)\n"
                "• Le quota YouTube n'est PAS consommé"})
        except Exception as exc:
            log("ack KO: %r" % (exc,))
        if dispatch_workflow():
            log("dispatch OK pour chat %s" % chat)
        else:
            if chat not in pending:
                pending.append(chat)
            save_pending(pending)
            log("dispatch KO pour chat %s -> mis en file de reprise" % chat)

    if demands:
        log("%d commande(s) /generate traitee(s)" % len(demands))
    elif ups:
        log("%d updates non-commande lus (offset -> %d)" % (len(ups), new_offset))
    return 0


if __name__ == "__main__":
    sys.exit(main())
