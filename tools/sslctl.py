#!/usr/bin/env python3
"""Contrôle la SSL 12 sous Linux via son interface USB (31e9:0024).

Implémente le protocole rétro-ingéniéré documenté dans PROTOCOL.md :
messages `ff | opcode | len | payload | checksum`, matrice de gains
(30 × couche + slot, 0 dB = 2²⁵), registres booléens/enums.

Usage (exemples) :
    sslctl.py info
    sslctl.py init                       # handshake observé (capture 02)
    sslctl.py listen --secs 30           # écoute décodée (boutons physiques…)
    sslctl.py master monitor -20         # fader master Monitor à -20 dB
    sslctl.py master hp-a 0
    sslctl.py channel 1 -6 --pan 0       # volume canal Analogue 1 (mix principal)
    sslctl.py dim on / cut off / mono on / invert-l off / alt on / talk on
    sslctl.py 48v 1 on / hpf 3 on / inst 3 on / phase 2 off
    sslctl.py loopback pb12 / loopback none
    sslctl.py user cut dim               # réassigne le bouton CUT de la façade
    sslctl.py altspk on                  # enceintes ALT : sans ça, ALT ne fait rien
    sslctl.py cell 4 8 -10               # accès brut : couche 4, slot 8, -10 dB
    sslctl.py send "ff 01 00 01"         # trame brute (séquences observées !)

Accès non-root : udev/99-douze.rules (MODE/GROUP), sinon sudo.

Autre carte : SSL_MODEL=ssl18 (lecture seule tant que non validée, cf. sslmodel.py).
"""

import argparse
import json
import math
import os
import sys
import time

import usb.core
import usb.util

import sslmodel

VID = 0x31E9
# Modèle choisi par SSL_MODEL (ssl12 par défaut, ssl18 : PID 0x0026 — protocole
# NON validé, donc lecture seule, cf. sslmodel.py et docs/SSL18.md). SSL_PID
# reste accepté pour forcer un PID.
PID = sslmodel.PID_CONTROLE
EP_IN, EP_OUT = 0x81, 0x02

UNITY = 1 << 25          # 0 dB (cf. PROTOCOL.md)
STRIDE = 30              # taille d'une couche de la matrice

# Registres (cf. PROTOCOL.md — « Registres identifiés »)
BOOL_CTRL = {"48v": 1, "hpf": 2, "inst": 3, "invert-l": 4, "mono": 5,
             "dim": 6, "cut": 7, "alt": 8, "talk": 9, "phase": 0x0F}
LED_GROUP = {"cut": 0x0C, "alt": 0x0D, "talk": 0x0E}   # LED pilotées par le host
# Instance des masters (fader ctrl 9, modes sub 07) par bus. HP A / HP B sont
# stéréo sur une seule instance ; Line 3-4, elles, sont deux sorties mono :
# l'instance 2 ne règle que la sortie 3, la 4 est l'instance 3 (« line4 »).
# Établi sur le device le 27/10/2026 (firmware 1.41, vumètres 14/15) :
# FOLLOW et fader master agissent sortie par sortie. SSL 360 n'a été capturé
# que sur l'instance 2 ; « line34 » garde son nom pour ne rien casser.
MASTER_INST = {"monitor": 0, "line34": 2, "line4": 3, "hp-a": 4, "hp-b": 6}
LOOPBACK = {"none": 0, "pb12": 1, "pb34": 2, "pb56": 3, "pb78": 4,
            "monitor": 5, "line34": 6, "hpa": 7, "hpb": 8}
# Fonction USER → valeur sur le fil. Ce n'est **pas** l'ordre du menu de SSL 360
# (DIM, CUT, MONO SUM, ALT, INVERT PHASE LEFT, TALKBACK) : ALT et INVERT PHASE
# LEFT y sont échangés. La capture 23 le disait déjà — six réassignations prises
# dans l'ordre du menu sortent 0, 1, 2, 4, 3, 5 — et un utilisateur l'a confirmé
# à l'oreille le 31/08/2026 : la valeur 3 inverse la phase du canal gauche.
USER_FN = {"dim": 0, "cut": 1, "mono-sum": 2, "invert-l": 3, "alt": 4,
           "talkback": 5, "gui": 6}
# Instances du contrôle 12 = les trois boutons de la façade, de gauche à droite.
# Les défauts d'usine relevés en capture 23 sont justement les fonctions
# homonymes (CUT / ALT / TALKBACK).
USER_BUTTONS = ("cut", "alt", "talk")
USER_DEFAULT = {"cut": "cut", "alt": "alt", "talk": "talkback"}
# Fonction USER → nom du contrôle booléen qu'elle actionne (BOOL_CTRL). Sert à
# savoir QUELLE LED de façade allumer : `LED_GROUP` est indexé par bouton, ce
# qui ne coïncide avec la fonction que dans la configuration d'usine.
USER_FN_CTRL = {"dim": "dim", "cut": "cut", "mono-sum": "mono", "alt": "alt",
                "invert-l": "invert-l", "talkback": "talk"}   # "gui" : rien à allumer
# Slots sources de la matrice (canaux mono Analogue 1-4)
ANALOGUE_SLOT = {1: 8, 2: 9, 3: 10, 4: 11}
# Paires de couches (L, R) par bus — carte complète (PROTOCOL.md)
BUS_LAYERS = {"mix": (0, 1), "line34": (2, 3), "hpa": (4, 5), "hpb": (6, 7)}


# ---------------------------------------------------------------- protocole

