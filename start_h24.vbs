' Lance le watchdog FootBot en arriere-plan (aucune fenetre visible)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "C:\Users\check\footbot"
sh.Run """C:\Users\check\footbot\run_h24.bat""", 0, False
