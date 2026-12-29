"""
LLM Inference Service (NVIDIA NIM — Llama 3.1 8B Instruct).

Converts natural-language billing, expense, client-update, and reporting prompts
into structured JSON payloads governed by `config/system_prompt.txt`.

Zero-PII Logging Policy:
    Raw prompts and raw AI JSON outputs contain confidential law-firm client
    names, addresses, and financial totals. They are NEVER printed to stdout/stderr
    so AWS Lambda CloudWatch logs remain completely free of client PII and earnings.
"""

import json
import os
import sys
import time
from typing import Any, Dict

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

NVIDIA_NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_LLM_MODEL = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
MAX_INFERENCE_RETRIES = 3

llm_client = OpenAI(
    base_url=NVIDIA_NIM_BASE_URL,
    api_key=os.getenv("NVIDIA_API_KEY"),
)

# Resolve project root dynamically (works on both local macOS and AWS Lambda Docker)
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.abspath(os.path.join(current_dir, "../../.."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

system_prompt_file_path = os.path.join(project_root, "config", "system_prompt.txt")
with open(system_prompt_file_path, "r", encoding="utf-8") as prompt_file:
    SYSTEM_INSTRUCTION = prompt_file.read().strip()


def _strip_markdown_fences(raw_text: str) -> str:
    """Removes optional ```json ... ``` fences if the model wrapped its JSON output."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


def generate_json_for_invoice_from_prompt(user_query: str) -> Dict[str, Any]:
    """
    Sends `user_query` to the configured LLM with exponential backoff and parses
    the structured JSON response without logging sensitive prompt or response content.
    """
    raw_model_output = ""

    for attempt_index in range(MAX_INFERENCE_RETRIES):
        try:
            completion = llm_client.chat.completions.create(
                model=DEFAULT_LLM_MODEL,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            f"{SYSTEM_INSTRUCTION}\n\n"
                            "IMPORTANT: Return ONLY valid JSON. No conversational text. No markdown blocks."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"USER PROMPT:\n{user_query}",
                    },
                ],
                temperature=0.1,
                max_tokens=2048,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
            raw_model_output = (completion.choices[0].message.content or "").strip()
            break

        except Exception as error:
            # Log only the exception class/type rather than prompt payloads
            print(
                f"⚠️ LLM request failed on attempt {attempt_index + 1}/{MAX_INFERENCE_RETRIES}: "
                f"{type(error).__name__}"
            )
            if attempt_index == MAX_INFERENCE_RETRIES - 1:
                return {
                    "status": "error",
                    "message": "An unexpected error occurred while contacting the AI service.",
                }
            time.sleep(2**attempt_index)

    unwrapped_output = _strip_markdown_fences(raw_model_output)
    json_start_idx = unwrapped_output.find("{")
    json_end_idx = unwrapped_output.rfind("}")

    if json_start_idx == -1 or json_end_idx == -1:
        # Non-JSON plain-text fallback is treated as a clarification question
        return {"status": "clarification", "message": raw_model_output}

    json_candidate = unwrapped_output[json_start_idx : json_end_idx + 1]
    try:
        parsed_json: Dict[str, Any] = json.loads(json_candidate, strict=False)
    except json.JSONDecodeError:
        # Do NOT print `json_candidate` — it may contain partial client PII or amounts
        print("⚠️ LLM returned malformed JSON payload (content redacted for privacy).")
        return {"status": "error", "message": "AI returned malformed data."}

    if parsed_json.get("status") == "clarification":
        return parsed_json

    detected_action = parsed_json.get("action", "unknown")
    print(f"🟢 LLM inference succeeded (action={detected_action}).")
    return {"status": "success", "data": parsed_json}


def generate_json_from_prompt(query: str) -> Dict[str, Any]:
    """Backwards-compatible alias for `generate_json_for_invoice_from_prompt`."""
    return generate_json_for_invoice_from_prompt(query)


def text_to_json(text: str, key: str = "Prompt") -> str:
    """Serializes a key-text pair into compact JSON."""
    return json.dumps([key, text], separators=(",", ":"))