def frame(op, payload=b""):
    body = bytes([op, len(payload)]) + payload
    return b"\xff" + body + bytes([sum(body) & 0xFF])


def msg_gain(ctrl, inst, value):
    """sub 06 : set gain u32 (matrice si ctrl=1, DIM LEVEL=3, masters=9…)."""
    p = bytes([0x06, 0]) + ctrl.to_bytes(2, "little") + inst.to_bytes(2, "little") \
        + value.to_bytes(4, "little")
    return frame(0x6B, p)


def msg_bool(ctrl, inst, on, sub=0x04):
    """sub 04 (préampli/monitoring, avec ACK) ou 07 (modes bus, sans ACK)."""
    p = bytes([sub, 0]) + ctrl.to_bytes(2, "little") + inst.to_bytes(2, "little") \
        + bytes([1 if on else 0])
    return frame(0x6B, p)


def msg_get(ctrl, inst):
    """sub 03 : lecture d'un paramètre (réponse IN sub 05 ou 0x0d)."""
    p = bytes([0x03, 0]) + ctrl.to_bytes(2, "little") + inst.to_bytes(2, "little")
    return frame(0x6B, p)


def msg_enum(ctrl, inst, value):
    p = bytes([0x08, 0]) + ctrl.to_bytes(2, "little") + inst.to_bytes(2, "little") \
        + value.to_bytes(2, "little")
    return frame(0x6B, p)


def msg_led(group, on):
    return frame(0x13, bytes([0x01, group, 0x00, 1 if on else 0]))


def altspk_msgs(on):
    """ALT SPK ENABLE — les trois trames de la capture 21, dans leur ordre.

    Sans lui, la fonction ALT ne fait **rien** : le firmware n'a pas de sorties
    à commuter, il n'émet même pas la notification d'appui — donc un bouton de
    façade assigné à ALT reste muet et éteint. Signalé par un utilisateur le
    31/08/2026 ; SSL 360 impose la même condition (capture 21 : l'enable est
    activé avant de pouvoir jouer avec ALT)."""
    return (msg_bool(5, 2, on, sub=0x07)
            + msg_bool(0x20, 2, on, sub=0x07)
            + msg_bool(0x20, 3, on, sub=0x07))


def follow_msgs(st):
    """FOLLOW MIX 1-2 des casques (sub 07, contrôle 7, capture 20) → trames.

    Réémis à CHAQUE restauration, off compris : le device le garde d'un hôte à
    l'autre, et SSL 360 sur un Mac le laisse allumé sur HP A — le casque recopie
    alors le mix Monitor et perd ses propres sends (Discord muet, 24/10/2026).
    HP A est toujours renvoyé (off par défaut, seule instance observée) ; HP B
    seulement si l'état le porte."""
    buses = {"hp-a": False, **st.get("follow", {})}
    return b"".join(msg_bool(7, MASTER_INST[bus], on, sub=0x07)
                    for bus, on in buses.items())


def db_to_val(db):
    """'off'/'-inf' → 0 ; sinon dB → gain linéaire u32 (0 dB = 2²⁵)."""
    if isinstance(db, str) and db.lower() in ("off", "-inf", "inf-", "mute"):
        return 0
    v = round(UNITY * 10 ** (float(db) / 20))
    if not 0 <= v < 1 << 32:
        sys.exit(f"gain hors plage : {db} dB")
    return v


def val_to_db(v):
    return "-inf" if v == 0 else f"{20 * math.log10(v / UNITY):+.1f} dB"


def parse_in_stream(chunks):
    """Réassemble le flux IN (en-tête 31 xx par paquet 64 o) et itère les
    messages (opcode, payload) AU FIL de l'arrivée des paquets — le premier jet
    lisait tout le flux avant de rien produire : `listen` restait muet jusqu'à
    la fin de `--secs`, et un Ctrl-C perdait tout."""
    buf = bytearray()
    for raw in chunks:
        for off in range(0, len(raw), 64):
            c = raw[off:off + 64]
            if len(c) >= 2 and c[0] == 0x31:
                buf += c[2:]
        i = 0
        while i + 4 <= len(buf):
            if buf[i] != 0xFF:
                i += 1
                continue
            op, ln = buf[i + 1], buf[i + 2]
            end = i + 4 + ln
            if end > len(buf):
                break                         # message incomplet : attendre la suite
            payload = bytes(buf[i + 3:end - 1])
            if (op + ln + sum(payload)) & 0xFF == buf[end - 1]:
                yield op, payload
                i = end
            else:
                i += 1
        del buf[:i]


def describe(op, payload):
    """Décrit un message IN en clair quand on sait le faire."""
    if op == 0x6C and len(payload) >= 7 and payload[0] == 0x05:
        ctrl = int.from_bytes(payload[2:4], "little")
        inst = int.from_bytes(payload[4:6], "little")
        state = payload[6]
        name = next((k for k, v in BOOL_CTRL.items() if v == ctrl), f"ctrl {ctrl}")
        return f"état {name} (inst {inst}) = {'ON' if state else 'off'}"
    if op == 0x6C and len(payload) >= 6 and payload[0] == 0x11:
        rates = [int.from_bytes(payload[i:i + 4], "little")
                 for i in range(6, len(payload) - 2, 4)]
        return f"horloge/sample rates : {rates}"
    if op == 0x6C and payload[:1] == b"\x09":
        return "vumètres"
    if op == 0x06 and not payload:
        return "fin de réponse"
    return None


