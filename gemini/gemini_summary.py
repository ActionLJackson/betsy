#!/usr/bin/env python3
"""
gemini_summary.py

Summarizes multi-model AI analyses (OpenAI, Gemini, Claude, Grok, Kimi, GPT-OSS)
at the end of a prediction run using the Antigravity (agy) CLI.

Prompt logic:
- Pulls out highest-value nuggets.
- Notes strong revenge angles or birthdays if found.
- Detects narrative / derivative consensus across models.
- If average score <= 6.0 and majority disagree, explains why to stay away.
- Outputs short bullet points (absence of info is omitted).
"""

import sys
import os
import re
import json
import shutil
import subprocess

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGY_BIN = os.environ.get("AGY_BIN") or shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")

_AGY_MODEL_ALIASES = {
    "gemini-argon-4-high": "gemini-4-carbon-high",
    "gemini-argon-4-medium": "gemini-4-carbon-high",
    "gemini-argon-4-low": "gemini-4-carbon-high",
    "gemini-argon-4": "gemini-4-carbon-high",
    "gemini-4-argon-high": "gemini-4-carbon-high",
    "gemini-4-argon-medium": "gemini-4-carbon-high",
    "gemini-4-argon-low": "gemini-4-carbon-high",
    "gemini-4-argon": "gemini-4-carbon-high",
    "gemini-carbon-4-high": "gemini-4-carbon-high",
    "gemini-carbon-4-medium": "gemini-4-carbon-medium",
    "gemini-carbon-4-low": "gemini-4-carbon-low",
    "gemini-carbon-4": "gemini-4-carbon-high",
}


def _normalize_agy_model(model_name):
    raw = (model_name or "").strip()
    return _AGY_MODEL_ALIASES.get(raw.lower(), raw)

SYSTEM_PROMPT = """You are Betsy AI Chief Sports Analyst. You are given the handicap analyses from multiple AI models (OpenAI, Gemini, Claude, Grok, Kimi, etc.) for a specific sports betting pick.

Your task is to summarize all the AI texts into a concise executive takeaway:
- Pull out the highest value nuggets from these analyses.
- Do NOT mention the market data as that is already in the alert text above (average gaps, volume, splits, ticket percentages, handle, etc.) and is the basis of the alert itself. Focus strictly on matchups, player dynamics, tactical/schematic advantages, revenge/birthday angles, model narrative consensus, derivative recommendations, or reasons to stay away.
- Note if there's a strong revenge angle or birthday found.
- See if any of the models all agree on a specific narrative or derivative that's the best expression of this bet.
- The summary should be just a few small bullet points, shorter the better (2 to 4 bullet points max, each 1 sentence).
- If no revenge/birthday angle found you do not need to say it, just omit that. The absence of information is good enough.
- If the majority of models disagree with the pick and the average score is 6 or less, summarize why it's considered to be a bad pick and you should stay away.
- Output ONLY bullet points starting with '• '. Do not include introductory or concluding remarks.
"""


def clean_summary_output(text):
    if not text:
        return ""
    lines = []
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        # Strip code fences or markdown block markers
        if line.startswith("```") or line.endswith("```"):
            continue
        if line.startswith(("- ", "* ", "• ")):
            clean_line = "• " + line[2:].strip()
            lines.append(clean_line)
        elif line.startswith(("1. ", "2. ", "3. ", "4. ", "5. ")):
            clean_line = "• " + line[3:].strip()
            lines.append(clean_line)
        else:
            lines.append("• " + line)
    return "\n".join(lines)


