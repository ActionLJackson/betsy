#!/usr/bin/env python3
import os
import sys

import google.api_core.exceptions

LOG_PREFIX = "gemini-vertex"

DEFAULT_MODEL_CANDIDATES = (
    "gemini-3.1-pro-preview",
    "gemini-3.5-flash",
    "gemma-4-31b-it",
    "gemini-2.5-pro",
)
STATIC_INPUT_LIMITS = {
    "gemma-4-31b-it": 256_000,
    "gemini-3.1-pro-preview": 1_048_576,
    "gemini-3.5-flash": 1_048_576,
    "gemini-3-pro-preview": 1_048_576,
    "gemini-2.5-pro": 1_048_576,
    "gemini-2.5-flash": 1_048_576,
    "gemini-2.5-flash-lite": 1_048_576,
    "gemini-2.0-flash": 1_048_576,
}
MODEL_ALIASES = {
    "gemma31b": "gemma-4-31b-it",
    "gemma-31b": "gemma-4-31b-it",
    "gemma-4-31b": "gemma-4-31b-it",
    "gemma-4-31b-it": "gemma-4-31b-it",
    "google/gemma-4-31b-it": "gemma-4-31b-it",
}
CONTEXT_ERROR_MARKERS = (
    "context",
    "counttokens",
    "exceed",
    "exceeds",
    "exceeded",
    "input is too long",
    "maximum",
    "request too large",
    "token",
    "too many",
    "too long",
)
AUTH_ERROR_MARKERS = (
    "application default credentials",
    "could not automatically determine credentials",
    "default credentials",
    "permission_denied",
    "unauthenticated",
)

# Monkeypatch google-api-core exception formatting to handle REST list payloads
orig_format_error = google.api_core.exceptions.format_http_response_error
def patched_format_error(response, method, url, payload=None):
    if isinstance(payload, list):
        print(f"\n[{LOG_PREFIX}] WARNING: API error payload is a list: {payload}", file=sys.stderr)
        if payload and isinstance(payload[0], dict):
            payload = payload[0]
        else:
            payload = {"error": {"message": str(payload)}}
    return orig_format_error(response, method, url, payload)
google.api_core.exceptions.format_http_response_error = patched_format_error

import vertexai
from vertexai.generative_models import GenerativeModel, Part, Tool, Content

from vertex_adc import API_KEY_ENV_VARS, init_vertexai_with_adc


def parse_csv_env(name):
    value = os.environ.get(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]


def truthy_env(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "y", "on")


def dedupe(values):
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def canonical_model_name(model_name):
    model_name = str(model_name).strip()
    return MODEL_ALIASES.get(model_name.lower(), model_name)


def normalize_model_name(model_name):
    return canonical_model_name(str(model_name).split("/")[-1])


def is_gemma_model(model_name):
    return normalize_model_name(model_name).startswith("gemma-")


def model_tools(model_name, tools):
    if is_gemma_model(model_name):
        return []
    return tools