# ------------------------------------------------------- mixer logique (état)
#
# Le device ne stocke ni faders, ni pans, ni mutes, ni solos : SSL 360 les
# compile en cellules de matrice (PROTOCOL.md). sslctl fait pareil, avec un
# état persistant dans ~/.config/sslctl/state.json.

# Un fichier d'état PAR modèle : l'état d'une SSL 12 (matrice 8 sorties) n'a rien à
# faire sur une SSL 18. Pour la SSL 12, le nom historique est conservé.
STATE_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME",
                          os.path.expanduser("~/.config")), "sslctl",
                          "state.json" if sslmodel.CLE == "ssl12"
                          else f"state-{sslmodel.CLE}.json")

# canaux du mixer logique : mono (slot) ou stéréo (slot L, slot R)
CHANNELS = {"1": {"slots": (8,)}, "2": {"slots": (9,)},
            "3": {"slots": (10,)}, "4": {"slots": (11,)},
            "pb12": {"slots": (0, 1)}, "pb34": {"slots": (2, 3)},
            "pb56": {"slots": (4, 5)}, "pb78": {"slots": (6, 7)},
            # ADAT 1-8, PRÉSUMÉ : les 8 slots mono 14–21 que SSL 360 remet à
            # -3 dB au dé-AFL (capture 20). Jamais confirmé avec une source
            # optique branchée ; fermés par défaut, comme les playbacks 3-8.
            **{f"a{i}": {"slots": (13 + i,)} for i in range(1, 9)}}
# défaut = profil par défaut de SSL 360 (capture 20) : analogues et pb12 à
# 0 dB centre dans le mix, les autres playbacks fermés
DEFAULT_CH = {"fader": 0.0, "pan": 0.0, "mute": False, "solo": False}
DEFAULT_OFF = {"pb34", "pb56", "pb78"} | {f"a{i}" for i in range(1, 9)}
SEND_BUSES = ("hpa", "hpb", "line34")   # cibles de `route` (mix = fader)


def default_channel(name):
    c = dict(DEFAULT_CH)
    if name in DEFAULT_OFF:
        c["fader"] = "off"
    return c


def migrer_follow(st):
    """Un état écrit avec FOLLOW dans bus_modes seulement (branche de la PR #1
    avant sa fusion) le retrouve dans st["follow"], la source unique que lit
    follow_msgs : sans cela le casque cesse de suivre au premier redémarrage."""
    modes = st.get("bus_modes")
    if not isinstance(modes, dict):
        return st
    anciens = {bus: m["follow"] for bus, m in modes.items()
               if isinstance(m, dict) and "follow" in m}
    if anciens:
        suivi = st.setdefault("follow", {})
        for bus, on in anciens.items():
            suivi.setdefault(bus, bool(on))
            del modes[bus]["follow"]
        for bus in [b for b, m in modes.items() if not m]:
            del modes[bus]
    return st


def load_state():
    try:
        with open(STATE_PATH) as f:
            return migrer_follow(json.load(f))
    except (OSError, ValueError):
        return {"channels": {k: default_channel(k) for k in CHANNELS},
                "masters": {}, "sends": {}}


def save_state(st):
    # écriture atomique : un crash/écriture concurrente ne doit jamais laisser
    # un JSON tronqué (sinon load_state retombe sur les défauts → état perdu)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_PATH)


def compile_mix(st):
    """État logique → liste de (instance, valeur) pour les couches Mix 1-2."""
    chans = st["channels"]
    any_solo = any(c["solo"] for c in chans.values())
    cells = []
    for name, geo in CHANNELS.items():
        c = chans.get(name, default_channel(name))
        audible = not c["mute"] and (not any_solo or c["solo"])
        fader, pan = c["fader"], float(c["pan"])
        if not audible or fader == "off":
            vL = vR = 0
        elif len(geo["slots"]) == 1:
            # mono : loi à puissance constante, -3 dB au centre (capture 12)
            theta = (pan + 100) / 200 * math.pi / 2
            vL = db_to_val(float(fader) + 20 * math.log10(max(math.cos(theta), 1e-9)))
            vR = db_to_val(float(fader) + 20 * math.log10(max(math.sin(theta), 1e-9)))
        else:
            # stéréo : balance, 0 dB au centre (capture 20) — loi présumée
            att = 20 * math.log10(max(math.cos(abs(pan) / 100 * math.pi / 2), 1e-9))
            vL = db_to_val(float(fader) + (att if pan > 0 else 0))
            vR = db_to_val(float(fader) + (att if pan < 0 else 0))
        if len(geo["slots"]) == 1:
            s = geo["slots"][0]
            cells += [(s, vL), (STRIDE + s, vR)]       # couche 0 L, couche 1 R
        else:
            sL, sR = geo["slots"]
            cells += [(sL, vL), (STRIDE + sR, vR)]
    return cells


def pan_db(n_slots, pan):
    """Atténuation (dB_L, dB_R) d'un pan −100…100, mêmes lois que compile_mix :
    mono = puissance constante, −3 dB au centre (capture 12) ; stéréo =
    balance, 0 dB au centre (loi présumée)."""
    pan = max(-100.0, min(100.0, float(pan)))
    if n_slots == 1:
        theta = (pan + 100) / 200 * math.pi / 2
        return (20 * math.log10(max(math.cos(theta), 1e-9)),
                20 * math.log10(max(math.sin(theta), 1e-9)))
    att = 20 * math.log10(max(math.cos(abs(pan) / 100 * math.pi / 2), 1e-9))
    return (att if pan > 0 else 0.0, att if pan < 0 else 0.0)