def summarize_analyses(selection_text, model_data_list, average_score=None):
    """
    model_data_list: list of dicts [{'provider': 'OpenAI', 'score': 8.5, 'text': '...'}]
    """
    if not model_data_list:
        return ""

    analyses_text = []
    for item in model_data_list:
        provider = item.get("provider", "Model")
        score = item.get("score")
        score_str = f" (Score: {score}/10)" if score is not None else ""
        text = (item.get("text") or item.get("analysis_text") or "").strip()
        if text:
            analyses_text.append(f"=== {provider}{score_str} ===\n{text}")

    if not analyses_text:
        return ""

    avg_str = f"Average Score: {average_score:.1f}/10\n" if average_score is not None else ""
    user_prompt = f"""Pick: {selection_text}
{avg_str}
{chr(10).join(analyses_text)}

Synthesize these model analyses according to your instructions. Output only clean bullet points."""

    combined_input = f"{SYSTEM_PROMPT}\n\n{user_prompt}"

    # 1. Try agy CLI first (Neon XHigh primary, Carbon High 1st backup)
    if os.path.exists(AGY_BIN):
        primary_candidate = _normalize_agy_model(os.environ.get("GEMINI_SUMMARY_MODEL", "gemini-4-neon-xhigh"))
        backup_candidate = _normalize_agy_model(os.environ.get("GEMINI_SUMMARY_BACKUP_MODEL", "gemini-4-carbon-high"))
        seen_candidates = []
        for c in (primary_candidate, backup_candidate):
            if c and c not in seen_candidates:
                seen_candidates.append(c)
        for idx, candidate in enumerate(seen_candidates):
            try:
                cmd = [
                    AGY_BIN,
                    "--print",
                    combined_input,
                    f"--model={candidate}",
                    "--print-timeout",
                    "2m0s",
                    "--dangerously-skip-permissions",
                ]
                if not any(s in candidate.lower() for s in ("-high", "-medium", "-low", "-xhigh")):
                    cmd.append("--effort=low")
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                if result.returncode == 0 and result.stdout.strip():
                    clean = clean_summary_output(result.stdout.strip())
                    if clean:
                        return clean
            except Exception as e:
                print(f"[gemini_summary] Warning: agy CLI call ({candidate}) failed: {e}", file=sys.stderr)

    # 2. Fallback: Vertex AI or direct GenerativeModel
    try:
        import vertexai
        from vertexai.generative_models import GenerativeModel, Content, Part
        project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
        location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
        try:
            from vertex_adc import init_vertexai_with_adc
            init_vertexai_with_adc(vertexai, project, location, "gemini-summary")
        except Exception:
            vertexai.init(project=project, location=location)

        model = GenerativeModel("gemini-2.5-flash", system_instruction=SYSTEM_PROMPT)
        resp = model.generate_content(user_prompt)
        if resp and resp.text:
            return clean_summary_output(resp.text)
    except Exception as e:
        print(f"[gemini_summary] Warning: Vertex fallback failed: {e}", file=sys.stderr)

    # 3. Simple heuristic fallback if AI APIs fail
    if average_score is not None and average_score <= 6.0:
        return f"• Majority of models lean against this pick (Average score {average_score:.1f}/10); risk profile suggests staying away."
    elif average_score is not None and average_score >= 7.5:
        return f"• Consensus backing across multiple models (Average score {average_score:.1f}/10) with favorable market setup."
    return ""


def summarize_super_grok_fable(selection_text, model_data_list, average_score=None):
    """
    Summarizes the handicap analyses from Grok 4.7 and Claude Fable 5.1
    using Claude Fable with medium effort and no extra tools.
    """
    if not model_data_list:
        return ""

    analyses_text = []
    for item in model_data_list:
        provider = item.get("provider", "Model")
        score = item.get("score")
        score_str = f" (Score: {score}/10)" if score is not None else ""
        text = (item.get("text") or item.get("analysis_text") or "").strip()
        if text:
            analyses_text.append(f"=== {provider}{score_str} ===\n{text}")

    if not analyses_text:
        return ""

    avg_str = f"Super Grok/Fable Average Score: {average_score:.1f}/10\n" if average_score is not None else ""
    user_prompt = f"""Pick: {selection_text}
{avg_str}
{chr(10).join(analyses_text)}

You are Betsy AI Chief Sports Analyst. You are given the handicap analyses from Grok 4.7 and Claude Fable 5.1 for the pick above.
Summarize the key insights, shared viewpoints, and sharp angles from these two models into 2-3 concise bullet points.
Output ONLY bullet points starting with '• '. Do not include introductory or concluding remarks."""

    claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    if os.path.exists(claude_bin):
        try:
            cmd = [
                claude_bin,
                "--print",
                "--model", "fable",
                "--effort", "medium",
                "--tools", "",
                "--no-session-persistence",
                user_prompt,
            ]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                clean = clean_summary_output(result.stdout.strip())
                if clean:
                    return clean
        except Exception as e:
            print(f"[gemini_summary] Warning: claude CLI super grok/fable summary failed: {e}", file=sys.stderr)

    return ""


