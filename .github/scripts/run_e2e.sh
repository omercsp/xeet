#!/usr/bin/env bash
# This script is an adapter for github actions. It isn't meant to be ran
# manually by users.

cd "${GITHUB_WORKSPACE}/tests" || exit 1

python runtests
