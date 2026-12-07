#!/bin/sh
# Runs every test. No model and no power meter. EvalPlus fetches its HumanEval+ and MBPP+ data on first
# use (cached afterwards). Optional data for the P1 comparisons:
#   JOULEPICK_P1_LOGS  the Zenodo package's results/ folder (raw power logs)
#   JOULEPICK_P1_DATA  a folder with P1's august_samples/, august_sanitized/, inputs/
#   JOULEPICK_SLOW=1   also the 542-task scorer checks (a few minutes)
cd "$(dirname "$0")/.." || exit 1
PYTHONWARNINGS=ignore::DeprecationWarning PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" -m unittest discover -s tests -t . -v "$@"
