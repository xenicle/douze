#!/usr/bin/env python3
"""Tests du superviseur de bandes et du scan — SANS carte, SANS bande lancée.

    python tools/test_douzefx.py

Ce qui est couvert : la logique pure, celle qu'on casse en corrigeant autre chose.
L'édition d'un rack HORS LIGNE compte parmi les plus utiles : c'est le seul chemin
disponible quand le moteur d'une bande est tombé, donc celui qui doit marcher
justement quand rien d'autre ne marche.

Pas couvert ici (il faut la carte et PipeWire) : le démarrage réel d'une bande, le
câblage du micro virtuel, l'horloge du graphe.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ECHECS = []
TOTAL = 0


def verifie(condition, quoi):
    global TOTAL
    TOTAL += 1
    if condition:
        print(f"  ok   {quoi}")
    else:
        ECHECS.append(quoi)
        print(f"  ECHEC {quoi}")


def test_slug():
    print("[test] identifiants de bande")
    import douzefx
    verifie(douzefx._slug("Écoute") == "ecoute",
            "les accents sont repliés (un nom de nœud PipeWire ne les supporte pas)")
    verifie(douzefx._slug("Micro Perche") == "micro_perche", "les espaces deviennent _")
    verifie(douzefx._slug("") == "bande", "un nom vide a un repli")
    verifie(douzefx._slug("###") == "bande", "un nom sans caractère utile aussi")


def test_nom_depuis_chemin():
    print("[test] nom de repli d'un plugin")
    import douzefx
    verifie(douzefx._name_from_path("/x/KStrip.vst3") == "KStrip", "extension retirée")
    verifie(douzefx._name_from_path("/x/Shell.vst3@0xdeadbeef") == "Shell",
            "suffixe d'UID retiré (shell VST3)")
    verifie(douzefx._name_from_path("") == "?", "chemin vide → repli lisible")


def test_rack_hors_ligne(tmp):
    print("[test] édition du rack bande ARRÊTÉE")
    import douzefx

    # Un rack n'est accepté que dans <config>/racks (cf. douzefx.rack_sur).
    douzefx.CONFIG_DIR = tmp
    os.makedirs(douzefx.racks_dir(), exist_ok=True)
    rack = os.path.join(douzefx.racks_dir(), "rack.json")
    with open(rack, "w") as f:
        json.dump({"version": 1, "bypass": False, "stages": []}, f)

    bande = douzefx.Strip({"id": "test", "name": "Test", "rack": rack,
                           "source": {}, "dest": {}}, 90)
    verifie(not bande.alive(), "la bande n'est pas vivante (aucun moteur)")

    verifie(bande.chain_add("/un.vst3"), "ajout hors ligne accepté")
    verifie(bande.chain_add("/deux.vst3"), "deuxième ajout")
    noms = [s["name"] for s in bande.chain()]
    verifie(noms == ["un", "deux"], f"ordre après ajouts : {noms}")

    verifie(bande.chain_move(0, 1), "déplacement accepté")
    noms = [s["name"] for s in bande.chain()]
    verifie(noms == ["deux", "un"], f"ordre après déplacement : {noms}")

    verifie(not bande.chain_move(0, 5), "déplacement hors bornes refusé")
    verifie(not bande.chain_move(0, 0), "déplacement sur place refusé")

    verifie(bande.chain_remove(0), "retrait accepté")
    verifie([s["name"] for s in bande.chain()] == ["un"], "il reste le bon")
    verifie(not bande.chain_remove(3), "retrait hors bornes refusé")

    # Le nom SAUVÉ par le moteur doit primer sur celui déduit du fichier : sur un
    # shell VST3 le chemin ne dit rien d'utile.
    with open(rack, "w") as f:
        json.dump({"stages": [{"path": "/x/Shell.vst3@0x1", "name": "RDeEsser Stereo"}]}, f)
    verifie(bande.chain()[0]["name"] == "RDeEsser Stereo",
            "le nom enregistré prime sur le nom de fichier")


def test_memoire_ecoute_directe(tmp):
    print("[test] mémoire de l'écoute directe (persistée)")
    import douzefx

    douzefx.LOG_DIR = tmp
    cfg = {"id": "mem", "name": "Mem", "rack": "", "source": {}, "dest": {}}

    a = douzefx.Strip(cfg, 91)
    verifie(a.prev_mute == {}, "vide au départ")
    a.prev_mute = {"1": True, "2": False}
    a.save_prev_mute()

    b = douzefx.Strip(cfg, 91)
    verifie(b.prev_mute == {"1": True, "2": False},
            "relue par une NOUVELLE instance (donc survit au redémarrage du démon)")


def test_rack_borne(tmp):
    print("[test] un rack hors de <config>/racks est refusé")
    import douzefx

    douzefx.CONFIG_DIR = tmp
    cible = os.path.join(tmp, "victime.txt")
    with open(cible, "w") as f:
        f.write("ne pas toucher")
    bande = douzefx.Strip({"id": "x", "name": "X", "rack": cible,
                           "source": {}, "dest": {}}, 91)
    verifie(not bande.chain_add("/un.vst3"), "chain_add refusé sur un fichier hors racks")
    with open(cible) as f:
        verifie(f.read() == "ne pas toucher", "le fichier visé est intact")
    for autre in ("../victime.json", os.path.join(tmp, "racks", "..", "v.json"),
                  os.path.join(tmp, "racks", "pas-json.txt")):
        verifie(douzefx.rack_sur(autre) == "", f"refusé : {autre}")
    verifie(douzefx.rack_sur(os.path.join(tmp, "racks", "ok.json")) != "",
            "accepté : <config>/racks/ok.json")


def test_config_bandes(tmp):
    print("[test] config des bandes : recâblage et fantômes")
    import douzefx

    # On détourne la config vers le dossier jetable : aucun risque de toucher
    # les vraies bandes de la machine.
    douzefx.CONFIG_DIR = tmp
    douzefx.STRIPS_PATH = os.path.join(tmp, "strips.json")
    douzefx.LOG_DIR = tmp
    with open(douzefx.STRIPS_PATH, "w") as f:
        json.dump({"strips": [
            {"id": "a", "name": "A", "rack": os.path.join(tmp, "racks", "a.json"),
             "source": {"client": "SSL 12 Pro", "channels": [1]},
             "dest": {"kind": "virtualmic", "name": "A"}, "cut_direct": ["1"]},
            {"id": "b", "name": "B", "rack": os.path.join(tmp, "racks", "b.json"),
             "source": {"client": "X", "channels": [1, 2]},
             "dest": {"kind": "jack", "client": "Y", "channels": [1, 2]}},
        ]}, f)

    sup = douzefx.Supervisor()
    verifie(sorted(sup.strips) == ["a", "b"], "les deux bandes sont chargées")

    # Bande à l'ARRÊT : rien à relancer, mais le changement doit être écrit.
    r = sup.update_strip("a", {"source": {"client": "Autre", "channels": [2]}})
    verifie(r["updated"] and not r["restarted"],
            "bande arrêtée : enregistrée sans relance")
    verifie(sup.get("a").cfg["source"]["client"] == "Autre",
            "le nouveau câblage est en mémoire")
    releve = [c for c in douzefx.load_strips()["strips"] if c["id"] == "a"][0]
    verifie(releve["source"]["client"] == "Autre",
            "et sur disque (donc il survit au redémarrage du démon)")

    # Un réglage qui ne touche PAS le câblage ne doit jamais relancer une bande :
    # cocher « démarrage auto » couperait le son pour rien.
    r = sup.update_strip("a", {"autostart": True})
    verifie(r["updated"] and not r["restarted"], "autostart ne recâble rien")

    verifie(not sup.update_strip("zzz", {"name": "?"})["updated"],
            "modifier une bande inconnue est refusé, pas planté")

    # Le rack ne doit PAS être touché par un recâblage : c'est ce qui sépare
    # « corriger la source » de « refaire la bande ».
    verifie(sup.get("a").cfg["rack"] == os.path.join(tmp, "racks", "a.json"),
            "le rack survit au recâblage")

    # strips.json édité à la main hors de Douze : la bande disparue ne doit pas
    # rester dans le superviseur, sinon plus rien ne peut la piloter.
    cfg = douzefx.load_strips()
    cfg["strips"] = [c for c in cfg["strips"] if c["id"] != "b"]
    douzefx.save_strips(cfg)
    sup.reload()
    verifie(list(sup.strips) == ["a"], "une bande retirée de la config disparaît")


def _graphe_factice():
    """Un graphe PipeWire minimal : un puits virtuel de bande, une application qui
    le VISE mais qui est retombée sur le sink par défaut, et une application qui ne
    vise rien (elle ne doit pas être touchée)."""
    noeud = lambda i, nom, cls, **kw: dict(
        id=i, type="PipeWire:Interface:Node",
        info={"props": dict(**{"node.name": nom, "media.class": cls}, **kw)})
    port = lambda i, nid, sens, num: dict(
        id=i, type="PipeWire:Interface:Port",
        info={"props": {"node.id": nid, "port.direction": sens, "port.id": num}})
    lien = lambda i, on, op, inn, ip: dict(
        id=i, type="PipeWire:Interface:Link",
        info={"output-node-id": on, "output-port-id": op,
              "input-node-id": inn, "input-port-id": ip})
    return [
        noeud(100, "douze_fx_in_test", "Audio/Sink", **{"object.serial": 500}),
        port(110, 100, "in", 0), port(111, 100, "in", 1),
        noeud(200, "vesktop", "Stream/Output/Audio",
              **{"target.object": "douze_fx_in_test"}),
        port(210, 200, "out", 0), port(211, 200, "out", 1),
        noeud(300, "ssl12.pb12", "Audio/Sink"),
        port(310, 300, "in", 0), port(311, 300, "in", 1),
        noeud(400, "autre-appli", "Stream/Output/Audio"),
        port(410, 400, "out", 0),
        lien(900, 200, 210, 300, 310), lien(901, 200, 211, 300, 311),
        lien(902, 400, 410, 300, 310),
    ]


def test_vue_partagee(tmp):
    print("[test] vue partagée : un seul interrogateur du moteur")
    import douzefx

    douzefx.CONFIG_DIR = tmp
    douzefx.STRIPS_PATH = os.path.join(tmp, "vue-strips.json")
    douzefx.LOG_DIR = tmp
    with open(douzefx.STRIPS_PATH, "w") as f:
        json.dump({"strips": [{"id": "v", "name": "V", "rack": "",
                               "source": {}, "dest": {}}]}, f)

    sup = douzefx.Supervisor()
    lectures = []

    # Le vrai moteur remet ses crêtes à zéro à chaque lecture : on l'imite en
    # comptant les lectures, puisque c'est exactement ce qui coûte un pic.
    def faux_snapshot():
        lectures.append(1)
        return {"id": "v", "live": {"in_peak": 0.5}}
    sup.strips["v"].snapshot = faux_snapshot

    a, b, c = sup.list(), sup.list(), sup.list()
    verifie(len(lectures) == 1,
            f"trois clients rapprochés = UNE lecture du moteur ({len(lectures)})")
    verifie(a == b == c, "et tous voient la même chose")

    verifie(sup.list(frais=True) and len(lectures) == 2,
            "on peut forcer une lecture fraîche")

    sup.oublier_vue()
    sup.list()
    verifie(len(lectures) == 3, "après une action, la vue périmée est relue")

    sup.vue_t -= sup.VUE_TTL + 1        # vieillit la vue
    sup.list()
    verifie(len(lectures) == 4, "et elle expire d'elle-même passé le TTL")


def test_profils(tmp):
    print("[test] profils de bandes")
    import douzefx

    douzefx.CONFIG_DIR = tmp
    douzefx.STRIPS_PATH = os.path.join(tmp, "prof-strips.json")
    douzefx.PROFILES_DIR = os.path.join(tmp, "profiles")
    douzefx.LOG_DIR = tmp

    os.makedirs(douzefx.racks_dir(), exist_ok=True)
    rack_a = os.path.join(douzefx.racks_dir(), "pa.json")
    with open(rack_a, "w") as f:
        json.dump({"version": 1, "bypass": False,
                   "stages": [{"path": "/x/Comp.vst3", "name": "Comp"}]}, f)
    with open(douzefx.STRIPS_PATH, "w") as f:
        json.dump({"strips": [{"id": "a", "name": "A", "rack": rack_a,
                               "source": {"client": "X", "channels": [1]},
                               "dest": {"kind": "virtualmic", "name": "A"},
                               "autostart": True}]}, f)

    sup = douzefx.Supervisor()
    verifie(sup.save_profile("Stream") == 1, "profil enregistré (1 bande)")
    verifie(douzefx.list_profiles() == ["Stream"], "il apparaît dans la liste")
    verifie(sup.profil_courant() == "Stream", "et devient le rappel courant")

    # Le rack est EMBARQUÉ : un profil doit se rappeler même si le fichier de
    # rack a été écrasé entre-temps.
    with open(_profil_fichier(tmp, "Stream")) as f:
        prof = json.load(f)
    verifie([s["name"] for s in prof["racks"]["a"]["stages"]] == ["Comp"],
            "la chaîne est dans le fichier de profil, pas juste référencée")

    # On bricole après coup : le rappel doit disparaître, sinon une config
    # modifiée se ferait passer pour le profil enregistré.
    sup.update_strip("a", {"name": "A bis"})
    verifie(sup.profil_courant() is None,
            "une modification manuelle défait le rappel")

    # Deuxième profil, avec une bande DIFFÉRENTE : le rappel doit remplacer, pas
    # fusionner.
    rack_b = os.path.join(douzefx.racks_dir(), "pb.json")
    with open(rack_b, "w") as f:
        json.dump({"version": 1, "bypass": False, "stages": []}, f)
    sup.add_strip({"id": "b", "name": "B", "rack": rack_b,
                   "source": {}, "dest": {}, "autostart": False})
    sup.save_profile("Musique")

    a_lancer = sup.load_profile("Stream")
    verifie(list(sup.strips) == ["a"],
            f"rappeler « Stream » ne laisse que sa bande ({list(sup.strips)})")
    verifie(a_lancer == ["a"], "les bandes en démarrage auto sont annoncées")
    verifie(sup.profil_courant() == "Stream", "le rappel est de nouveau posé")
    verifie(sup.get("a").cfg["name"] == "A", "le nom d'origine est restauré")

    # Le rack écrasé doit être remis en place par le rappel.
    with open(rack_a, "w") as f:
        json.dump({"version": 1, "bypass": False, "stages": []}, f)
    sup.load_profile("Stream")
    with open(rack_a) as f:
        verifie([s["name"] for s in json.load(f)["stages"]] == ["Comp"],
                "un rack écrasé est restauré par le rappel")

    verifie(sorted(douzefx.list_profiles()) == ["Musique", "Stream"], "deux profils")
    douzefx.delete_profile("Musique")
    verifie(douzefx.list_profiles() == ["Stream"], "suppression d'un profil")

    for mauvais in ("", "   ", "///"):
        try:
            douzefx._profile_path(mauvais)
            verifie(False, f"nom de profil vide refusé ({mauvais!r})")
        except ValueError:
            verifie(True, f"nom de profil sans caractère utile refusé ({mauvais!r})")


def _profil_fichier(tmp, nom):
    return os.path.join(tmp, "profiles", nom + ".json")


def test_bande_figee(tmp):
    print("[test] bande figée : « démarre » ≠ « ne répond plus »")
    import douzefx

    douzefx.LOG_DIR = tmp
    cfg = {"id": "f", "name": "F", "rack": "", "source": {}, "dest": {}}
    s = douzefx.Strip(cfg, 95)

    vivante = [True]
    reponse = [None]
    s.alive = lambda: vivante[0]
    s.api = lambda *a, **k: reponse[0]

    # 1) Elle démarre : jamais répondu, donc surtout PAS « figée » — c'est ce
    #    mélange qui affichait « Démarrage… » à l'infini sur une bande morte.
    snap = s.snapshot()
    verifie(not snap.get("frozen") and not snap["ready"],
            "au démarrage : ni prête, ni figée")

    # 2) Elle répond : prête.
    reponse[0] = {"name": "F", "stages": []}
    snap = s.snapshot()
    verifie(snap["ready"] and not snap.get("frozen"), "elle répond : prête")

    # 3) Elle se tait alors qu'elle avait répondu : figée, et on le DIT.
    reponse[0] = None
    snap = s.snapshot()
    verifie(snap.get("frozen") is True, "muette après avoir répondu : figée")
    verifie("son continue" in snap.get("problem", ""),
            f"le message dit que le son passe : {snap.get('problem')!r}")

    # 3 bis) Le cas le PLUS courant : l'API répond encore (valeurs en cache) et
    #        c'est le moteur lui-même qui se déclare figé. Le silence ne le
    #        trahirait pas — seul son aveu le révèle.
    reponse[0] = {"name": "F", "stages": [],
                  "frozen": True, "frozen_phase": "ouverture de l'éditeur natif"}
    snap = s.snapshot()
    verifie(snap["ready"] and snap.get("frozen") is True,
            "moteur qui s'avoue figé : prête ET figée à la fois")
    verifie("éditeur est perdu" in snap.get("problem", ""),
            f"le message nomme ce qui est perdu : {snap.get('problem')!r}")

    # 4) Un nouveau démarrage remet le compteur à zéro : sinon une bande relancée
    #    serait annoncée « figée » pendant toute son instanciation.
    reponse[0] = None
    s.a_repondu = False
    verifie(not s.snapshot().get("frozen"), "après relance : elle démarre, elle ne gèle pas")

    # 5) Process mort : ce n'est pas un gel, c'est un arrêt.
    vivante[0] = False
    snap = s.snapshot()
    verifie(not snap["running"] and not snap.get("frozen"),
            "process mort : arrêtée, pas figée")


def test_capteurs_paralleles():
    """Une application qui capte l'entrée MATÉRIELLE court-circuite la bande.

    Vécu le 19/08/2026 : Discord avait deux flux de capture, l'un sur le micro
    traité, l'autre — sans cible, donc posé sur le périphérique par défaut —
    directement sur les entrées brutes de la carte. Les interlocuteurs
    entendaient le micro non traité, et régler les plugins ne changeait rien
    puisque ce flux ne les traversait pas. Rien, nulle part, ne le disait.
    """
    print("[test] applications qui captent l'entrée brute en parallèle")
    from douzefx import capteurs_paralleles

    def noeud(i, nom, classe, appli=None):
        p = {"node.name": nom, "media.class": classe}
        if appli:
            p["application.name"] = appli
        return {"id": i, "type": "PipeWire:Interface:Node", "info": {"props": p}}

    def lien(src, dst):
        return {"id": 900 + src * 10 + dst, "type": "PipeWire:Interface:Link",
                "info": {"output-node-id": src, "input-node-id": dst}}

    carte = noeud(1, "alsa_input.ssl12", "Audio/Source")
    moteur = noeud(2, "douze-fx.mic", "Stream/Input/Audio")
    micvirt = noeud(3, "douze_fx_mic", "Audio/Source/Virtual")
    propre = noeud(4, "vesktop", "Stream/Input/Audio", "vesktop")     # sur le traité
    voleur = noeud(5, "vesktop", "Stream/Input/Audio", "vesktop")     # sur le brut
    hp = noeud(6, "vesktop", "Stream/Output/Audio", "vesktop")        # lecture : hors sujet

    base = [carte, moteur, micvirt, propre, voleur, hp,
            lien(1, 2), lien(2, 3), lien(3, 4)]

    verifie(capteurs_paralleles(base, "douze-fx.mic") == [],
            "graphe sain : personne d'autre ne capte l'entrée matérielle")

    avec = base + [lien(1, 5)]
    verifie(capteurs_paralleles(avec, "douze-fx.mic") == ["vesktop"],
            f"le deuxième flux est nommé : {capteurs_paralleles(avec, 'douze-fx.mic')}")

    # Un flux de LECTURE branché sur la carte n'est pas une captation.
    verifie(capteurs_paralleles(base + [lien(1, 6)], "douze-fx.mic") == [],
            "un flux de lecture ne déclenche pas l'alerte")

    # Une bande alimentée par son PROPRE puits virtuel : les applications qui y
    # jouent sont ce qu'elle traite, pas des concurrentes.
    puits = noeud(7, "douze_fx_in_retour", "Audio/Sink")
    ret = noeud(8, "douze-fx.retour", "Stream/Input/Audio")
    app = noeud(9, "vesktop", "Stream/Input/Audio", "vesktop")
    verifie(capteurs_paralleles([puits, ret, app, lien(7, 8), lien(7, 9)],
                                "douze-fx.retour") == [],
            "une source non matérielle ne déclenche rien")

    verifie(capteurs_paralleles(base, "douze-fx.absente") == [],
            "bande arrêtée (absente du graphe) : rien à signaler")


def test_threads_temps_reel(tmp):
    """Les threads audio d'une bande tournent-ils en SCHED_FIFO / SCHED_RR ?

    Vécu le 20/08/2026 : TOUT le chemin audio de la machine était en
    SCHED_OTHER. Les bandes se déclaraient en marche, les plugins traitaient,
    les vumètres bougeaient — et le son décrochait en rafale dès un partage
    d'écran 4K (994 xruns sur l'entrée de la carte). Rien nulle part ne le
    disait, et la cause était hors de Douze.
    """
    print("[test] threads audio hors temps réel")
    from douzefx import _sched_thread, threads_audio_sans_rt

    def stat(pid, comm, politique, prio=0):
        # /proc/<pid>/stat : champ 40 = rt_priority, champ 41 = policy. Après la
        # DERNIÈRE `)`, reste[0] est le champ 3, donc le champ N est reste[N-3].
        bourre = " ".join(["0"] * 36)
        return f"{pid} ({comm}) S {bourre} {prio} {politique} 0 0 0"

    def faux_proc(racine, pid, threads):
        for tid, (comm, politique) in enumerate(threads.items(), start=pid + 1):
            d = os.path.join(racine, str(pid), "task", str(tid))
            os.makedirs(d)
            with open(os.path.join(d, "comm"), "w") as f:
                f.write(comm + "\n")
            with open(os.path.join(d, "stat"), "w") as f:
                f.write(stat(tid, comm, politique))

    # --- le piège du champ `comm` -------------------------------------------
    racine = os.path.join(tmp, "proc-parse")
    os.makedirs(racine)
    piege = os.path.join(racine, "stat")
    with open(piege, "w") as f:
        f.write(stat(42, "au (bon) endroit", 1, 88))
    verifie(_sched_thread(piege) == (1, 88),
            "un comm contenant espaces et parenthèses ne décale pas les champs")

    # --- une bande en bon état ----------------------------------------------
    # ⚠️ Les `pw-<nœud>` sont les boucles de CONTRÔLE de pipewire-jack : elles
    # sont en SCHED_OTHER même quand tout va bien (constaté sur les deux vraies
    # bandes, chemin audio en FF 83). Les compter allumait une alerte permanente
    # — le premier jet de ce relevé le faisait, et le vrai système l'a démenti.
    ok = os.path.join(tmp, "proc-ok")
    faux_proc(ok, 100, {"data-loop.0": 1, "data-loop.1": 1,
                        "pw-douze-fx": 0, "JUCE Timer": 0})
    sans, total = threads_audio_sans_rt(100, racine=ok)
    verifie((sans, total) == ([], 2),
            "deux data-loops en FIFO : rien à signaler")
    verifie(total == 2,
            "les boucles de contrôle pw-* ne sont PAS comptées (alerte permanente sinon)")
    verifie("JUCE Timer" not in sans,
            "les threads NON audio sont ignorés")

    # --- SCHED_RR compte aussi ----------------------------------------------
    rr = os.path.join(tmp, "proc-rr")
    faux_proc(rr, 200, {"data-loop.0": 2})
    verifie(threads_audio_sans_rt(200, racine=rr) == ([], 1),
            "SCHED_RR est du temps réel aussi (c'est ce qu'accorde RTKit)")

    # --- la panne du 20/08 ---------------------------------------------------
    ko = os.path.join(tmp, "proc-ko")
    faux_proc(ko, 300, {"data-loop.0": 0, "data-loop.1": 0, "wine-stdio": 0})
    sans, total = threads_audio_sans_rt(300, racine=ko)
    verifie((sans, total) == (["data-loop.0", "data-loop.1"], 2),
            "data-loops en SCHED_OTHER : les deux sont nommés")

    # --- moteur qui démarre encore -------------------------------------------
    vide = os.path.join(tmp, "proc-vide")
    faux_proc(vide, 400, {"douze_fx": 0, "pw-douze-fx": 0, "wine-stdio": 0})
    verifie(threads_audio_sans_rt(400, racine=vide) == ([], 0),
            "aucun thread audio trouvé : on ne conclut rien plutôt qu'alarmer")

    verifie(threads_audio_sans_rt(999, racine=vide) == ([], 0),
            "process disparu : pas d'exception, pas d'alerte")


def test_refus_transmis(tmp):
    """Un moteur qui dit NON n'est pas un moteur absent.

    `urllib.error.HTTPError` dérive de `URLError` : le refus argumenté du moteur
    (« aucun affichage », 409) tombait dans le même filet que « personne au bout
    du fil », et la GUI affichait « bande injoignable » pour une bande qui allait
    parfaitement bien. Le diagnostic devenait impossible à lire.
    """
    print("[test] refus du moteur transmis tel quel")
    import douzefx
    import http.server, threading

    douzefx.LOG_DIR = tmp

    class Faux(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            corps = b'{"ok": false, "error": "aucun affichage"}'
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        def do_GET(self):
            self.do_POST()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Faux)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cfg = {"id": "r", "name": "R", "rack": "", "source": {}, "dest": {}}
        s = douzefx.Strip(cfg, 0)
        s.port = srv.server_address[1]

        out = s.api("/editor", {"index": 0}, timeout=5)
        verifie(isinstance(out, dict), f"un refus revient comme un objet, pas None : {out!r}")
        verifie(out.get("error") == "aucun affichage",
                f"et il porte la RAISON du moteur : {out!r}")

        # Corollaire : une bande qui refuse est vivante. C'était déjà vrai, mais
        # ça ne se voyait pas — elle passait pour morte.
        verifie(s.alive(), "une bande qui refuse reste comptée comme vivante")
    finally:
        srv.shutdown()
        srv.server_close()


class FauxProc:
    """Un process dont on décide la mort. `poll()` : None = vivant."""

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code

    @property
    def returncode(self):
        return self.code

    def terminate(self):
        self.code = -15

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


def test_veille_pipewire(tmp):
    print("[test] veille : une bande dont le SON meurt sans que le process meure")
    import time

    import douzefx

    douzefx.LOG_DIR = tmp
    cfg = {"id": "v", "name": "V", "rack": "",
           "source": {}, "dest": {"kind": "virtualmic", "name": "V"}}

    def bande():
        s = douzefx.Strip(cfg, 96)
        s.proc = FauxProc()                     # lancée par NOUS (sinon pas surveillée)
        s.vnodes = {"mic": FauxProc()}
        s._stop_virtual_nodes = lambda: None    # pas de pkill dans un test
        s._pipewire_pret = lambda: True
        s.api = lambda *a, **k: None
        s.demarrages = []
        def start():
            s.demarrages.append(1)
            s.proc = FauxProc()
            s.vnodes = {"mic": FauxProc()}
            return True, "démarrée"
        s.start = start
        return s

    # 1) Tout va bien : la veille ne doit RIEN faire. Une veille qui relance à
    #    tort est pire que pas de veille.
    s = bande()
    s.audio_vu = True
    s.sante_t = time.time()
    verifie(s.supervise() is None and not s.demarrages,
            "bande saine : ni relance ni message")

    # 2) LA PANNE DU 18/08 : PipeWire redémarre, le `pw-cli` qui tenait le nœud
    #    meurt, le nœud disparaît — et le moteur, lui, reste vivant. Rien ne le
    #    voyait : la bande se disait « en marche », Discord n'avait plus de micro.
    s = bande()
    s.audio_vu = True
    s.sante_t = time.time()
    s.vnodes["mic"].code = 0                    # le pw-cli est mort (zombie récolté)
    msg = s.supervise()
    verifie(len(s.demarrages) == 1, "nœud virtuel disparu : la bande est relancée")
    verifie("nœud virtuel" in (msg or ""), f"et la raison est nommée : {msg!r}")
    verifie(s.snapshot().get("notice", "").startswith("relancée"),
            "la GUI reçoit un avis (une relance silencieuse ne s'explique pas)")

    # 3) Le serveur n'est pas encore revenu : on ne tente RIEN. Sans ce garde-fou,
    #    les trois relances du budget se consommaient pendant les deux secondes où
    #    PipeWire redémarre, et la bande était condamnée pour une panne déjà finie.
    s = bande()
    s.audio_vu = True
    s.sante_t = time.time()
    s.vnodes["mic"].code = 0
    s._pipewire_pret = lambda: False
    verifie(s.supervise() is None and not s.demarrages,
            "PipeWire absent : aucune tentative")
    verifie(not s.restarts, "et le budget de relances est intact (on repassera)")

    # 4) L'autre bout de la MÊME panne : pas de nœud virtuel (SSL → SSL), donc
    #    rien ne disparaît — mais le client audio du moteur est mort et
    #    `sampleRate` retombe à 0. Seul symptôme disponible.
    s = bande()
    s.vnodes = {}
    s.api = lambda *a, **k: {"stages": [], "sampleRate": 0.0}
    s.audio_vu = True                            # on l'a VUE jouer
    s.audio_ko_t = time.time() - 30              # muette depuis 30 s
    msg = s.supervise()
    verifie(len(s.demarrages) == 1, "plus de client audio : la bande est relancée")
    verifie("client audio" in (msg or ""), f"et la raison est nommée : {msg!r}")

    # 5) Une bande qui DÉMARRE annonce elle aussi sampleRate 0. La relancer
    #    l'empêcherait de jamais finir de démarrer.
    s = bande()
    s.vnodes = {}
    s.api = lambda *a, **k: {"stages": [], "sampleRate": 0.0}
    verifie(s.supervise() is None and not s.demarrages,
            "jamais vue jouer : c'est un démarrage, pas une panne")

    # 6) Budget : une panne qui revient sans cesse doit finir par s'arrêter et le
    #    DIRE, plutôt que de relancer la bande indéfiniment.
    s = bande()
    s.audio_vu = True
    s.sante_t = time.time()
    for _ in range(douzefx.Strip.RESTART_MAX + 1):
        s.sante_t = time.time()
        s.vnodes["mic"].code = 0
        dernier = s.supervise()
    verifie(len(s.demarrages) == douzefx.Strip.RESTART_MAX,
            f"au plus {douzefx.Strip.RESTART_MAX} relances dans la fenêtre")
    verifie("arrêtée après" in (dernier or ""), f"puis on renonce en le disant : {dernier!r}")
    verifie(s.snapshot().get("problem") == s.give_up,
            "et la GUI l'affiche comme un problème, pas comme un avis")

    # 7) Un arrêt VOULU efface l'ardoise ; une fermeture interne à la relance,
    #    non — sinon le budget se remettrait à zéro à chaque tour et ne
    #    plafonnerait jamais rien.
    s = bande()
    s.restarts = [time.time()]
    s._teardown = lambda: None
    s.stop()
    verifie(s.restarts == [] and s.give_up is None,
            "arrêt manuel : budget et renoncement remis à zéro")


def test_horloge_relance(tmp):
    print("[test] horloge du graphe : relance des bandes en marche")
    import douzefx

    douzefx.CONFIG_DIR = tmp
    douzefx.STRIPS_PATH = os.path.join(tmp, "horloge-strips.json")
    douzefx.LOG_DIR = tmp
    with open(douzefx.STRIPS_PATH, "w") as f:
        json.dump({"strips": [{"id": "h", "name": "H", "rack": "",
                               "source": {}, "dest": {}}]}, f)

    sup = douzefx.Supervisor()
    sup.GRAPH_SETTLE = 0.1          # rien à attendre : PipeWire est simulé
    s = sup.strips["h"]

    # PipeWire tient dans deux variables : ce qu'on lui écrit, ce qui tourne.
    vrai = (douzefx.ecrire_horloge, douzefx._clock_effectif, douzefx.graph_settings)
    horloge = {"v": (64, 44100)}
    ecrits = []

    def ecrire(quantum=None, rate=None):
        ecrits.append((quantum, rate))
        q, r = horloge["v"]
        horloge["v"] = (quantum or q, rate or r)

    douzefx.ecrire_horloge = ecrire
    douzefx._clock_effectif = lambda vals=None: horloge["v"]
    douzefx.graph_settings = lambda: {"quantum": horloge["v"][0],
                                      "rate": horloge["v"][1]}
    gestes = []
    s.alive = lambda: True
    s.stop = lambda: (gestes.append("stop"), (True, "arrêtée"))[1]
    s.start = lambda: (gestes.append("start"), (True, "démarrée"))[1]

    try:
        r = sup.set_graph(quantum=256)
        verifie(ecrits == [(256, None)], "le réglage demandé est bien écrit")
        verifie(gestes == ["stop", "start"],
                "une bande en marche est arrêtée PUIS redémarrée "
                "(un changement de bloc à chaud rend Clear muet sans rien dire)")
        verifie(r.get("restarted") == ["h"] and not r.get("failed"),
                "et le bilan la nomme, pour que la GUI puisse l'annoncer")
        verifie(r.get("quantum") == 256,
                "la réponse porte AUSSI l'état de l'horloge (la GUI la réaffiche avec)")

        gestes[:] = []
        r = sup.set_graph(quantum=256)
        verifie(not gestes and r.get("restarted") == [],
                "même valeur redemandée : personne n'est coupé pour rien")

        gestes[:] = []
        s.alive = lambda: False
        r = sup.set_graph(quantum=512)
        verifie(not gestes and r.get("restarted") == [],
                "une bande à l'arrêt n'est pas démarrée par un changement d'horloge")

        gestes[:] = []
        s.alive = lambda: True
        s.start = lambda: (False, "pas de réponse de la bande")
        r = sup.set_graph(quantum=1024)
        verifie(r.get("restarted") == []
                and r.get("failed") == ["h : pas de réponse de la bande"],
                "une relance ratée REMONTE — une bande muette ne se voit pas à l'écran")

        s.start = lambda: (True, "démarrée")
        sup.BUSY_WAIT = 0.05
        sup.lock.acquire()
        try:
            r = sup.set_graph(quantum=2048)
        finally:
            sup.lock.release()
        verifie(r.get("failed") and "occupé" in r["failed"][0],
                "verrou pris : le réglage passe, les bandes non — et on le dit")
    finally:
        douzefx.ecrire_horloge, douzefx._clock_effectif, douzefx.graph_settings = vrai


def test_garde_resync(tmp):
    print("[test] garde resync : la sortie SSL en boucle est recalée")
    import douzefx

    racine = os.path.join(tmp, "asound")
    for num, ident in ((0, "S12"), (1, "D3V")):
        os.makedirs(os.path.join(racine, f"card{num}"), exist_ok=True)
        with open(os.path.join(racine, f"card{num}", "id"), "w") as f:
            f.write(ident + "\n")

    t = {"v": 0.0}
    soins = []
    g = douzefx.GardeResync(lambda: soins.append(t["v"]), racine=racine,
                            horloge=lambda: t["v"])
    # La vraie ligne du 07/10/2026, telle que `journalctl -o cat` la rend.
    vraie = ("spa.alsa: hw:0,0p: follower avail:10 delay:10 target:512 "
             "thr:512, resync (118 suppressed)")

    def a(dt, texte=vraie):
        t["v"] += dt
        return g.ligne(texte)

    verifie(not a(0) and not a(2), "deux lignes ne suffisent pas")
    verifie(a(2) and len(soins) == 1,
            "trois lignes à 2 s d'écart (la cadence de PipeWire) : on soigne")

    verifie(not a(2) and not a(2) and not a(2) and len(soins) == 1,
            "pendant le répit, on regarde si le soin a pris sans réinsister")

    t["v"] += douzefx.GardeResync.REPIT
    verifie(not a(2) and not a(2) and a(2) and len(soins) == 2,
            "la boucle a survécu au répit : second soin")

    g2 = douzefx.GardeResync(lambda: soins.append("x"), racine=racine,
                             horloge=lambda: t["v"])
    g, avant = g2, len(soins)
    verifie(not a(0) and not a(10) and not a(10) and len(soins) == avant,
            "des resync isolés (démarrage d'un flux) ne font pas une boucle")
    autre = vraie.replace("hw:0,0p", "hw:1,0p")
    verifie(not a(0, autre) and not a(2, autre) and not a(2, autre)
            and len(soins) == avant, "une autre carte que la SSL : pas notre affaire")
    verifie(not a(0, "spa.alsa: hw:0,0c: follower resync") and
            not a(2, "pw.node: quelque chose d'autre"),
            "seule la LECTURE (…p:) en follower compte")

    g3 = douzefx.GardeResync(lambda: soins.append("y"), racine=racine,
                             horloge=lambda: t["v"])
    g, avant = g3, len(soins)
    for _ in range(douzefx.GardeResync.MAX_SOINS + 1):
        a(2); a(2); a(2)
        t["v"] += douzefx.GardeResync.REPIT
    verifie(len(soins) - avant == douzefx.GardeResync.MAX_SOINS and g.abandon,
            "un soin qui ne prend pas : on s'arrête et on le dit, pas de "
            "relances en boucle des bandes")

    def boum():
        raise RuntimeError("bande récalcitrante")
    g4 = douzefx.GardeResync(boum, racine=racine, horloge=lambda: t["v"])
    g = g4
    a(2); a(2)
    try:
        a(2)
    except RuntimeError:
        pass
    verifie(g4.repos_jusqua > t["v"], "même un soin raté pose le répit")


def test_garde_capture_morte(tmp):
    print("[test] garde capture : une appli qui ne lit plus le micro est signalée")
    import douzefx

    douzefx.LOG_DIR = tmp
    t = {"v": 0.0}
    alertes = []
    g = douzefx.GardeCaptureMorte(horloge=lambda: t["v"],
                                  notifier=lambda *a: alertes.append(a))
    # La vraie ligne du 04/11/2026, telle que `journalctl -o cat` la rend.
    vraie = ("mod.protocol-pulse: 0x5eb8d551a220: [vesktop] overrun recover "
             "read:12919536 avail:6026512 max:4194304 skip:6024748")

    def a(dt, texte=vraie):
        t["v"] += dt
        return g.ligne(texte)

    verifie(not a(0), "un seul débordement : peut-être un hoquet, rien")
    verifie(a(95) and len(alertes) == 1 and "vesktop" in alertes[0][0],
            "un second ~90 s plus tard (la cadence vue) : alerte nommant l'appli")
    verifie(not a(95) and not a(95) and len(alertes) == 1,
            "une seule alerte par flux, pas une toutes les 90 s")
    autre = vraie.replace("0x5eb8d551a220", "0x5f278f8b5b30")
    verifie(not a(0, autre) and a(90, autre) and len(alertes) == 2,
            "un NOUVEAU flux bloqué (appli relancée, retombée) : nouvelle alerte")
    trois = vraie.replace("0x5eb8d551a220", "0x1")
    verifie(not a(0, trois) and not a(douzefx.GardeCaptureMorte.FENETRE + 1, trois),
            "deux hoquets très espacés ne font pas une panne")
    verifie(not a(1, "mod.protocol-pulse: 0x2: [vesktop] underrun") and
            not a(1, "spa.alsa: hw:0,0p: follower resync"),
            "seul l'overrun (flux d'enregistrement) compte")
    instantanes = sorted(f for f in os.listdir(tmp) if f.startswith("panne-capture-"))
    verifie(len(instantanes) == 2 and instantanes[0] != instantanes[1],
            "chaque alerte écrit un instantané (une fois par flux)")
    texte = open(os.path.join(tmp, instantanes[0]), encoding="utf-8").read()
    verifie("== pactl list source-outputs ==" in texte and "vesktop" in texte,
            "l'instantané nomme l'appli et contient les sections attendues")
    for i in range(douzefx.GardeCaptureMorte.INSTANTANES + 3):
        douzefx.GardeCaptureMorte(horloge=lambda: 0.0,
                                  notifier=lambda *a: None).instantane("vesktop", str(i))
    restants = [f for f in os.listdir(tmp) if f.startswith("panne-capture-")]
    verifie(len(restants) == douzefx.GardeCaptureMorte.INSTANTANES,
            "rotation : pas plus d'instantanés que le plafond")


def test_guerir_resync(tmp):
    print("[test] recalage : aller-retour d'horloge, UNE relance des bandes")
    import douzefx

    douzefx.CONFIG_DIR = tmp
    douzefx.STRIPS_PATH = os.path.join(tmp, "resync-strips.json")
    douzefx.LOG_DIR = tmp
    with open(douzefx.STRIPS_PATH, "w") as f:
        json.dump({"strips": [{"id": "m", "name": "M", "rack": "",
                               "source": {}, "dest": {}}]}, f)
    sup = douzefx.Supervisor()
    sup.GRAPH_SETTLE = 0.05
    sup.DETOUR_TENU = 0
    s = sup.strips["m"]

    vrai = (douzefx.ecrire_horloge, douzefx._clock_vals)
    meta = {"clock.quantum": "512", "clock.rate": "44100",
            "clock.force-quantum": "0", "clock.max-quantum": "2048"}
    ecrits = []

    def ecrire(quantum=None, rate=None):
        ecrits.append(quantum)
        meta["clock.force-quantum"] = str(quantum)

    douzefx.ecrire_horloge = ecrire
    douzefx._clock_vals = lambda: dict(meta)
    gestes = []
    s.alive = lambda: True
    s.stop = lambda: (gestes.append("stop"), (True, ""))[1]
    s.start = lambda: (gestes.append("start"), (True, ""))[1]
    try:
        r = sup.guerir_resync()
        verifie(ecrits == [1024, 0],
                "détour par le double PUIS retour au réglage d'avant (rien de forcé)")
        verifie(gestes == ["stop", "start"] and r["restarted"] == ["m"] and r["ok"],
                "les bandes en marche sont relancées UNE fois, à la fin")

        ecrits[:] = []
        meta["clock.force-quantum"] = "2048"
        sup.guerir_resync()
        verifie(ecrits == [1024, 2048],
                "au plafond, le détour descend — et le forçage de Tony revient tel quel")
    finally:
        douzefx.ecrire_horloge, douzefx._clock_vals = vrai


def test_readoption():
    print("[test] réadoption des applications sur un nœud recréé")
    import douzefx

    verifie(douzefx._apparier([1, 2], [3, 4]) == [(1, 3), (2, 4)], "stéréo → stéréo")
    verifie(douzefx._apparier([1], [3, 4]) == [(1, 3), (1, 4)],
            "un micro MONO se dédouble (sinon un canal reste muet)")

    # Graphe VIVANT : `pw-link` y ajoute et retire vraiment des liens. Un faux
    # graphe figé ne pourrait pas prouver que la vérification converge — il
    # rapporterait un lien en trop même quand tout s'est bien passé.
    appels = []
    graphe = _graphe_factice()
    prochain = [1000]

    def faux_pw_link(*a):
        appels.append(a)
        if a[0] == "-d":
            sortie, entree = int(a[1]), int(a[2])
            for o in list(graphe):
                i = o.get("info") or {}
                if (str(o.get("type", "")).endswith("Link")
                        and i.get("output-port-id") == sortie
                        and i.get("input-port-id") == entree):
                    graphe.remove(o)
            return True
        sortie, entree = int(a[0]), int(a[1])
        noeud_de = {p["id"]: (p.get("info") or {})["props"]["node.id"]
                    for p in graphe if str(p.get("type", "")).endswith("Port")}
        prochain[0] += 1
        graphe.append({"id": prochain[0], "type": "PipeWire:Interface:Link",
                       "info": {"output-node-id": noeud_de[sortie],
                                "output-port-id": sortie,
                                "input-node-id": noeud_de[entree],
                                "input-port-id": entree}})
        return True

    douzefx._pw_objects = lambda: graphe
    douzefx._pw_link = faux_pw_link

    verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False) == 1,
            "une application rebranchée")

    branches = [a for a in appels if a[0] != "-d"]
    debranches = [a for a in appels if a[0] == "-d"]
    verifie(branches == [("210", "110"), ("211", "111")],
            f"branché canal par canal sur le puits : {branches}")
    verifie(debranches == [("-d", "210", "310"), ("-d", "211", "311")],
            f"ancien lien coupé par IDENTIFIANT de port : {debranches}")
    # Le piège du 17/08 : couper par NOM aurait emporté le flux de l'autre appli,
    # qui partage les mêmes noms de ports.
    verifie(all("410" not in a and "902" not in a for a in appels),
            "l'application qui ne visait pas la bande n'est pas touchée")
    # L'ordre se lit dans la liste COMBINÉE : comparer des index de deux listes
    # séparées ne dit rien de la chronologie réelle.
    verifie(appels.index(("210", "110")) < appels.index(("-d", "210", "310")),
            "on branche AVANT de débrancher (jamais de trou sur un micro)")

    # LE point qui ferme la piste du « son doublé » : à l'arrivée, le flux ne doit
    # avoir QU'UNE source. Brancher-puis-débrancher ouvre une fenêtre à deux
    # sources ; si elle ne se refermait pas, l'application recevrait +6 dB et du
    # filtrage en peigne — une voix qui sature sans cause visible.
    def sources_du_flux():
        return [l["info"]["output-node-id"] for l in graphe
                if str(l.get("type", "")).endswith("Link")
                and l["info"]["output-node-id"] == 200] and [
            l["info"]["input-node-id"] for l in graphe
            if str(l.get("type", "")).endswith("Link")
            and l["info"]["output-node-id"] == 200]

    dest = sorted(set(sources_du_flux()))
    verifie(dest == [100],
            f"à l'arrivée le flux ne va QUE vers la bande ({dest}) — pas de son doublé")

    # Et le sink par défaut ne doit plus rien recevoir de CE flux.
    verifie(not douzefx._liens_indesirables(200, 100, "output-node-id", "input-node-id"),
            "aucun lien en trop ne subsiste")

    # Déjà bien branchée : ne rien faire du tout.
    appels.clear()
    dejala = graphe + [dict(id=903, type="PipeWire:Interface:Link",
                            info={"output-node-id": 200, "output-port-id": 210,
                                  "input-node-id": 100, "input-port-id": 110})]
    douzefx._pw_objects = lambda: dejala
    verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False) == 0
            and not appels, "une application déjà branchée est laissée tranquille")

    # Le garde-fou lui-même : si `pw-link -d` ne fait RIEN (droits, course,
    # PipeWire qui refuse), l'ancien lien survit et l'application se retrouve avec
    # deux sources pour de bon. On vérifie que la fonction s'en aperçoit, qu'elle
    # insiste, et surtout qu'elle ne boucle pas à l'infini dessus.
    graphe2 = _graphe_factice()
    essais = []

    def pw_link_sourd(*a):
        essais.append(a)
        return True                       # ment : dit oui et ne change rien

    douzefx._pw_objects = lambda: graphe2
    douzefx._pw_link = pw_link_sourd
    verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False) == 1,
            "débranchement qui échoue : la bande est quand même rebranchée")
    coupes = [a for a in essais if a[0] == "-d"]
    verifie(len(coupes) > 2, f"il a INSISTÉ sur le débranchement ({len(coupes)} tentatives)")
    verifie(len(coupes) < 20, "mais il a renoncé au lieu de boucler sans fin")
    verifie(douzefx._liens_indesirables(200, 100, "output-node-id", "input-node-id"),
            "et le lien en trop est bien détecté (c'est ce qui déclenche l'alerte)")

    # Les FRÈRES (28/09/2026) : Vesktop ouvre deux flux de lecture identiques,
    # l'un vise la bande, l'autre n'a aucune cible et retombe sur le défaut.
    noeud = lambda i, nom, cls, **kw: dict(
        id=i, type="PipeWire:Interface:Node",
        info={"props": dict(**{"node.name": nom, "media.class": cls}, **kw)})
    port = lambda i, nid, sens, num: dict(
        id=i, type="PipeWire:Interface:Port",
        info={"props": {"node.id": nid, "port.direction": sens, "port.id": num}})
    lien = lambda i, on, op, inn, ip: dict(
        id=i, type="PipeWire:Interface:Link",
        info={"output-node-id": on, "output-port-id": op,
              "input-node-id": inn, "input-port-id": ip})
    app = {"application.name": "vesktop"}
    freres = [
        noeud(100, "douze_fx_in_test", "Audio/Sink", **{"object.serial": 500}),
        port(110, 100, "in", 0), port(111, 100, "in", 1),
        noeud(300, "ssl12.pb12", "Audio/Sink"),
        port(310, 300, "in", 0), port(311, 300, "in", 1),
        # le flux qui vise la bande, déjà branché
        noeud(200, "vesktop", "Stream/Output/Audio",
              **app, **{"target.object": "douze_fx_in_test"}),
        port(210, 200, "out", 0), port(211, 200, "out", 1),
        lien(900, 200, 210, 100, 110), lien(901, 200, 211, 100, 111),
        # son frère SANS cible, retombé sur pb12
        noeud(250, "vesktop", "Stream/Output/Audio", **app),
        port(260, 250, "out", 0), port(261, 250, "out", 1),
        lien(902, 250, 260, 300, 310), lien(903, 250, 261, 300, 311),
        # un frère pointé AILLEURS exprès
        noeud(270, "vesktop", "Stream/Output/Audio",
              **app, **{"target.object": "ssl12.pb12"}),
        port(280, 270, "out", 0),
        lien(904, 270, 280, 300, 310),
        # une autre appli sans cible, dont AUCUN flux ne vise la bande
        noeud(400, "firefox", "Stream/Output/Audio", **{"application.name": "Firefox"}),
        port(410, 400, "out", 0),
        lien(905, 400, 410, 300, 310),
    ]
    # Depuis le 04/11/2026 le frère est confié à WirePlumber (cible en
    # métadonnée, retenue pour les flux suivants), JAMAIS rebranché à la main :
    # refaire ses liens pendant que Vesktop ouvrait ses flux bloquait sa capture.
    appels.clear()
    vises = []
    douzefx._pw_objects = lambda: freres
    douzefx._pw_link = lambda *a: appels.append(a) or True
    viser_avant = douzefx._viser
    douzefx._viser = lambda flux, serial: vises.append((flux, serial)) or True
    try:
        verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False, objs=freres) == 1,
                "le frère sans cible est rallié (et lui seul)")
        verifie(vises == [(250, "500")],
                f"confié à WirePlumber vers le serial de la bande : {vises}")
        verifie(not appels, f"et AUCUN lien refait à la main : {appels}")

        # Un frère tout juste né (absent de la ronde précédente) n'est pas
        # touché : on le laisse s'installer.
        vises.clear()
        verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False, objs=freres,
                                        deja_vus=set()) == 0 and not vises,
                "frère tout juste né : on attend la ronde suivante")
        frere = next(o for o in freres if o["id"] == 250)
        frere["info"]["props"]["object.serial"] = 777
        verifie(douzefx.readopt_streams("douze_fx_in_test", mic=False, objs=freres,
                                        deja_vus={"777"}) == 1 and vises == [(250, "500")],
                "déjà vu à la ronde d'avant : rallié")
    finally:
        douzefx._viser = viser_avant
    verifie(all(a[0] != 270 for a in vises),
            "un flux pointé AILLEURS exprès n'est pas touché, même frère")
    verifie(all(a[0] != 400 for a in vises),
            "une appli dont aucun flux ne vise la bande n'est pas touchée")

    # Côté micro : on SIGNALE, on ne détourne pas (cf. capteurs_paralleles).
    micro = [
        noeud(100, "douze_fx_test", "Audio/Source/Virtual", **{"object.serial": 500}),
        port(120, 100, "out", 0),
        noeud(600, "carte", "Audio/Source"), port(620, 600, "out", 0),
        noeud(200, "vesktop", "Stream/Input/Audio",
              **app, **{"target.object": "douze_fx_test"}),
        port(220, 200, "in", 0), lien(906, 100, 120, 200, 220),
        noeud(250, "vesktop", "Stream/Input/Audio", **app),
        port(270, 250, "in", 0), lien(907, 600, 620, 250, 270),
    ]
    appels.clear()
    verifie(douzefx.readopt_streams("douze_fx_test", mic=True, objs=micro) == 0
            and not appels, "côté micro, le frère sans cible n'est PAS détourné")

    # Nœud absent du graphe : on renonce sans rien casser (après la fenêtre
    # d'attente — en vrai le nœud vient d'être confirmé présent par `_wait_node`,
    # donc la première passe suffit).
    douzefx._pw_objects = lambda: []
    verifie(douzefx.readopt_streams("inexistant", mic=False) == 0,
            "nœud absent → aucun effet")


def test_horloge_carte(tmp):
    print("[test] horloge : la carte tourne-t-elle à la fréquence crue ?")
    from douzefx import vitesse_hote, horloge_divergente

    racine = os.path.join(tmp, "asound")
    def carte(n, ident, rate=None, sens="pcm0p"):
        d = os.path.join(racine, f"card{n}")
        os.makedirs(os.path.join(d, sens, "sub0"), exist_ok=True)
        with open(os.path.join(d, "id"), "w") as f:
            f.write(ident + "\n")
        with open(os.path.join(d, sens, "sub0", "hw_params"), "w") as f:
            f.write("closed\n" if rate is None else
                    f"access: MMAP_INTERLEAVED\nformat: S32_LE\nrate: {rate} ({rate}/1)\n")

    verifie(vitesse_hote(racine) is None, "pas de /proc/asound → None")
    carte(0, "Generic", 48000)
    carte(3, "S12", None)
    verifie(vitesse_hote(racine) is None,
            "flux de la SSL fermé → None (et l'autre carte n'est pas prise pour elle)")
    carte(3, "S12", 44100, sens="pcm0c")
    verifie(vitesse_hote(racine) == 44100, "lue sur la capture si la lecture est fermée")

    # Le cas du 28/09/2026, tel que la carte l'a renvoyé.
    verifie(horloge_divergente([48000, 48000, 44100, 192000], 44100) == (48000, 44100),
            "carte à 48000 crue à 44100 → signalé")
    verifie(horloge_divergente([44100, 48000, 44100, 192000], 44100) is None,
            "bloc de la capture de référence → rien à signaler")
    verifie(horloge_divergente(None, 44100) is None
            and horloge_divergente([48000], None) is None,
            "horloge pas encore lue, ou flux fermé → aucune alerte")


def test_scan_amorcage(tmp):
    print("[test] scan : amorçage du catalogue")
    import douzefx

    cache = os.path.join(tmp, "plugins.xml")
    amorce = os.path.join(tmp, "delestor.xml")
    # Entrées RÉALISTES : une entrée de `KnownPluginList` porte toujours son
    # `format`. On glisse un LADSPA et une entrée sans format, qui doivent
    # disparaître : le moteur ne sait charger ni l'un ni l'autre, et les
    # proposer reviendrait à offrir des plugins voués à l'échec.
    with open(amorce, "w") as f:
        f.write('<?xml version="1.0"?><KNOWNPLUGINS>'
                '<PLUGIN name="A" format="VST3" file="/x/a.vst3"/>'
                '<PLUGIN name="B" format="VST3" file="/x/b.vst3"/>'
                '<PLUGIN name="Vieux" format="LADSPA" file="/x/c.so"/>'
                '<PLUGIN name="Inconnu" file="/x/d.bin"/>'
                '</KNOWNPLUGINS>')

    douzefx.CACHE_PATH, douzefx.DELESTOR_CACHE = cache, amorce
    s = douzefx.Scanner()

    racine, connus = s._load_cache()
    verifie(len(racine.findall("PLUGIN")) == 2,
            "le cache de Delestor sert d'amorce (sinon on rescannerait tout le parc)")
    noms = sorted(p.get("name") for p in racine.findall("PLUGIN"))
    verifie(noms == ["A", "B"],
            f"les formats non hébergeables sont élagués (LADSPA, format absent) : {noms}")
    verifie(connus == {"/x/a.vst3", "/x/b.vst3"}, "les fichiers connus sont indexés")
    verifie(s._count_known() == 2, "le compteur affiché n'est pas à zéro avant le 1er scan")

    s._write_cache(racine)
    verifie(os.path.exists(cache), "écriture du cache")
    racine2, _ = s._load_cache()
    verifie(len(racine2.findall("PLUGIN")) == 2, "relecture fidèle")

    st = s.status()
    verifie(st["running"] is False and st["total"] == 0, "état initial au repos")
    ok, msg = s.skip()
    verifie(ok, f"« passer » est sans danger même sans scan en cours ({msg})")


def test_enumeration_plugins():
    print("[test] scan : énumération des fichiers")
    import douzefx
    fichiers = douzefx._plugin_files()
    verifie(all(f.endswith(".vst3") for f in fichiers),
            f"que du VST3 ({len(fichiers)} fichiers) — le CLAP n'est pas hébergeable")
    verifie(len(fichiers) == len(set(fichiers)), "aucun doublon")
    verifie(not any("/Contents/" in f for f in fichiers),
            "on ne descend pas DANS les bundles (sinon on trouverait le binaire deux fois)")


def test_modeles():
    """SSL_MODEL : la SSL 18 n'écrit jamais sur l'USB tant qu'elle n'est pas validée."""
    import subprocess
    print("[modèles de cartes]")
    ici = os.path.dirname(os.path.abspath(__file__))

    def sonde(env, code):
        e = {**os.environ, **env}
        for k in ("SSL_MODEL", "SSL_PID", "SSL_ALLOW_UNVALIDATED"):
            if k not in env:
                e.pop(k, None)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, cwd=ici, env=e, timeout=30)
        return r.returncode, (r.stdout + r.stderr)

    code = ("import sslmodel,sslctl;"
            "print(sslmodel.CLE,sslmodel.VALIDE,hex(sslctl.PID),"
            "sslmodel.ECRITURE_AUTORISEE)")
    rc, out = sonde({}, code)
    verifie(out.split() == ["ssl12", "True", "0x24", "True"],
            f"défaut = SSL 12 validée, PID 0x24 ({out.strip()})")
    rc, out = sonde({"SSL_MODEL": "ssl18"}, code)
    verifie(out.split() == ["ssl18", "False", "0x26", "False"],
            f"SSL 18 = PID 0x26, non validée, écriture refusée ({out.strip()})")
    rc, out = sonde({"SSL_MODEL": "ssl18", "SSL_ALLOW_UNVALIDATED": "1"}, code)
    verifie(out.split()[-1] == "True", "SSL_ALLOW_UNVALIDATED=1 lève le refus")
    rc, out = sonde({"SSL_PID": "0x0026"}, code)
    verifie(out.split()[1:2] == ["False"],
            "SSL 12 avec un autre PID forcé : plus validée")
    rc, out = sonde({"SSL_MODEL": "ssl99"}, code)
    verifie(rc != 0 and "inconnu" in out, "modèle inconnu : refus net")
    rc, out = sonde({"SSL_MODEL": "ssl18"},
                    "import sslctl\n"
                    "class Faux:\n"
                    "    def write(*a, **k): raise AssertionError('ECRIT')\n"
                    "d = sslctl.SSL12.__new__(sslctl.SSL12); d.dev = Faux()\n"
                    "d.write(b'x')")
    verifie(rc != 0 and "NON validé" in out and "ECRIT" not in out,
            "SSL12.write refuse avant d'atteindre l'USB")
    rc, out = sonde({"SSL_MODEL": "ssl18"},
                    "import douze,threading,usb.core,time\n"
                    "vus=[]; usb.core.find=lambda *a,**k: vus.append(1)\n"
                    "douze.ensure_pw_links=lambda: True\n"
                    "d=douze.Device(douze.BUS, lambda p: vus.append('b'))\n"
                    "d.start(); time.sleep(0.4); d.fin.set(); time.sleep(0.2)\n"
                    "print(vus, d.present)")
    verifie("['b'] False" in out,
            f"démon SSL 18 : zéro accès USB, bandes démarrées ({out.strip()[-40:]})")
    rc, out = sonde({"SSL_MODEL": "ssl18"},
                    "import douze;print(douze.SSL_ALSA_MOTIF.pattern)")
    verifie("SSL_18" in out, "SSL 18 : le motif du nœud ALSA suit le modèle")


def test_autorise():
    """API du démon : seule la session de l'utilisateur, depuis la GUI, est servie."""
    import subprocess
    print("[API locale : uid, Host, Origin]")
    ici = os.path.dirname(os.path.abspath(__file__))
    code = (
        "import http.client, os, threading, douze\n"
        "from http.server import ThreadingHTTPServer\n"
        "class H(douze.Handler):\n"
        "    def do_GET(self):\n"
        "        if self.autorise():\n"
        "            self.send_response(200); self.send_header('Content-Length', '2')\n"
        "            self.end_headers(); self.wfile.write(b'ok')\n"
        "srv = ThreadingHTTPServer(('127.0.0.1', 0), H)\n"
        "port = srv.server_address[1]\n"
        "douze.PORT = port\n"
        "douze.LOCAL_HOSTS = {f'localhost:{port}', f'127.0.0.1:{port}'}\n"
        "douze.LOCAL_ORIGINS = {f'http://{h}' for h in douze.LOCAL_HOSTS}\n"
        "threading.Thread(target=srv.serve_forever, daemon=True).start()\n"
        "def get(host=None, origin=None):\n"
        "    c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)\n"
        "    c.putrequest('GET', '/', skip_host=True)\n"
        "    c.putheader('Host', host or f'127.0.0.1:{port}')\n"
        "    if origin: c.putheader('Origin', origin)\n"
        "    c.endheaders(); r = c.getresponse(); r.read(); c.close()\n"
        "    return r.status\n"
        "print('normal', get())\n"
        "print('localhost', get(host=f'localhost:{port}'))\n"
        "print('origine_gui', get(origin=f'http://127.0.0.1:{port}'))\n"
        "print('host_etranger', get(host='evil.example'))\n"
        "print('host_sans_port', get(host='127.0.0.1'))\n"
        "print('rebinding', get(host=f'evil.example:{port}'))\n"
        "print('origine_etrangere', get(origin='http://evil.example'))\n"
        "print('origine_autre_port', get(origin='http://127.0.0.1:9'))\n"
        "print('origine_nulle', get(origin='null'))\n"
        "print('socket_inconnue', douze.uid_du_client('127.0.0.1', 1) is None)\n"
        "print('ip_invalide', douze.uid_du_client('pas-une-ip', 1) is None)\n"
        "real = douze.uid_du_client\n"
        "douze.uid_du_client = lambda ip, p: os.getuid() + 1\n"
        "print('autre_uid', get())\n"
        "douze.uid_du_client = lambda ip, p: None\n"
        "print('uid_inconnu', get())\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=ici, timeout=60)
    res = dict(l.split(None, 1) for l in r.stdout.splitlines() if " " in l)
    verifie(r.returncode == 0 and res.get("normal") == "200",
            "requête locale de la GUI acceptée"
            + ("" if res.get("normal") == "200" else f" ({(r.stdout + r.stderr).strip()[-200:]})"))
    verifie(res.get("localhost") == "200", "Host localhost:PORT accepté")
    verifie(res.get("origine_gui") == "200", "Origin de la GUI elle-même acceptée")
    verifie(res.get("host_etranger") == "403" and res.get("rebinding") == "403",
            "Host non local refusé (DNS rebinding)")
    verifie(res.get("host_sans_port") == "403", "Host sans le bon port refusé")
    verifie(res.get("origine_etrangere") == "403" and
            res.get("origine_autre_port") == "403" and
            res.get("origine_nulle") == "403",
            "Origin d'une autre page refusée (POST « simple » d'un site web)")
    verifie(res.get("autre_uid") == "403", "connexion d'un autre utilisateur refusée")
    verifie(res.get("uid_inconnu") == "403", "uid introuvable : refus par défaut")
    verifie(res.get("socket_inconnue") == "True" and res.get("ip_invalide") == "True",
            "uid_du_client : socket inconnue ou IP invalide -> None")


def test_talkback():
    """Gain talkback par sortie : sub 06, contrôle 8, instances 2 à 7 (mesuré sur la carte)."""
    import sslctl
    print("[talkback par sortie]")
    verifie(sslctl.TALKBACK_INST == {"line34": 2, "line4": 3, "hp-a-l": 4, "hp-a-r": 5,
                                      "hp-b-l": 6, "hp-b-r": 7},
            "six côtés, instances 2 à 7")
    # aucun défaut : le côté de HP A trop fort change d'une carte à l'autre
    verifie(sslctl.talkback_msgs({}) == b"" and sslctl.talkback_msgs({"talkback": {}}) == b"",
            "rien de choisi : aucune trame rejouée")
    # la trame de la capture 24 (sub 06, contrôle 8, instance 5), valeur 2^25
    verifie(sslctl.talkback_msgs({"talkback": {"hp-a-r": 0}}).hex() == "ff6b0a060008000500000000028a",
            "HP A droite choisie à 0 dB : une seule trame")
    # « off » = gain 0 (−inf) sur l'instance de la sortie
    verifie(sslctl.talkback_msgs({"talkback": {"line34": "off"}})
            == sslctl.frame(0x6B, bytes([6, 0, 8, 0, 2, 0, 0, 0, 0, 0])),
            "off : Line 3 coupée, rien d'autre")
    verifie(sslctl.talkback_msgs({"talkback": {"inconnue": 0}}) == b"",
            "sortie inconnue ignorée au rejeu")


def test_migration_follow(tmp):
    """Un état d'avant la fusion de la PR #1 garde FOLLOW dans bus_modes."""
    import sslctl
    print("[migration de FOLLOW : bus_modes -> follow]")
    vieux = {"bus_modes": {"hp-a": {"follow": True, "cut": False},
                           "hp-b": {"follow": False}}}
    sslctl.migrer_follow(vieux)
    verifie(vieux["follow"] == {"hp-a": True, "hp-b": False},
            "FOLLOW des casques recopié dans st['follow']")
    verifie(vieux["bus_modes"] == {"hp-a": {"cut": False}},
            "plus de FOLLOW dans bus_modes, CUT conservé, bus vide retiré")
    verifie(sslctl.follow_msgs(vieux) == sslctl.msg_bool(7, sslctl.MASTER_INST["hp-a"], True, sub=0x07)
            + sslctl.msg_bool(7, sslctl.MASTER_INST["hp-b"], False, sub=0x07),
            "follow_msgs rejoue HP A à on et HP B à off")
    deja = {"follow": {"hp-a": False}, "bus_modes": {"hp-a": {"follow": True}}}
    sslctl.migrer_follow(deja)
    verifie(deja["follow"] == {"hp-a": False},
            "un st['follow'] existant l'emporte, jamais écrasé")
    neuf = {"channels": {}}
    verifie(sslctl.migrer_follow(neuf) == {"channels": {}}, "état sans bus_modes intact")
    verifie(sslctl.migrer_follow({"bus_modes": {"hp-a": "x", "hp-b": None}}) ==
            {"bus_modes": {"hp-a": "x", "hp-b": None}}, "état mal formé ignoré, sans plantage")
    ancien = sslctl.STATE_PATH
    sslctl.STATE_PATH = os.path.join(tmp, "migration-state.json")
    try:
        with open(sslctl.STATE_PATH, "w") as f:
            json.dump({"bus_modes": {"hp-a": {"follow": True}}}, f)
        verifie(sslctl.load_state().get("follow") == {"hp-a": True},
                "load_state migre au chargement")
        verifie(json.load(open(sslctl.STATE_PATH))["bus_modes"] == {"hp-a": {"follow": True}},
                "le fichier n'est réécrit qu'à la prochaine sauvegarde")
    finally:
        sslctl.STATE_PATH = ancien


def main():
    import douzefx

    # ⚠️ LES PORTS D'ABORD, avant le moindre `Strip`.
    #
    # Les bandes de test s'appellent « a » et « b », donc index 0 et 1, donc
    # ports 1213 et 1214 — CEUX DES VRAIES BANDES. Et `Strip.alive()` se replie
    # sur « quelqu'un répond-il sur mon port ? » pour ré-adopter une bande
    # survivante : lancée pendant que Douze tourne, la batterie prenait le micro
    # de l'utilisateur pour sa propre bande de test, lui envoyait /quit, et le
    # relançait sous le nom « A » — micro coupé, nœud fantôme dans le graphe.
    # Une batterie de tests dont la promesse est « ne touche à rien » doit tenir
    # cette promesse même quand tout tourne.
    douzefx.PORT_BASE = 1400

    with tempfile.TemporaryDirectory() as tmp:
        test_slug()
        test_nom_depuis_chemin()
        test_rack_hors_ligne(tmp)
        test_rack_borne(tmp)
        test_memoire_ecoute_directe(tmp)
        test_config_bandes(tmp)
        test_vue_partagee(tmp)
        test_bande_figee(tmp)
        test_veille_pipewire(tmp)
        test_capteurs_paralleles()
        test_threads_temps_reel(tmp)
        test_refus_transmis(tmp)
        test_profils(tmp)
        test_horloge_relance(tmp)
        test_garde_resync(tmp)
        test_garde_capture_morte(tmp)
        test_guerir_resync(tmp)
        test_readoption()
        test_horloge_carte(tmp)
        test_scan_amorcage(tmp)
        test_enumeration_plugins()
        test_modeles()
        test_autorise()
        test_talkback()
        test_migration_follow(tmp)

    print(f"\n=== {TOTAL - len(ECHECS)}/{TOTAL} vérification(s) OK", end=" ")
    print("— tout passe ===" if not ECHECS else f"— ÉCHEC ===\n{chr(10).join(ECHECS)}")
    return 1 if ECHECS else 0


if __name__ == "__main__":
    sys.exit(main())
