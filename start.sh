#!/bin/bash
set -e
cd "$(dirname "$0")"
exec uvicorn api_server:app --host 0.0.0.0 --port "${PORT:-8080}" --workers 2
