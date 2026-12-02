#!/usr/bin/env bash
# LedgerLens - one command start on macOS or Linux.
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Creating a virtual environment..."
  python3 -m venv .venv
fi
source .venv/bin/activate

echo "Installing dependencies (first run takes a few minutes)..."
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

if [ ! -f samples/INV-A-clean.pdf ]; then
  echo "Generating the test invoice corpus..."
  python tools/generate_invoices.py
fi

echo
echo "LedgerLens is starting on http://127.0.0.1:8000"
echo
exec python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
