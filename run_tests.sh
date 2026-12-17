#!/usr/bin/env bash
# Запуск усіх автоматичних тестів проєкту.
set -euo pipefail
cd "$(dirname "$0")"
echo "== Нативні тести логіки вузла (C++) =="
g++ -std=c++17 -Wall -Wextra -o /tmp/test_logic tests_native/test_logic.cpp
/tmp/test_logic
echo
echo "== Тести обробника (Python) =="
(cd processor && python3 -m unittest discover -s tests -v 2>&1 | grep -E "^(Ran|OK|FAILED|test_)" )