def rough_token_estimate(char_count):
    return max(1, char_count // 4)


def is_context_error(exc):
    err_msg = str(exc).lower()
    return any(marker in err_msg for marker in CONTEXT_ERROR_MARKERS)


def is_auth_error(exc):
    err_msg = str(exc).lower()
    return any(marker in err_msg for marker in AUTH_ERROR_MARKERS)
def build_parts(args):
    if not args:
        raise ValueError("missing prompt")

    combined_prompt = args[0]
    local_char_count = len(combined_prompt)
    parts = [Part.from_text(text=combined_prompt)]


    for arg in args[1:]:
        if arg.startswith("gs://"):
            parts.append(Part.from_uri(uri=arg, mime_type="text/markdown"))
            print(f"[{LOG_PREFIX}] Attached GCS URI: {arg}", file=sys.stderr)
        elif os.path.isfile(arg):
            with open(arg, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read().strip()
            if content:
                attachment_text = f"\n\n--- Attached: {os.path.basename(arg)} ---\n{content}"
                combined_prompt += attachment_text
                local_char_count += len(attachment_text)
                parts.append(Part.from_text(text=attachment_text))
                print(f"[{LOG_PREFIX}] Attached local file: {arg}", file=sys.stderr)
            else:
                print(f"[{LOG_PREFIX}] WARNING: empty file, skipping: {arg}", file=sys.stderr)
        else:
            print(
                f"[{LOG_PREFIX}] WARNING: not a gs:// URI or local file, skipping: {arg}",
                file=sys.stderr,
            )

    game_id = os.environ.get("GAME_ID")
    filename = f"full_prompt_{game_id}.md" if game_id else "full_prompt.md"
    try:
        with open(filename, "w", encoding="utf-8") as fh:
            fh.write(combined_prompt)
    except Exception as exc:
        print(f"[{LOG_PREFIX}] WARNING: Failed to write {filename}: {exc}", file=sys.stderr)

    print(
        f"[{LOG_PREFIX}] Local text size before Search grounding: "
        f"{local_char_count:,} chars (~{rough_token_estimate(local_char_count):,} tokens rough)",
        file=sys.stderr,
    )
    return parts


def load_dotenv(path):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key in API_KEY_ENV_VARS:
                print(
                    f"[{LOG_PREFIX}] Skipping {key} from {os.path.basename(path)}; Vertex AI uses ADC.",
                    file=sys.stderr,
                )
                continue
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


def list_vertex_model_limits(project, location):
    if not truthy_env("GEMINI_DYNAMIC_MODEL_LIST", default=True):
        return {}

    try:
        from google import genai

        client = genai.Client(vertexai=True, project=project, location=location)
        limits = {}
        for model in client.models.list():
            name = normalize_model_name(getattr(model, "name", ""))
            input_limit = getattr(model, "input_token_limit", None)
            if name.startswith(("gemini-", "gemma-")) and input_limit:
                limits[name] = int(input_limit)
        if limits:
            print(
                f"[{LOG_PREFIX}] Vertex model list loaded: "
                f"{len(limits)} Gemini model(s) with input-token limits.",
                file=sys.stderr,
            )
        return limits
    except Exception as exc:
        print(
            f"[{LOG_PREFIX}] WARNING: could not list Vertex models dynamically; "
            f"using configured fallback list: {exc}",
            file=sys.stderr,
        )
        return {}


def resolve_vertex_model_metadata(project, location, model_names):
    if not truthy_env("GEMINI_DYNAMIC_MODEL_LIST", default=True):
        return [], {}

    try:
        from google import genai

        client = genai.Client(vertexai=True, project=project, location=location)
        visible_models = []
        limits = {}
        for model_name in model_names:
            try:
                model = client.models.get(model=model_name)
            except Exception as exc:
                print(
                    f"[{LOG_PREFIX}] WARNING: Vertex model metadata unavailable for "
                    f"{model_name}; skipping it for this run: {exc}",
                    file=sys.stderr,
                )
                continue

            visible_models.append(model_name)
            input_limit = getattr(model, "input_token_limit", None)
            if input_limit:
                limits[model_name] = int(input_limit)

        if visible_models:
            print(
                f"[{LOG_PREFIX}] Vertex metadata confirmed candidate model(s): "
                f"{', '.join(visible_models)}",
                file=sys.stderr,
            )
        return visible_models, limits
    except Exception as exc:
        print(
            f"[{LOG_PREFIX}] WARNING: could not load Vertex model metadata; "
            f"using configured fallback list: {exc}",
            file=sys.stderr,
        )
        return [], {}


def candidate_models(project, location):
    explicit = [canonical_model_name(model) for model in parse_csv_env("GEMINI_MODEL_CANDIDATES")]
    configured_default = canonical_model_name(os.environ.get("GEMINI_MODEL", "").strip())

    if configured_default:
        preferred = [configured_default, *DEFAULT_MODEL_CANDIDATES]
    elif explicit:
        preferred = explicit
    else:
        preferred = list(DEFAULT_MODEL_CANDIDATES)

    visible_models, metadata_limits = resolve_vertex_model_metadata(project, location, preferred)
    if visible_models:
        preferred = [model for model in preferred if model in visible_models]

    dynamic_limits = list_vertex_model_limits(project, location)
    if dynamic_limits:
        available_preferred = [model for model in preferred if model in dynamic_limits]
        if available_preferred:
            preferred = available_preferred

        if truthy_env("GEMINI_ALLOW_UNLISTED_DYNAMIC_MODELS", default=False):
            min_limit = int(os.environ.get("GEMINI_MIN_INPUT_TOKENS", "1000000"))
            extra_models = [
                model
                for model, limit in sorted(dynamic_limits.items())
                if model not in preferred and limit >= min_limit
            ]
            preferred = [*preferred, *extra_models]

    return dedupe(preferred), {**STATIC_INPUT_LIMITS, **metadata_limits, **dynamic_limits}


def count_tokens(model_name, contents, tools):
    if not truthy_env("GEMINI_COUNT_TOKENS", default=True):
        return None
    try:
        response = GenerativeModel(model_name).count_tokens(contents, tools=tools)
        total_tokens = getattr(response, "total_tokens", None)
        if total_tokens is not None:
            print(f"[{LOG_PREFIX}] {model_name} countTokens: {total_tokens:,}", file=sys.stderr)
        return total_tokens
    except Exception as exc:
        print(
            f"[{LOG_PREFIX}] WARNING: countTokens failed for {model_name}: {exc}",
            file=sys.stderr,
        )
        return None


def generation_config_for(model_name):
    if model_name.startswith("gemini-3") or is_gemma_model(model_name):
        return {}

    thinking_budget = os.environ.get("GEMINI_THINKING_BUDGET", "2048").strip()
    if not thinking_budget:
        return {}

    try:
        thinking_budget = int(thinking_budget)
    except ValueError:
        print(
            f"[{LOG_PREFIX}] WARNING: invalid GEMINI_THINKING_BUDGET; disabling thinking config.",
            file=sys.stderr,
        )
        return {}

    return {
        "thinking_config": {
            "thinking_budget": thinking_budget,
        }
    }


def stream_model_text(model, contents, generation_config, tools):
    output_parts = []
    response = model.generate_content(
        contents,
        generation_config=generation_config,
        tools=tools,
        stream=True,
    )
    for chunk in response:
        if text := chunk.text:
            output_parts.append(text)
    return "".join(output_parts)


def run_candidate(model_name, contents, tools):
    model = GenerativeModel(model_name)
    generation_config = generation_config_for(model_name)

    try:
        return stream_model_text(model, contents, generation_config, tools)
    except Exception as exc:
        err_msg = str(exc)
        if "thinking_config" in err_msg or "thinking_budget" in err_msg or "budget" in err_msg:
            print(
                f"[{LOG_PREFIX}] WARNING: {model_name} failed with thinking config; "
                "retrying without it.",
                file=sys.stderr,
            )
            return stream_model_text(model, contents, {}, tools)
        raise


def generate():
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    load_dotenv(os.path.join(repo_dir, ".env.local"))
    load_dotenv(os.path.join(repo_dir, ".env"))

    project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
    location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
    project = init_vertexai_with_adc(vertexai, project, location, LOG_PREFIX)

    parts = build_parts(sys.argv[1:])

    contents = [
        Content(
            role="user",
            parts=parts,
        ),
    ]

    # Google Search grounding tool
    tools = [
        Tool.from_dict({"google_search": {}})
    ]

    candidates, input_limits = candidate_models(project, location)
    print(f"[{LOG_PREFIX}] Model candidates: {', '.join(candidates)}", file=sys.stderr)

    full_response = ""
    selected_model = None
    errors = []
    safety_margin = int(os.environ.get("GEMINI_CONTEXT_SAFETY_TOKENS", "8000"))

    for model_name in candidates:
        selected_tools = model_tools(model_name, tools)
        if not selected_tools and tools:
            print(
                f"[{LOG_PREFIX}] {model_name} does not use Google Search grounding; "
                "running prompt-only for this candidate.",
                file=sys.stderr,
            )

        token_count = count_tokens(model_name, contents, selected_tools)
        input_limit = input_limits.get(model_name)
        if token_count is not None and input_limit is not None:
            if token_count + safety_margin >= input_limit:
                message = (
                    f"{model_name} skipped: countTokens={token_count:,} is too close "
                    f"to input limit={input_limit:,} with margin={safety_margin:,}"
                )
                print(f"[{LOG_PREFIX}] WARNING: {message}", file=sys.stderr)
                errors.append(message)
                continue

        try:
            print(f"[{LOG_PREFIX}] Trying model: {model_name}", file=sys.stderr)
            full_response = run_candidate(model_name, contents, selected_tools)
            selected_model = model_name
            break
        except Exception as exc:
            err_msg = str(exc)
            errors.append(f"{model_name}: {err_msg}")
            kind = "context/token" if is_context_error(exc) else "generation"
            print(f"[{LOG_PREFIX}] WARNING: {model_name} failed ({kind}): {err_msg}", file=sys.stderr)
            if is_auth_error(exc):
                print(
                    f"[{LOG_PREFIX}] ERROR: Vertex auth failed; other Vertex models will use the same ADC.",
                    file=sys.stderr,
                )
                break

    if not selected_model:
        print(f"[{LOG_PREFIX}] ERROR: all Gemini model candidates failed.", file=sys.stderr)
        for error in errors:
            print(f"[{LOG_PREFIX}]   - {error}", file=sys.stderr)
        return 1

    print(full_response, end="", flush=True)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(script_dir, "last_model_used.txt"), "w", encoding="utf-8") as f:
        f.write(selected_model + "\n")

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "answer_approval.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(full_response)
    print(f"\n[{LOG_PREFIX}] Written to {out_path} using {selected_model}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(generate())
