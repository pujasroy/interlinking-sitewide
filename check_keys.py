"""
check_keys.py - do the Jev and OpenAI keys work? One tiny real request to each (far less than a cent).

    python3 check_keys.py          (reads .env in this folder; never prints a key)
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "core"))
import data_dir  # noqa: E402

data_dir.load_env()
import jev_client  # noqa: E402
import llm_proposer  # noqa: E402


def check_jev():
    # _real, not ask(): a saved answer would hide a key that doesn't work
    jev_client.JevClient(mock=False)._real(
        {"text": "The sky is blue."}, {"q": {"type": "noul", "instructions": "Is this sentence about the sky?"}})
    return jev_client.JEV_MODEL


def check_openai():
    answer = llm_proposer._call_with_retry("Say ok.", 'Answer with this JSON only: {"ok": true}', quick=True)
    if "ok" not in answer.choices[0].message.content:
        raise RuntimeError("it answered, but not with the JSON asked for")
    return llm_proposer.OPENAI_MODEL


def main() -> int:
    bad = 0
    for name, check in (("Jev (TYPESAFE_API_KEY)", check_jev), ("OpenAI (OPENAI_API_KEY)", check_openai)):
        try:
            print(f"OK    {name}: {check()}")
        except Exception as exc:
            bad += 1
            print(f"FAIL  {name}: {str(exc)[:300] or type(exc).__name__}")
    return bad


if __name__ == "__main__":
    sys.exit(main())