def send_cells(ch, bus, level, pan=0.0):
    """Cellules (instance, valeur) d'une route send canal → bus.

    Indépendant du mute/solo du canal (comportement SSL 360 observé :
    le cut n'écrit que les couches mix). Au centre : mono -3 dB de chaque
    côté, stéréo niveau plein (captures 18b et 19). Le pan du send suit les
    lois du mix (pan_db) : SSL 360 en a un par send, jamais capturé actif
    (18b : bouton pan désactivé) — mais la cellule reste « niveau + pan »,
    la règle établie. Sur Line 3-4, deux sorties mono, il choisit la sortie."""
    slots = CHANNELS[ch]["slots"]
    lL, lR = BUS_LAYERS[bus]
    if level == "off":
        vL = vR = 0
    else:
        dL, dR = pan_db(len(slots), pan)
        vL = db_to_val(float(level) + dL)
        vR = db_to_val(float(level) + dR)
    if len(slots) == 1:
        s = slots[0]
        return [(STRIDE * lL + s, vL), (STRIDE * lR + s, vR)]
    sL, sR = slots
    return [(STRIDE * lL + sL, vL), (STRIDE * lR + sR, vR)]


def send_pan(st, ch, bus):
    return st.get("send_pans", {}).get(ch, {}).get(bus, 0.0)


def compile_sends(st):
    cells = []
    for ch, buses in st.get("sends", {}).items():
        for bus, level in buses.items():
            cells += send_cells(ch, bus, level, send_pan(st, ch, bus))
    return cells


def push_mix(st):
    d = SSL12()
    out = b"".join(msg_gain(1, inst, val) for inst, val in compile_mix(st))
    d.write(out)


def mutate_channel(ch, **updates):
    st = load_state()
    st["channels"].setdefault(ch, default_channel(ch)).update(updates)
    save_state(st)
    push_mix(st)
    return st


# ---------------------------------------------------------------- transport

def refuser_ecriture_non_validee():
    """Jamais d'octets inventés vers un firmware dont on n'a rien capturé."""
    if sslmodel.ECRITURE_AUTORISEE:
        return
    sys.exit(f"{sslmodel.NOM} : protocole de contrôle NON validé — écriture refusée.\n"
             "  Toutes les trames de Douze viennent de captures d'une SSL 12.\n"
             "  Lecture seule : `info`, `diag`, `listen --raw`. Pour guider les captures :\n"
             "  docs/SSL18.md. Écrire quand même (à vos risques, avec l'accord de la\n"
             "  personne qui possède la carte) : SSL_ALLOW_UNVALIDATED=1.")


class SSL12:
    def __init__(self):
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            sys.exit(f"SSL Control I/F (31e9:{PID:04x}) introuvable — {sslmodel.NOM} branchée ?")
        # ⚠️ NE PAS appeler `set_configuration()` sans vérifier d'abord.
        #
        # C'est une requête au niveau du PÉRIPHÉRIQUE : elle réussit même quand
        # quelqu'un d'autre tient l'interface, et elle RÉINITIALISE le device. La
        # SSL 12 ayant un hub interne, la ré-énumération emporte aussi l'interface
        # AUDIO — les bandes perdent leur device JACK et s'arrêtent.
        #
        # Vécu le 17/08/2026 : un `sslctl status` lancé pendant que le démon
        # tournait a coupé le micro en pleine conversation, CINQ fois en 24 s. Et
        # le message affiché était « Accès refusé », donc on croyait qu'il ne
        # s'était rien passé. Un outil qui casse en annonçant qu'il n'a rien fait
        # est pire qu'un outil qui casse.
        try:
            self.dev.get_active_configuration()
        except usb.core.USBError:
            self.dev.set_configuration()      # device pas encore configuré
        try:
            usb.util.claim_interface(self.dev, 0)
        except usb.core.USBError as e:
            sys.exit(f"Interface occupée ou refusée ({e}).\n"
                     "  • le démon Douze la tient ? `systemctl --user stop douze`\n"
                     "  • sinon : règle udev/99-douze.rules, ou lancer avec sudo.")

    def write(self, data):
        refuser_ecriture_non_validee()
        self.dev.write(EP_OUT, data, timeout=1000)

    def read_chunks(self, secs):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            try:
                yield bytes(self.dev.read(EP_IN, 512, timeout=200))
            except usb.core.USBTimeoutError:
                continue

    def transact(self, data, secs=0.3):
        self.write(data)
        return list(parse_in_stream(self.read_chunks(secs)))


def show_replies(msgs):
    for op, payload in msgs:
        desc = describe(op, payload)
        line = f"  IN 0x{op:02x} [{payload.hex(' ')}]"
        print(line + (f"  ← {desc}" if desc else ""))


# ---------------------------------------------------------------- commandes

