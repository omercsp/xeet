#!/usr/bin/env bash
# This script is an adapter for github actions. It isn't meant to be ran
# manually by users.
set -e

# The released xeet that runs the end to end tests. As tests/runtests expects, it is installed
# outside of a virtual environment. The xeet under test is the one in the ./.venv created below.
OUTER_XEET='xeet>=0.7.1,<0.8'

cd "${GITHUB_WORKSPACE}"
uname -s

python -m pip install --upgrade pip
python -m pip install "${OUTER_XEET}"

python -m venv .venv
venv_bin=.venv/bin
[[ -d ${venv_bin} ]] || venv_bin=.venv/Scripts
"${venv_bin}/python" -m pip install --upgrade pip
"${venv_bin}/python" -m pip install -e '.[devel]'
