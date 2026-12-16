# 🐺 Loup-Garou avec agents IA locaux (Ollama)

Aucune dépendance : Python 3.9+ (bibliothèque standard) et Ollama.

```bash
ollama serve                      # si Ollama ne tourne pas déjà
/usr/bin/python3 server.py        # puis ouvrir http://127.0.0.1:8000
```

- `config.json` : valeurs par défaut (modèle, nombre de joueurs, de loups, tours de débat…), modifiables dans l'interface.
- `agents/` : client Ollama, prompts en français, agent joueur.
- `game/engine.py` : déroulement nuit → débat → vote → victoire.
- `static/index.html` : interface (configuration, discussion en direct via SSE, mode spectateur).

Rôles : Loups-Garous, Villageois, et en option Voyante 🔮, Sorcière 🧪 (potion de vie et de mort) et Chasseur 🔫.
Les actions de nuit de la Voyante et de la Sorcière ne sont visibles qu'en mode spectateur.

## Licence

MIT — voir [LICENSE](LICENSE).