def cmd_info(_a):
    devs = list(usb.core.find(find_all=True, idVendor=VID))
    if not devs:
        sys.exit("Aucun périphérique Solid State Logic (31e9) trouvé.")
    for dev in devs:
        mark = "  ← utilisé" if dev.idProduct == PID else ""
        print(f"31e9:{dev.idProduct:04x}  bus {dev.bus} addr {dev.address}  "
              f"bcdDevice {dev.bcdDevice:#06x}{mark}")
        if dev.idProduct != PID:
            continue
        # Descripteurs lus sur la copie en cache de pyusb : ne touche pas au device.
        for cfg in dev:
            for intf in cfg:
                print(f"  interface {intf.bInterfaceNumber} alt {intf.bAlternateSetting}"
                      f"  class {intf.bInterfaceClass:#04x}")
                for ep in intf:
                    kind = ("bulk", "interrupt", "iso", "control")
                    t = usb.util.endpoint_type(ep.bmAttributes)
                    print(f"    EP {ep.bEndpointAddress:#04x}  "
                          f"{kind[[usb.util.ENDPOINT_TYPE_BULK, usb.util.ENDPOINT_TYPE_INTR, usb.util.ENDPOINT_TYPE_ISO, usb.util.ENDPOINT_TYPE_CTRL].index(t)]}"
                          f"  {ep.wMaxPacketSize} o")


def cmd_diag(_a):
    """Rapport LECTURE SEULE à coller dans un ticket : USB, nœuds PipeWire, profil.

    N'ouvre aucune interface USB et n'écrit rien : seulement lsusb-like via pyusb
    (descripteurs en cache) et `pw-link -o` / `wpctl status`."""
    import shutil
    import subprocess
    print(f"modèle choisi : {sslmodel.NOM} (SSL_MODEL={sslmodel.CLE}), "
          f"PID de contrôle 0x{PID:04x}")
    print(f"protocole validé : {'oui' if sslmodel.VALIDE else 'NON (écritures refusées)'}")
    print()
    devs = list(usb.core.find(find_all=True, idVendor=VID))
    if not devs:
        print("USB : aucun périphérique 31e9 (Solid State Logic) — carte branchée ?")
    for dev in devs:
        try:
            produit = usb.util.get_string(dev, dev.iProduct) or "?"
        except (usb.core.USBError, ValueError, NotImplementedError):
            produit = "? (lecture refusée : règle udev ?)"
        print(f"USB 31e9:{dev.idProduct:04x}  bus {dev.bus} addr {dev.address}  "
              f"bcdDevice {dev.bcdDevice:#06x}  « {produit} »")
    print()
    pw = shutil.which("pw-link")
    if pw:
        try:
            sortie = subprocess.run([pw, "-o"], capture_output=True, text=True,
                                    timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired) as e:
            sortie = ""
            print(f"pw-link a échoué : {e}")
        noeuds = sorted({l.strip().split(":", 1)[0] for l in sortie.splitlines()
                         if l.strip().startswith("alsa_") and ("Solid_State" in l or "SSL" in l)})
        print("Nœuds PipeWire SSL :" + ("" if noeuds else " aucun (profil Pro Audio ?)"))
        for n in noeuds:
            print(f"  {n}")
    else:
        print("pw-link introuvable — PipeWire installé ?")
    wp = shutil.which("wpctl")
    if wp:
        try:
            st = subprocess.run([wp, "status"], capture_output=True, text=True,
                                timeout=5).stdout
            print("\nwpctl status (lignes SSL) :")
            for l in st.splitlines():
                if "SSL" in l or "Solid" in l:
                    print(f"  {l.strip()}")
        except (OSError, subprocess.TimeoutExpired):
            pass


def cmd_init(_a):
    """Handshake observé au lancement de SSL 360 (capture 02)."""
    d = SSL12()
    for op in (0x01, 0x02, 0x05, 0x4B, 0x4E):
        print(f"OUT {frame(op).hex(' ')}")
        show_replies(d.transact(frame(op)))


def cmd_listen(a):
    d = SSL12()
    print(f"écoute décodée pendant {a.secs}s (Ctrl-C pour arrêter)…", flush=True)
    try:
        if a.raw:
            # Sans aucun filtre : ni en-tête 31, ni checksum. Pour un modèle qui
            # encadrerait autrement, le mode décodé resterait muet.
            for raw in d.read_chunks(a.secs):
                print(f"IN {len(raw):3d} o  {raw.hex(' ')}", flush=True)
            return
        for op, payload in parse_in_stream(d.read_chunks(a.secs)):
            desc = describe(op, payload)
            if desc == "vumètres" and not a.meters:
                continue
            print(f"IN 0x{op:02x} [{payload.hex(' ')}]" + (f"  ← {desc}" if desc else ""),
                  flush=True)
    except KeyboardInterrupt:
        pass


def cmd_send(a):
    d = SSL12()
    raw = bytes.fromhex(a.frame.replace(":", " ").replace(",", " "))
    print(f"OUT {raw.hex(' ')}")
    show_replies(d.transact(raw, secs=a.secs))


def cmd_master(a):
    st = load_state()
    if a.rel:
        cur = st.get("masters", {}).get(a.bus, 0.0)
        if cur == "off":
            sys.exit(f"master {a.bus} est à off — mettre une valeur absolue d'abord")
        gain = min(float(cur) + float(a.gain), 12.0)
        v = db_to_val(gain)
    else:
        gain = a.gain
        v = db_to_val(gain)
    d = SSL12()
    d.write(msg_gain(9, MASTER_INST[a.bus], v))
    st.setdefault("masters", {})[a.bus] = "off" if v == 0 else float(gain)
    save_state(st)
    print(f"master {a.bus} → {val_to_db(v)}")


