"""Client Ollama minimal (bibliothèque standard uniquement)."""
import json
import re
import urllib.error
import urllib.request

OLLAMA_URL = "http://localhost:11434"

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


class LLMError(Exception):
    pass


def visible_text(text):
    """Retire les blocs <think>…</think> (et un bloc non terminé)."""
    text = _THINK_RE.sub("", text)
    i = text.find("<think>")
    if i != -1:
        text = text[:i]
    return text.lstrip()


def list_models(base=OLLAMA_URL):
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=5) as r:
            return sorted(m["name"] for m in json.load(r)["models"])
    except Exception as e:  # noqa: BLE001
        raise LLMError("Ollama injoignable sur %s : %s" % (base, e))


def _extract_json(text):
    try:
        return json.loads(text)
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            return None
    return None


class Ollama:
    def __init__(self, base=OLLAMA_URL, num_ctx=8192, keep_alive="30m", timeout=600):
        self.base = base
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.timeout = timeout
        self._no_think_param = set()  # modèles qui refusent le paramètre "think"

    def chat(self, model, messages, temperature=0.8, fmt=None, on_token=None, max_tokens=400):
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"temperature": temperature, "num_ctx": self.num_ctx, "num_predict": max_tokens},
        }
        if fmt is not None:
            payload["format"] = fmt
        if model not in self._no_think_param:
            payload["think"] = False
        try:
            return self._stream(payload, on_token)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if "think" in payload and "think" in body.lower():
                self._no_think_param.add(model)
                payload.pop("think")
                return self._stream(payload, on_token)
            raise LLMError("Ollama %s (%s) : %s" % (e.code, model, body))
        except urllib.error.URLError as e:
            raise LLMError("Ollama injoignable : %s" % e.reason)

    def _stream(self, payload, on_token):
        req = urllib.request.Request(
            self.base + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        full, sent = "", ""
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            for line in resp:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise LLMError("Ollama : %s" % data["error"])
                full += data.get("message", {}).get("content", "")
                if on_token:
                    vis = visible_text(full)
                    if vis.startswith(sent) and len(vis) > len(sent):
                        on_token(vis[len(sent):])
                        sent = vis
                if data.get("done"):
                    break
        return visible_text(full).strip()

    def chat_json(self, model, messages, schema, temperature=0.4, retries=2):
        """Renvoie un dict validé par le schéma JSON, ou None après plusieurs échecs."""
        for _ in range(retries + 1):
            text = self.chat(model, messages, temperature=temperature, fmt=schema, max_tokens=300)
            data = _extract_json(text)
            if isinstance(data, dict):
                return data
        return None
