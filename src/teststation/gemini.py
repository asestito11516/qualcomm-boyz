"""Optional text generation with Gemini, through a GCP Vertex AI express key.

The same setup as the SCRUM-51 reporter: two environment variables, both
read on every call so nothing is cached in memory.

    GCP_API_KEY   a Vertex AI express-mode key (not an AI Studio key)
    GCP_MODEL     an available Gemini model id, e.g. gemini-2.5-flash

Without a key, generate() does nothing and says so, and callers fall back
to their own template text. It never raises for a network or provider
problem, and never returns a raw error body, a URL or the key: only a
short status word such as "timeout" or "http_429".

Every call has a deadline, so a caller can promise an answer in bounded
time (the run summary promises one in under a minute).
"""

import json
import os
import re
import time
import urllib.error
import urllib.request

# The largest response body read; a longer one counts as invalid.
MAX_RESPONSE_BYTES = 131072
MAX_OUTPUT_TOKENS = 2048
# Statuses worth one more try.
_RETRY_HTTP = (429, 500, 502, 503, 504)
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


#####################################################
# Says whether Gemini is set up in this environment.
#
# Out: True when GCP_API_KEY is set
#
#####################################################
def configured():
    return bool(os.environ.get("GCP_API_KEY", "").strip())


#####################################################
# Asks Gemini for text.
#
# In:  system     - the system instruction
#      text       - the user content (data for the model, not instructions)
#      deadline_s - the most time to spend, retries included
# Out: (text, info). text is None unless the call completed; info always
#      has "llm_status" ("completed", "disabled_missing_key",
#      "configuration_error", "timeout", "http_NNN", "blocked",
#      "max_tokens", "empty_response", "incomplete",
#      "unavailable_or_invalid_response") and, once a call was made,
#      "llm_model", "llm_attempts" and "llm_latency_ms"
#
#####################################################
def generate(system, text, deadline_s=45.0):
    key = os.environ.get("GCP_API_KEY", "").strip()
    if not key:
        return None, {"llm_status": "disabled_missing_key"}
    model = os.environ.get("GCP_MODEL", "").strip()
    info = {"llm_provider": "gcp_vertex"}
    if not _MODEL.fullmatch(model):
        return None, {**info, "llm_status": "configuration_error"}
    info["llm_model"] = model

    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS, "temperature": 0.2},
    }
    # Thinking uses the output budget too; a short summary needs little.
    if model.startswith("gemini-3"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}
    elif model.startswith("gemini-2.5"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 512}
    request = urllib.request.Request(
        f"https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )

    started = time.monotonic()
    attempt = 0
    try:
        while True:
            attempt += 1
            remaining = deadline_s - (time.monotonic() - started)
            try:
                with urllib.request.urlopen(request, timeout=max(1.0, remaining)) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                break
            except urllib.error.HTTPError as exc:
                if attempt == 2 or exc.code not in _RETRY_HTTP:
                    raise
            except (TimeoutError, urllib.error.URLError):
                if attempt == 2:
                    raise
            # One retry, and only if there is still time for a real answer.
            if deadline_s - (time.monotonic() - started) < 5:
                raise TimeoutError
            time.sleep(1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        result = json.loads(raw)
        candidates = result.get("candidates") or []
        if not candidates:
            feedback = result.get("promptFeedback") or {}
            info["llm_status"] = "blocked" if feedback.get("blockReason") else "empty_response"
            return None, _done(info, attempt, started)
        candidate = candidates[0]
        finish = candidate.get("finishReason")
        answer = "\n".join(
            part["text"] for part in (candidate.get("content") or {}).get("parts", [])
            if isinstance(part.get("text"), str) and not part.get("thought")
        ).strip()
        if not answer or finish != "STOP":
            if finish == "MAX_TOKENS":
                info["llm_status"] = "max_tokens"
            elif finish in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"):
                info["llm_status"] = "blocked"
            else:
                info["llm_status"] = "incomplete" if answer else "empty_response"
            return None, _done(info, attempt, started)
        info["llm_status"] = "completed"
        return answer[:6000], _done(info, attempt, started)
    except urllib.error.HTTPError as exc:
        # The body may echo the request; only the code is kept.
        info["llm_status"] = f"http_{exc.code}"
    except TimeoutError:
        info["llm_status"] = "timeout"
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        info["llm_status"] = "unavailable_or_invalid_response"
    return None, _done(info, attempt, started)


def _done(info, attempt, started):
    info["llm_attempts"] = attempt
    info["llm_latency_ms"] = round((time.monotonic() - started) * 1000)
    return info