def cmd_channel(a):
    slot = ANALOGUE_SLOT[a.ch]
    lL, lR = BUS_LAYERS[a.bus]
    if db_to_val(a.gain) == 0:
        vL = vR = 0
    else:
        # loi de pan à puissance constante (-3 dB au centre), pan ∈ [-100, 100]
        theta = (a.pan + 100) / 200 * math.pi / 2
        fader = float(a.gain)
        vL = db_to_val(fader + 20 * math.log10(math.cos(theta) or 1e-9))
        vR = db_to_val(fader + 20 * math.log10(math.sin(theta) or 1e-9))
    d = SSL12()
    d.write(msg_gain(1, STRIDE * lL + slot, vL) + msg_gain(1, STRIDE * lR + slot, vR))
    print(f"canal {a.ch} ({a.bus}) → L {val_to_db(vL)} / R {val_to_db(vR)}")


def cmd_cell(a):
    v = db_to_val(a.gain)
    d = SSL12()
    d.write(msg_gain(1, STRIDE * a.layer + a.slot, v))
    print(f"cellule couche {a.layer} slot {a.slot} → {val_to_db(v)}")


def cmd_bool(name):
    def run(a):
        on = a.state == "on"
        d = SSL12()
        out = msg_bool(BOOL_CTRL[name], 0, on)
        if name in LED_GROUP:                 # parité SSL 360 : le host gère la LED
            out += msg_led(LED_GROUP[name], on)
        show_replies(d.transact(out))
        print(f"{name} → {a.state}")
    return run


def cmd_chan_bool(name):
    def run(a):
        d = SSL12()
        show_replies(d.transact(msg_bool(BOOL_CTRL[name], a.ch - 1, a.state == "on")))
        print(f"{name} canal {a.ch} → {a.state}")
    return run


def _fmt_state(ctrl, inst, val):
    if ctrl == 0x0B:
        src = next((k for k, v in LOOPBACK.items() if v == val), val)
        return f"loopback source        : {src}"
    return f"ctrl 0x{ctrl:02x} inst {inst}      : {val}"


def cmd_status(_a):
    """Lit les paramètres interrogeables (requêtes sub 03 observées capture 02).

    L'état du mixer (faders/pans/mutes) n'est PAS lisible : le device ne le
    stocke pas, il vit côté host (cf. PROTOCOL.md). NB : l'espace des gets est
    son propre registre (0x0b=loopback, 0x0c=horloge, 0x0a=blocs par bus…)."""
    d = SSL12()
    queries = [(0x0B, 0), (0x0C, 0), (0x0A, 0), (0x0A, 4), (0x0A, 6),
               (0x0D, 0), (0x0E, 0)]
    for ctrl, inst in queries:
        for op, payload in d.transact(msg_get(ctrl, inst), secs=0.3):
            if op == 0x06 or (op == 0x6C and payload[:1] == b"\x09"):
                continue
            if op == 0x6C and len(payload) >= 7 and payload[0] == 0x05:
                c = int.from_bytes(payload[2:4], "little")
                i = int.from_bytes(payload[4:6], "little")
                print(_fmt_state(c, i, payload[6]))
            elif op == 0x6C and len(payload) >= 6:
                desc = describe(op, payload)
                c = int.from_bytes(payload[2:4], "little")
                i = int.from_bytes(payload[4:6], "little")
                print(desc or f"ctrl 0x{c:02x} inst {i} (sub {payload[0]:#04x}) : "
                              f"{payload[6:].hex(' ')}")
    print("(faders/pans/mutes : état host-side — voir `sslctl show`)")


def cmd_get(a):
    d = SSL12()
    show_replies(d.transact(msg_get(a.ctrl, a.inst), secs=0.4))


def cmd_fader(a):
    g = a.gain if str(a.gain).lower() in ("off", "-inf") else float(a.gain)
    mutate_channel(a.ch, fader=g)
    print(f"fader {a.ch} → {g}")


def cmd_pan(a):
    mutate_channel(a.ch, pan=a.pos)
    print(f"pan {a.ch} → {a.pos:+.0f}")


def cmd_mute(a):
    mutate_channel(a.ch, mute=a.state == "on")
    print(f"mute {a.ch} → {a.state}")


def cmd_solo(a):
    st = mutate_channel(a.ch, solo=a.state == "on")
    actives = [k for k, c in st["channels"].items() if c["solo"]]
    print(f"solo {a.ch} → {a.state}" + (f" (solos actifs : {actives})" if actives else ""))


def cmd_show(_a):
    st = load_state()
    any_solo = any(c["solo"] for c in st["channels"].values())
    print(f"{'canal':6} {'fader':>7} {'pan':>5}  flags")
    for name in CHANNELS:
        c = st["channels"].get(name, default_channel(name))
        audible = not c["mute"] and (not any_solo or c["solo"])
        flags = ("M" if c["mute"] else "-") + ("S" if c["solo"] else "-") \
            + ("" if audible else "  (inaudible)")
        f = c["fader"] if c["fader"] == "off" else f"{float(c['fader']):+.1f}"
        print(f"{name:6} {f:>7} {float(c['pan']):+5.0f}  {flags}")
    for ch, buses in sorted(st.get("sends", {}).items()):
        for bus, level in buses.items():
            print(f"route {ch} → {bus} : {level}")
    for bus, g in st.get("masters", {}).items():
        print(f"master {bus} : {g}")
    ub = st.get("user_buttons", {})
    for btn in USER_BUTTONS:
        fn = ub.get(btn)
        print(f"bouton {btn.upper():5}: {fn or USER_DEFAULT[btn] + '  (défaut)'}")
    print("enceintes ALT: " + ("activées" if st.get("alt_spk")
                               else "désactivées  (ALT ne commute rien)"))
    fol = {"hp-a": False, **st.get("follow", {})}
    for bus, on in fol.items():
        print(f"follow mix {bus}: " + ("on  (recopie le mix Monitor)" if on else "off"))


