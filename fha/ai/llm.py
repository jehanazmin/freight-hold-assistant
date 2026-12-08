"""The ONLY door to a cloud model.

Guarantees (each is checked in code, not just promised in a prompt):
 1. Privacy gate   - every outgoing message is leak-scanned; if any personal data is found the call is
                     BLOCKED and logged as such (no data leaves).
 2. Structured out - JSON only; the caller validates against its schema and retries once with the error.
 3. Timeouts/retry - per-call timeout, exponential backoff, simple circuit breaker; callers fall back to
                     deterministic templates when the model is slow or down.
 4. Rate limiting  - token bucket shared by all workers in the process.
 5. Cache          - identical (prompt version, model, input) -> cached answer, no second charge.
 6. Tracing        - one JSONL line per call: run id, prompt id+version+hash, model, tokens, latency, outcome.
                     Logs contain masked text only (and are leak-scanned too).
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ..config import DATA_DIR, ROOT
from ..privacy.gateway import LeakScanner, Masker
from ..privacy.vault import Vault

LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
TRACE = LOG_DIR / "llm_trace.jsonl"
PROMPTS = ROOT / "prompts"
MODEL = os.getenv("LLM_MODEL", "")
TIMEOUT = float(os.getenv("LLM_TIMEOUT_S", "30"))
RPM = int(os.getenv("LLM_MAX_RPM", "60"))


class Blocked(Exception):
    pass


class Unavailable(Exception):
    pass


def load_prompt(name):
    """prompts/<name>.md ; first line '# version: x' -> (text, id)."""
    p = PROMPTS / f"{name}.md"
    text = p.read_text(encoding="utf-8")
    first = text.splitlines()[0]
    ver = first.split(":", 1)[1].strip() if first.lower().startswith("# version") else "0"
    return text, f"{name}:v{ver}#{hashlib.sha256(text.encode()).hexdigest()[:8]}"   # no '@': not e-mail-like


class _Bucket:
    def __init__(self, rpm):
        self.cap, self.tokens, self.t, self.lock = rpm, rpm, time.time(), threading.Lock()

    def take(self, wait_max=20):
        end = time.time() + wait_max
        while time.time() < end:
            with self.lock:
                now = time.time()
                self.tokens = min(self.cap, self.tokens + (now - self.t) * self.cap / 60)
                self.t = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return True
            time.sleep(0.2)
        return False


class LLM:
    def __init__(self):
        self.vault = Vault()
        self.scanner = LeakScanner(self.vault, Masker.from_vault(self.vault))
        self.bucket = _Bucket(RPM)
        self.fail_count, self.open_until = 0, 0.0
        self.cache = sqlite3.connect(DATA_DIR / "llm_cache.db", check_same_thread=False)
        self.cache.execute("CREATE TABLE IF NOT EXISTS c(k TEXT PRIMARY KEY, v TEXT, t REAL)")
        self.lock = threading.Lock()
        self.client = None
        key = os.getenv("LLM_API_KEY", "")
        if key and not key.startswith("your-"):
            from openai import OpenAI
            self.client = OpenAI(api_key=key, base_url=os.getenv("LLM_BASE_URL") or None, timeout=TIMEOUT,
                                 max_retries=0)

    def refresh_scanner(self):
        self.scanner = LeakScanner(self.vault, Masker.from_vault(self.vault))

    def _trace(self, rec):
        line = json.dumps(rec, ensure_ascii=False, default=str)
        if self.scanner.scan(line):       # belt and braces: never write personal data to logs
            rec = {k: v for k, v in rec.items() if k not in ("input", "output")}
            rec["note"] = "content removed from trace by leak scanner"
            line = json.dumps(rec, default=str)
        with self.lock, open(TRACE, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def json_call(self, prompt_name, user_payload: dict, purpose: str, max_tokens=900):
        """Returns (parsed_json, meta). Raises Blocked / Unavailable."""
        system, prompt_id = load_prompt(prompt_name)
        user = json.dumps(user_payload, ensure_ascii=False, default=str)
        run_id = uuid.uuid4().hex[:12]
        base = {"run_id": run_id, "ts": time.time(), "purpose": purpose, "prompt": prompt_id, "model": MODEL}
        # 1. privacy gate
        hits = self.scanner.scan(system + "\n" + user)
        if hits:
            self._trace({**base, "outcome": "BLOCKED_PERSONAL_DATA", "hit_kinds": sorted({h[0] for h in hits})})
            raise Blocked(f"personal data detected in model input: {sorted({h[0] for h in hits})}")
        # 2. cache
        key = hashlib.sha256(f"{prompt_id}|{MODEL}|{user}".encode()).hexdigest()
        row = self.cache.execute("SELECT v FROM c WHERE k=?", (key,)).fetchone()
        if row:
            self._trace({**base, "outcome": "CACHE_HIT", "tokens_in": 0, "tokens_out": 0})
            return json.loads(row[0]), {"run_id": run_id, "prompt": prompt_id, "cached": True,
                                        "tokens_in": 0, "tokens_out": 0}
        if not self.client:
            self._trace({**base, "outcome": "NO_MODEL_CONFIGURED"})
            raise Unavailable("no LLM configured")
        if time.time() < self.open_until:
            self._trace({**base, "outcome": "CIRCUIT_OPEN"})
            raise Unavailable("model circuit open (recent failures)")
        if not self.bucket.take():
            self._trace({**base, "outcome": "RATE_LIMITED"})
            raise Unavailable("rate limited")
        # 3. call with retries
        last = None
        for attempt in range(3):
            t0 = time.time()
            try:
                resp = self.client.chat.completions.create(
                    model=MODEL, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    response_format={"type": "json_object"}, max_completion_tokens=max_tokens)
                txt = resp.choices[0].message.content or "{}"
                out = json.loads(txt)
                u = resp.usage
                meta = {"run_id": run_id, "prompt": prompt_id, "cached": False,
                        "tokens_in": getattr(u, "prompt_tokens", 0), "tokens_out": getattr(u, "completion_tokens", 0),
                        "latency_s": round(time.time() - t0, 2)}
                self.fail_count = 0
                self.cache.execute("INSERT OR REPLACE INTO c VALUES(?,?,?)", (key, txt, time.time()))
                self.cache.commit()
                self._trace({**base, **meta, "outcome": "OK", "attempt": attempt + 1, "input": user[:4000],
                             "output": txt[:4000]})
                return out, meta
            except Exception as e:     # timeout, 5xx, bad JSON ...
                last = e
                self._trace({**base, "outcome": "ERROR", "attempt": attempt + 1, "error": type(e).__name__,
                             "latency_s": round(time.time() - t0, 2)})
                time.sleep(min(8, 1.5 * 2 ** attempt))
        self.fail_count += 1
        if self.fail_count >= 3:
            self.open_until = time.time() + 120
        raise Unavailable(f"model failed: {type(last).__name__}")


_LLM = None


def llm():
    global _LLM
    if _LLM is None:
        _LLM = LLM()
    return _LLM
