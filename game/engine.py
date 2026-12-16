"""Moteur de jeu : nuit -> jour -> vote, jusqu'à la victoire d'un camp."""
import itertools
import random
import threading
import time
from collections import Counter

from agents import prompts
from agents.agent import Agent
from agents.llm import LLMError, Ollama

NOMS = [
    "Alice", "Bastien", "Chloé", "Damien", "Élodie", "Fabien", "Gaëlle", "Hugo",
    "Inès", "Julien", "Léa", "Mathis", "Noémie", "Olivier", "Pauline", "Quentin",
]

DEFAULT_CONFIG = {
    "nb_joueurs": 7,
    "nb_loups": 2,
    "roles_speciaux": ["voyante", "sorciere", "chasseur"],
    "modele_defaut": "qwen4:latest",
    "modeles_joueurs": {},  # {"Alice": "gemma3:12b", ...}
    "temperature": 0.8,
    "tours_debat": 2,
    "delai": 0.5,  # secondes entre deux prises de parole
    "num_ctx": 8192,
    "historique_max": 60,  # nb de messages publics envoyés aux agents
    "ollama_url": "http://localhost:11434",
}


ROLES_SPECIAUX = ["voyante", "sorciere", "chasseur"]

ROLE_LABELS = {
    "loup": "Loup-Garou",
    "villageois": "Villageois",
    "voyante": "Voyante",
    "sorciere": "Sorcière",
    "chasseur": "Chasseur",
}


class Stopped(Exception):
    pass


def normalize_config(raw):
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: v for k, v in (raw or {}).items() if v is not None and v != ""})
    cfg["nb_joueurs"] = max(4, min(len(NOMS), int(cfg["nb_joueurs"])))
    max_loups = (cfg["nb_joueurs"] - 1) // 2
    cfg["nb_loups"] = max(1, min(max_loups, int(cfg["nb_loups"])))
    specials = cfg.get("roles_speciaux") or []
    cfg["roles_speciaux"] = [r for r in ROLES_SPECIAUX if r in specials]
    cfg["temperature"] = float(cfg["temperature"])
    cfg["tours_debat"] = max(1, min(5, int(cfg["tours_debat"])))
    cfg["delai"] = max(0.0, float(cfg["delai"]))
    cfg["num_ctx"] = int(cfg["num_ctx"])
    cfg["historique_max"] = int(cfg["historique_max"])
    return cfg


