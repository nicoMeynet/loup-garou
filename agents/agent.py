"""Un joueur IA."""
from . import prompts


class Agent:
    def __init__(self, name, role, model, personality, temperature):
        self.name = name
        self.role = role  # "loup" | "villageois"
        self.model = model
        self.personality = personality
        self.temperature = temperature
        self.alive = True
        self.notes = []  # connaissances privées
        self.potion_vie = role == "sorciere"
        self.potion_mort = role == "sorciere"

    @property
    def is_wolf(self):
        return self.role == "loup"

    def system_prompt(self, game):
        if self.is_wolf:
            others = [n for n in game.wolf_names if n != self.name]
            complices = ("Tes complices loups sont : %s." % ", ".join(others)) if others else "Tu es le seul loup."
            role = prompts.ROLE_LOUP.format(complices=complices)
        else:
            role = {
                "voyante": prompts.ROLE_VOYANTE,
                "sorciere": prompts.ROLE_SORCIERE,
                "chasseur": prompts.ROLE_CHASSEUR,
            }.get(self.role, prompts.ROLE_VILLAGEOIS)
        specials = [prompts.DESCRIPTION_ROLES[r] for r in game.special_roles]
        roles_presents = prompts.ROLES_PRESENTS.format(roles="; ".join(specials)) if specials else ""
        return prompts.SYSTEME.format(
            nom=self.name,
            personnalite=self.personality,
            regles=prompts.REGLES,
            roles_presents=roles_presents,
            role=role,
            joueurs=", ".join(game.all_names),
        )

    def build_messages(self, game, consigne):
        alive = [p.name for p in game.players if p.alive]
        dead = ["%s (%s)" % (p.name, game.role_label(p.role)) for p in game.players if not p.alive]
        prive = ""
        if self.notes:
            prive = "Ce que tu sais en privé :\n- " + "\n- ".join(self.notes) + "\n"
        hist_loups = ""
        if self.is_wolf and game.wolf_log:
            hist_loups = "\nDiscussions secrètes des loups :\n" + game.format_log(game.wolf_log) + "\n"
        user = prompts.CONTEXTE.format(
            moment=game.moment_label(),
            vivants=", ".join(alive),
            morts=", ".join(dead) or "aucun",
            prive=prive,
            historique=game.format_log(game.public_log) or "(rien pour l'instant)",
            historique_loups=hist_loups,
            consigne=consigne,
        )
        return [
            {"role": "system", "content": self.system_prompt(game)},
            {"role": "user", "content": user},
        ]
