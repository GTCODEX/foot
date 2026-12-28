#!/bin/bash
# one-shot: refresh predictions, evaluation and workbook
set -e
cd "$(dirname "$0")/.."
python3 src/predict.py --min-train "${1:-150}"
python3 src/evaluate.py
python3 src/report.py