class Game:
    def __init__(self, config, emit):
        self.cfg = normalize_config(config)
        self.emit = emit
        self.llm = Ollama(base=self.cfg["ollama_url"], num_ctx=self.cfg["num_ctx"])
        self.day = 0
        self.phase = "preparation"
        self.public_log = []  # [(jour, phase, orateur, texte)]
        self.wolf_log = []
        self.seer_known = set()  # joueurs déjà sondés par la Voyante
        self._msg_ids = itertools.count(1)
        self._resume = threading.Event()
        self._resume.set()
        self._stop = False

        names = NOMS[: self.cfg["nb_joueurs"]]
        nb_village = len(names) - self.cfg["nb_loups"]
        self.special_roles = self.cfg["roles_speciaux"][:nb_village]
        roles = (["loup"] * self.cfg["nb_loups"] + self.special_roles
                 + ["villageois"] * (nb_village - len(self.special_roles)))
        random.shuffle(roles)
        persos = random.sample(prompts.PERSONNALITES, k=min(len(names), len(prompts.PERSONNALITES)))
        persos += random.choices(prompts.PERSONNALITES, k=len(names) - len(persos))
        self.players = []
        for name, role, perso in zip(names, roles, persos):
            model = self.cfg["modeles_joueurs"].get(name) or self.cfg["modele_defaut"]
            self.players.append(Agent(name, role, model, perso, self.cfg["temperature"]))
        self.all_names = names
        self.wolf_names = [p.name for p in self.players if p.is_wolf]

    # ---------- contrôle ----------
    def pause(self):
        self._resume.clear()
        self.emit({"type": "status", "paused": True})

    def resume(self):
        self._resume.set()
        self.emit({"type": "status", "paused": False})

    def stop(self):
        self._stop = True
        self._resume.set()

    def checkpoint(self):
        while not self._resume.wait(0.5):
            if self._stop:
                raise Stopped()
        if self._stop:
            raise Stopped()

    def sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.checkpoint()
            time.sleep(min(0.1, max(0, end - time.time())))

    # ---------- utilitaires ----------
    @staticmethod
    def role_label(role):
        return ROLE_LABELS.get(role, role)

    def moment_label(self):
        return ("Nuit %d" if self.phase == "nuit" else "Jour %d") % self.day

    def format_log(self, log):
        lines = []
        for day, phase, speaker, text in log[-self.cfg["historique_max"]:]:
            tag = "Nuit" if phase == "nuit" else "Jour"
            lines.append("[%s %d] %s : %s" % (tag, day, speaker, text))
        return "\n".join(lines)

    def alive(self):
        return [p for p in self.players if p.alive]

    def find(self, name):
        if not isinstance(name, str):
            return None
        key = name.strip().lower()
        for p in self.players:
            if p.name.lower() == key:
                return p
        for p in self.players:  # tolérance : "Alice." ou "je vote Alice"
            if p.name.lower() in key:
                return p
        return None

    def emit_state(self):
        self.emit({
            "type": "state",
            "day": self.day,
            "phase": self.phase,
            "players": [
                {"name": p.name, "role": p.role, "role_label": self.role_label(p.role),
                 "alive": p.alive, "model": p.model, "personality": p.personality}
                for p in self.players
            ],
        })

    def narrate(self, text, channel="public"):
        """Message du meneur (système)."""
        mid = next(self._msg_ids)
        self.emit({"type": "message", "id": mid, "speaker": "Meneur", "channel": channel,
                   "day": self.day, "phase": self.phase, "text": text, "system": True})
        if channel == "public":
            self.public_log.append((self.day, self.phase, "Meneur", text))
        elif channel == "loups":
            self.wolf_log.append((self.day, self.phase, "Meneur", text))

    def speak(self, player, consigne, channel="public"):
        self.checkpoint()
        mid = next(self._msg_ids)
        self.emit({"type": "message_start", "id": mid, "speaker": player.name, "channel": channel,
                   "day": self.day, "phase": self.phase, "model": player.model})
        messages = player.build_messages(self, consigne)
        text = self.llm.chat(
            player.model, messages, temperature=player.temperature,
            on_token=lambda t: self.emit({"type": "token", "id": mid, "t": t}),
        )
        text = text.strip().strip('"').strip() or "…"
        self.emit({"type": "message_end", "id": mid, "text": text})
        (self.public_log if channel == "public" else self.wolf_log).append(
            (self.day, self.phase, player.name, text))
        self.sleep(self.cfg["delai"])
        return text

    def ask_choice(self, player, consigne, key, choices):
        """Demande un choix JSON ; retombe sur un choix aléatoire si invalide."""
        self.checkpoint()
        schema = {
            "type": "object",
            "properties": {key: {"type": "string", "enum": [c.name for c in choices]},
                           "raison": {"type": "string"}},
            "required": [key, "raison"],
        }
        data = self.llm.chat_json(player.model, player.build_messages(self, consigne), schema)
        target = self.find((data or {}).get(key))
        if target is None or target not in choices:
            return random.choice(choices), "(choix au hasard : réponse invalide)"
        return target, str((data or {}).get("raison", "")).strip()

    @staticmethod
    def tally(votes):
        counts = Counter(votes)
        top = max(counts.values())
        leaders = [p for p, c in counts.items() if c == top]
        return counts, leaders

    def winner(self):
        wolves = sum(1 for p in self.alive() if p.is_wolf)
        others = len(self.alive()) - wolves
        if wolves == 0:
            return "village"
        if wolves >= others:
            return "loups"
        return None

    # ---------- phases ----------
    def run(self):
        try:
            self.emit_state()
            self.narrate(
                "Bienvenue à Thiercelieux ! %d joueurs, dont %d loup(s)-garou(s) cachés. "
                "Rôles spéciaux : %s. La partie commence."
                % (len(self.players), self.cfg["nb_loups"],
                   ", ".join(self.role_label(r) for r in self.special_roles) or "aucun"))
            while True:
                self.night()
                if self.end_if_won():
                    break
                self.daytime()
                if self.end_if_won():
                    break
        except Stopped:
            self.narrate("⏹ Partie arrêtée.")
        except LLMError as e:
            self.emit({"type": "error", "text": str(e)})
        except Exception as e:  # noqa: BLE001
            self.emit({"type": "error", "text": "Erreur inattendue : %r" % e})
        finally:
            self.emit({"type": "end"})

    def end_if_won(self):
        w = self.winner()
        if not w:
            return False
        self.phase = "fin"
        self.emit_state()
        if w == "village":
            self.narrate("🎉 Tous les loups-garous sont morts : le VILLAGE gagne !")
        else:
            self.narrate("🐺 Les loups-garous sont aussi nombreux que les villageois : les LOUPS gagnent !")
        self.narrate("Les loups étaient : %s." % ", ".join(self.wolf_names))
        self.emit({"type": "game_over", "winner": w})
        return True

    def night(self):
        self.day += 1
        self.phase = "nuit"
        self.emit_state()
        self.narrate("🌙 La nuit %d tombe sur le village. Les loups-garous se réveillent…" % self.day)
        wolves = [p for p in self.alive() if p.is_wolf]
        prey = [p for p in self.alive() if not p.is_wolf]
        choix = ", ".join(p.name for p in prey)

        if len(wolves) > 1:
            for w in wolves:
                others = ", ".join(x.name for x in wolves if x is not w)
                self.speak(w, prompts.CONSIGNE_LOUPS_DISCUSSION.format(complices=others, choix=choix),
                           channel="loups")

        votes = []
        for w in wolves:
            target, reason = self.ask_choice(w, prompts.CONSIGNE_LOUPS_VOTE.format(choix=choix), "cible", prey)
            votes.append(target)
            self.emit({"type": "vote", "channel": "loups", "day": self.day, "phase": self.phase,
                       "voter": w.name, "target": target.name, "reason": reason})
        _, leaders = self.tally(votes)
        victim = random.choice(leaders)
        self.narrate("Les loups ont choisi : %s." % victim.name, channel="loups")

        self.seer_turn()
        deaths = self.witch_turn(victim)

        self.phase = "jour"
        if deaths:
            morts = ", ".join("%s (%s)" % (p.name, self.role_label(p.role)) for p in deaths)
            self.narrate("☀️ Le jour %d se lève. Cette nuit, le village a perdu : %s." % (self.day, morts))
        else:
            self.narrate("☀️ Le jour %d se lève. Miracle : personne n'est mort cette nuit !" % self.day)
        self.kill(deaths)

    # ---------- rôles spéciaux ----------
    def alive_role(self, role):
        return next((p for p in self.alive() if p.role == role), None)

    def action(self, actor, icon, text, channel="secret"):
        self.emit({"type": "action", "channel": channel, "day": self.day, "phase": self.phase,
                   "actor": actor.name, "icon": icon, "text": text})

    def seer_turn(self):
        seer = self.alive_role("voyante")
        if not seer:
            return
        others = [p for p in self.alive() if p is not seer]
        unknown = [p for p in others if p.name not in self.seer_known] or others
        consigne = prompts.CONSIGNE_VOYANTE.format(choix=", ".join(p.name for p in unknown))
        target, reason = self.ask_choice(seer, consigne, "cible", unknown)
        self.seer_known.add(target.name)
        result = "est un LOUP-GAROU" if target.is_wolf else "n'est pas loup-garou (rôle : %s)" % self.role_label(target.role)
        seer.notes.append("Nuit %d : tu as sondé %s, qui %s." % (self.day, target.name, result))
        self.action(seer, "🔮", "sonde %s — %s → %s %s." % (target.name, reason, target.name, result))

    def witch_turn(self, victim):
        deaths = [victim]
        witch = self.alive_role("sorciere")
        if not witch or not (witch.potion_vie or witch.potion_mort):
            return deaths
        others = [p for p in self.alive() if p is not witch]
        cibles = [p.name for p in others] if witch.potion_mort else []
        consigne = prompts.CONSIGNE_SORCIERE.format(
            situation="les loups ont attaqué %s cette nuit." % ("TOI-MÊME" if victim is witch else victim.name),
            vie="disponible" if witch.potion_vie else "déjà utilisée",
            mort="disponible" if witch.potion_mort else "déjà utilisée",
            choix_mort=(" ; cibles possibles : %s" % ", ".join(cibles)) if cibles else "",
        )
        schema = {
            "type": "object",
            "properties": {"sauver": {"type": "boolean"},
                           "empoisonner": {"type": "string", "enum": cibles + ["personne"]},
                           "raison": {"type": "string"}},
            "required": ["sauver", "empoisonner", "raison"],
        }
        self.checkpoint()
        data = self.llm.chat_json(witch.model, witch.build_messages(self, consigne), schema) or {}
        done = []
        if witch.potion_vie and data.get("sauver") is True:
            witch.potion_vie = False
            deaths.remove(victim)
            witch.notes.append("Nuit %d : tu as sauvé %s avec ta potion de vie (elle est épuisée)." % (self.day, victim.name))
            done.append("sauve %s avec la potion de vie" % victim.name)
        else:
            witch.notes.append("Nuit %d : les loups ont attaqué %s, tu ne l'as pas sauvé(e)." % (self.day, victim.name))
        target = self.find(data.get("empoisonner")) if witch.potion_mort else None
        if target in others:
            witch.potion_mort = False
            if target not in deaths:
                deaths.append(target)
            witch.notes.append("Nuit %d : tu as empoisonné %s (potion de mort épuisée)." % (self.day, target.name))
            done.append("empoisonne %s" % target.name)
        text = " et ".join(done) if done else "n'utilise aucune potion"
        self.action(witch, "🧪", "%s — %s" % (text, str(data.get("raison", "")).strip()))
        return deaths

    def kill(self, players):
        """Marque les joueurs morts et déclenche le tir du Chasseur s'il en fait partie."""
        queue = list(players)
        for p in queue:
            p.alive = False
        self.emit_state()
        while queue:
            p = queue.pop(0)
            choices = self.alive()
            if p.role != "chasseur" or not choices:
                continue
            self.narrate("🔫 %s était le Chasseur ! Dans un dernier souffle, il/elle épaule son fusil…" % p.name)
            consigne = prompts.CONSIGNE_CHASSEUR.format(choix=", ".join(c.name for c in choices))
            target, reason = self.ask_choice(p, consigne, "cible", choices)
            target.alive = False
            self.public_log.append((self.day, self.phase, p.name, "j'abats %s. %s" % (target.name, reason)))
            self.action(p, "🔫", "abat %s — %s" % (target.name, reason), channel="public")
            self.narrate("%s est abattu(e) par le Chasseur. Son rôle : %s."
                         % (target.name, self.role_label(target.role)))
            self.emit_state()
            queue.append(target)

    def daytime(self):
        self.narrate("Le village se réunit pour débattre (%d tour(s) de parole)." % self.cfg["tours_debat"])
        first = True
        for tour in range(self.cfg["tours_debat"]):
            order = self.alive()
            random.shuffle(order)
            for p in order:
                consigne = prompts.CONSIGNE_DEBAT_PREMIER if first else prompts.CONSIGNE_DEBAT
                self.speak(p, consigne)
                first = False

        self.phase = "vote"
        self.emit_state()
        self.narrate("🗳️ Place au vote !")
        votes = []
        for p in self.alive():
            choices = [x for x in self.alive() if x is not p]
            consigne = prompts.CONSIGNE_VOTE.format(choix=", ".join(c.name for c in choices))
            target, reason = self.ask_choice(p, consigne, "vote", choices)
            votes.append(target)
            self.public_log.append((self.day, "vote", p.name, "je vote contre %s. %s" % (target.name, reason)))
            self.emit({"type": "vote", "channel": "public", "day": self.day, "phase": self.phase,
                       "voter": p.name, "target": target.name, "reason": reason})

        counts, leaders = self.tally(votes)
        recap = ", ".join("%s : %d" % (p.name, c) for p, c in counts.most_common())
        if len(leaders) > 1:
            self.narrate("Égalité (%s). Le village n'arrive pas à se décider : personne n'est éliminé." % recap)
        else:
            out = leaders[0]
            self.narrate("Résultat (%s). %s est éliminé(e) par le village. Son rôle : %s."
                         % (recap, out.name, self.role_label(out.role)))
            self.kill([out])
        self.phase = "jour"
        self.emit_state()