def summarize_full_5_models(selection_text, model_data_list, average_score=None):
    """
    Summarizes all 5 models (OpenAI, Gemini, GPT-OSS, Claude Fable, Grok)
    using Gemini 3.8 with high effort and no websearch.
    """
    if not model_data_list:
        return ""

    analyses_text = []
    for item in model_data_list:
        provider = item.get("provider", "Model")
        score = item.get("score")
        score_str = f" (Score: {score}/10)" if score is not None else ""
        text = (item.get("text") or item.get("analysis_text") or "").strip()
        if text:
            analyses_text.append(f"=== {provider}{score_str} ===\n{text}")

    if not analyses_text:
        return ""

    avg_str = f"Composite Average Score: {average_score:.1f}/10\n" if average_score is not None else ""
    full_prompt = f"""Pick: {selection_text}
{avg_str}
{chr(10).join(analyses_text)}

You are Betsy AI Chief Sports Analyst. You are given the handicap analyses from all 5 AI models (OpenAI, Gemini, GPT-OSS, Claude Fable 5.1, and Grok 4.7) for the pick above.
Synthesize all 5 models into a comprehensive 3-5 bullet point executive summary:
- Pull out the highest-value insights, tactical matchup keys, and derivative value angles.
- Highlight where the models are unanimous vs where key divergences occur.
- Note any specific sharp money alignments or contrarian arguments.
Output ONLY bullet points starting with '• '. Do not include introductory or concluding remarks."""

    if os.path.exists(AGY_BIN):
        model_candidate = _normalize_agy_model(os.environ.get("GEMINI_FULL_SUMMARY_MODEL", "gemini-4-neon-xhigh"))
        backup_candidate = _normalize_agy_model(os.environ.get("GEMINI_FULL_SUMMARY_BACKUP_MODEL", "gemini-4-carbon-high"))
        second_backup = _normalize_agy_model(os.environ.get("GEMINI_FULL_SUMMARY_SECOND_BACKUP_MODEL", "gemini-3.8-flash-high"))
        candidates = []
        for c in (model_candidate, backup_candidate, second_backup):
            if c and c not in candidates:
                candidates.append(c)
        for idx, candidate in enumerate(candidates):
            try:
                cmd = [
                    AGY_BIN,
                    "--print",
                    full_prompt,
                    f"--model={candidate}",
                    "--disable-slash-commands",
                    "--print-timeout", "3m0s",
                    "--dangerously-skip-permissions",
                ]
                if not any(s in candidate.lower() for s in ("-high", "-medium", "-low", "-xhigh", "-max")):
                    cmd.append("--effort=medium")
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=195,
                    check=False,
                )
                if result.returncode == 0 and result.stdout.strip():
                    clean = clean_summary_output(result.stdout.strip())
                    if clean:
                        return clean
            except Exception as e:
                print(f"[gemini_summary] Warning: agy CLI full summary ({candidate}) failed: {e}", file=sys.stderr)

    return ""


def main():
    if len(sys.argv) < 2:
        print("Usage: gemini_summary.py <selection_text> [analyses_json_file or prompt_file]")
        sys.exit(1)

    selection_text = sys.argv[1]
    model_data_list = []
    avg_score = None

    if len(sys.argv) >= 3 and os.path.isfile(sys.argv[2]):
        with open(sys.argv[2], "r", encoding="utf-8") as f:
            content = f.read().strip()
            try:
                data = json.loads(content)
                if isinstance(data, dict):
                    model_data_list = data.get("models", [])
                    avg_score = data.get("average_score")
                elif isinstance(data, list):
                    model_data_list = data
            except Exception:
                model_data_list = [{"provider": "Analyses", "text": content}]
    elif not sys.stdin.isatty():
        content = sys.stdin.read().strip()
        if content:
            try:
                data = json.loads(content)
                if isinstance(data, dict):
                    model_data_list = data.get("models", [])
                    avg_score = data.get("average_score")
                elif isinstance(data, list):
                    model_data_list = data
            except Exception:
                model_data_list = [{"provider": "Analyses", "text": content}]

    summary = summarize_analyses(selection_text, model_data_list, average_score=avg_score)
    print(summary)


if __name__ == "__main__":
    main()