def cmd_route(a):
    st = load_state()
    if a.level == "off" and a.forget:
        st.get("sends", {}).get(a.ch, {}).pop(a.bus, None)
    else:
        st.setdefault("sends", {}).setdefault(a.ch, {})[a.bus] = \
            a.level if a.level == "off" else float(a.level)
    save_state(st)
    d = SSL12()
    d.write(b"".join(msg_gain(1, i, v)
                     for i, v in send_cells(a.ch, a.bus, a.level, send_pan(st, a.ch, a.bus))))
    print(f"route {a.ch} → {a.bus} : {a.level}")


def user_msgs(st):
    """Assignations des boutons de façade → trames.

    Renvoyées avec les faders par `sync` et au démarrage du démon. On n'a pas
    vérifié si le device retient ces trois-là au débranchement (il oublie tout
    le reste) ; les réémettre est sans effet s'il les avait gardées, et évite
    une assignation perdue en silence s'il ne les garde pas."""
    ub = st.get("user_buttons", {})
    return b"".join(msg_enum(12, i, USER_FN[ub[b]])
                    for i, b in enumerate(USER_BUTTONS)
                    if ub.get(b) in USER_FN)


def led_group_for(st, name):
    """Groupe LED du bouton de façade qui porte la fonction `name`, ou None.

    Le device notifie la FONCTION appliquée, pas le bouton pressé — c'est déjà
    ce qu'on observe avec TALK, qui remonte aussi DIM (auto-dim firmware,
    capture 17b). Un bouton réassigné doit donc voir sa LED suivre sa nouvelle
    fonction, sinon il reste éteint sous le doigt. Sans réassignation, le
    résultat est identique à `LED_GROUP[name]`."""
    ub = st.get("user_buttons", {})
    for btn in USER_BUTTONS:
        if USER_FN_CTRL.get(ub.get(btn, USER_DEFAULT[btn])) == name:
            return LED_GROUP[btn]
    return None


def cmd_sync(_a):
    st = load_state()
    out = b"".join(msg_gain(1, i, v) for i, v in compile_mix(st))
    out += b"".join(msg_gain(1, i, v) for i, v in compile_sends(st))
    for bus, g in st.get("masters", {}).items():
        out += msg_gain(9, MASTER_INST[bus], db_to_val(g))
    out += user_msgs(st)
    if st.get("alt_spk"):
        out += altspk_msgs(True)
    out += follow_msgs(st)
    out += talkback_msgs(st)
    SSL12().write(out)
    print("état complet renvoyé au device (mix + routes + masters + boutons + follow)")


BUS_MODE_CTRL = {"mono": 2, "cut": 4, "follow": 7}   # sub 07 (capture 20)

# Gain du talkback vers chaque côté de sortie : sub 06, contrôle 0x08, instances
# 2 à 7 (capture 24, tous à −inf dans le profil). Mesuré le 27/11/2026 sur le
# loopback, firmware 1.41 : instance 5 (HP A droite) est multiplicative — −60 dB
# écrits = −60 dB mesurés — et 0 dB y donne le même niveau que HP A gauche.
# Vérifiées de même : 2, 3, 4, 6, 7 (chaque côté seul, puis « off »).
TALKBACK_INST = {"line34": 2, "line4": 3, "hp-a-l": 4, "hp-a-r": 5,
                 "hp-b-l": 6, "hp-b-r": 7}
# Sur certaines cartes un côté de HP A sort du firmware ≈ 19 dB trop fort, mais
# pas toujours le même (droite en 1.41, gauche en 1.44), et le gain ne se relit
# pas : aucun défaut, on ne rejoue que ce que l'utilisateur a choisi.


def talkback_msgs(st):
    """Gains talkback par sortie (sub 06, contrôle 8) → trames, rejoués à chaque
    restauration, car le device les oublie. Rien de choisi = aucune trame."""
    return b"".join(msg_gain(8, TALKBACK_INST[o], db_to_val(db))
                    for o, db in st.get("talkback", {}).items() if o in TALKBACK_INST)


def cmd_bus(a):
    if a.mode == "follow":      # le seul des trois que le démon restaure
        st = load_state()
        st.setdefault("follow", {})[a.bus] = a.state == "on"
        save_state(st)
    d = SSL12()
    d.write(msg_bool(BUS_MODE_CTRL[a.mode], MASTER_INST[a.bus], a.state == "on",
                     sub=0x07))
    print(f"bus {a.bus} {a.mode} → {a.state}")


def cmd_altspk(a):
    on = a.state == "on"
    st = load_state()
    st["alt_spk"] = on
    save_state(st)
    SSL12().write(altspk_msgs(on))
    print(f"enceintes ALT (sorties 3-4) → {a.state}"
          + ("" if on else "  — la fonction ALT ne commutera plus rien"))


def cmd_loopback(a):
    d = SSL12()
    d.write(msg_enum(11, 0, LOOPBACK[a.source]))
    print(f"loopback → {a.source}")


