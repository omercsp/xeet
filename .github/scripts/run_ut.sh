#!/usr/bin/env bash
# This script is an adapter for github actions. It isn't meant to be ran
# manually by users.

venv_bin=${GITHUB_WORKSPACE}/.venv/bin
[[ -d ${venv_bin} ]] || venv_bin=${GITHUB_WORKSPACE}/.venv/Scripts

cd "${GITHUB_WORKSPACE}/ut" || exit 1

# Like ut/utxeet, use half of the CPUs, so the tests that measure time aren't starved
workers=$("${venv_bin}/python" -c 'import os; print(max(1, (os.cpu_count() or 2) // 2))')

"${venv_bin}/python" -m pytest --show-capture=stdout -n "${workers}"