def cmd_user(a):
    # « 1/2/3 » reste accepté (c'était la seule forme en v1), mais nommer le
    # bouton est plus sûr : rien sur la façade ne les numérote.
    btn = USER_BUTTONS[int(a.button) - 1] if a.button.isdigit() else a.button
    st = load_state()
    st.setdefault("user_buttons", {})[btn] = a.fn
    save_state(st)
    d = SSL12()
    d.write(msg_enum(12, USER_BUTTONS.index(btn), USER_FN[a.fn]))
    print(f"bouton {btn.upper()} → {a.fn}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info").set_defaults(fn=cmd_info)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    sub.add_parser("diag", help="rapport lecture seule (USB + PipeWire) pour un ticket"
                   ).set_defaults(fn=cmd_diag)

    p = sub.add_parser("listen")
    p.add_argument("--secs", type=float, default=30)
    p.add_argument("--meters", action="store_true", help="afficher aussi les vumètres")
    p.add_argument("--raw", action="store_true",
                   help="paquets USB bruts, sans décodage (autres modèles)")
    p.set_defaults(fn=cmd_listen)

    p = sub.add_parser("send")
    p.add_argument("frame")
    p.add_argument("--secs", type=float, default=1.0)
    p.set_defaults(fn=cmd_send)

    p = sub.add_parser("master", help="fader master de bus")
    p.add_argument("bus", choices=MASTER_INST)
    p.add_argument("gain", help="dB (-inf → +12) ou 'off' ; avec --rel : delta en dB")
    p.add_argument("--rel", action="store_true",
                   help="ajustement relatif (pour raccourcis clavier)")
    p.set_defaults(fn=cmd_master)

    p = sub.add_parser("channel", help="volume+pan d'un canal Analogue")
    p.add_argument("ch", type=int, choices=ANALOGUE_SLOT)
    p.add_argument("gain", help="dB ou 'off'")
    p.add_argument("--pan", type=float, default=0, help="-100 (G) … 100 (D)")
    p.add_argument("--bus", choices=BUS_LAYERS, default="mix")
    p.set_defaults(fn=cmd_channel)

    p = sub.add_parser("cell", help="écriture brute d'une cellule de la matrice")
    p.add_argument("layer", type=int)
    p.add_argument("slot", type=int)
    p.add_argument("gain")
    p.set_defaults(fn=cmd_cell)

    for name in ("dim", "cut", "mono", "invert-l", "alt", "talk"):
        p = sub.add_parser(name, help=f"{name} monitoring on/off")
        p.add_argument("state", choices=("on", "off"))
        p.set_defaults(fn=cmd_bool(name))

    p = sub.add_parser("altspk", help="enceintes ALT (sorties 3-4) : prérequis de ALT")
    p.add_argument("state", choices=("on", "off"))
    p.set_defaults(fn=cmd_altspk)

    for name in ("48v", "hpf", "inst", "phase"):
        p = sub.add_parser(name, help=f"{name} par canal on/off")
        p.add_argument("ch", type=int, choices=(1, 2, 3, 4))
        p.add_argument("state", choices=("on", "off"))
        p.set_defaults(fn=cmd_chan_bool(name))

    sub.add_parser("status", help="lit les paramètres interrogeables").set_defaults(fn=cmd_status)
    sub.add_parser("show", help="état du mixer logique (fichier local)").set_defaults(fn=cmd_show)
    sub.add_parser("sync", help="renvoie tout l'état logique au device").set_defaults(fn=cmd_sync)

    p = sub.add_parser("fader", help="fader d'un canal du mixer logique")
    p.add_argument("ch", choices=CHANNELS)
    p.add_argument("gain", help="dB ou 'off'")
    p.set_defaults(fn=cmd_fader)

    p = sub.add_parser("pan", help="pan/balance d'un canal")
    p.add_argument("ch", choices=CHANNELS)
    p.add_argument("pos", type=float, help="-100 (G) … 100 (D)")
    p.set_defaults(fn=cmd_pan)

    p = sub.add_parser("route", help="send persistant canal → bus (ex. route pb34 hpa 0)")
    p.add_argument("ch", choices=CHANNELS)
    p.add_argument("bus", choices=SEND_BUSES)
    p.add_argument("level", help="dB ou 'off'")
    p.add_argument("--forget", action="store_true",
                   help="avec off : retire aussi la route de l'état")
    p.set_defaults(fn=cmd_route)

    for nm, fn in (("mute", cmd_mute), ("solo", cmd_solo)):
        p = sub.add_parser(nm, help=f"{nm} d'un canal (émulé host-side)")
        p.add_argument("ch", choices=CHANNELS)
        p.add_argument("state", choices=("on", "off"))
        p.set_defaults(fn=fn)

    p = sub.add_parser("get", help="lecture brute d'un paramètre (sub 03)")
    p.add_argument("ctrl", type=lambda s: int(s, 0))
    p.add_argument("inst", type=lambda s: int(s, 0), nargs="?", default=0)
    p.set_defaults(fn=cmd_get)

    p = sub.add_parser("bus", help="modes d'un bus (follow mix 1-2 / cut / mono)")
    p.add_argument("bus", choices=("hp-a", "hp-b"))
    p.add_argument("mode", choices=BUS_MODE_CTRL)
    p.add_argument("state", choices=("on", "off"))
    p.set_defaults(fn=cmd_bus)

    p = sub.add_parser("loopback")
    p.add_argument("source", choices=LOOPBACK)
    p.set_defaults(fn=cmd_loopback)

    p = sub.add_parser("user", help="assignation des boutons de façade")
    p.add_argument("button", choices=USER_BUTTONS + ("1", "2", "3"))
    p.add_argument("fn", choices=USER_FN)
    p.set_defaults(fn=cmd_user)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
