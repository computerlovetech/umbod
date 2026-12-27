#!/usr/bin/env bash
set -e

app_directory=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
scan_arguments=(--no-rewrite-rule-ids --metrics=off)
advisory=
targets=()

for argument in "$@"; do
  case "$argument" in
    --json) scan_arguments+=(--json) ;;
    --frontend-advisory|--python-advisory)
      if [[ -n "$advisory" && "$advisory" != "$argument" ]]; then
        printf 'Select only one advisory scan.\n' >&2
        exit 2
      fi
      advisory="$argument"
      ;;
    -h|--help)
      printf 'Usage: %s [--json] [--frontend-advisory | --python-advisory] [PATH ...]\n' "$0"
      printf '  --frontend-advisory  Scan only advisory frontend rules without failing on findings.\n'
      printf '  --python-advisory    Scan only advisory Python rules without failing on findings.\n'
      exit 0
      ;;
    -*)
      printf 'Unknown option: %s\n' "$argument" >&2
      exit 2
      ;;
    /*) targets+=("$argument") ;;
    *) targets+=("$PWD/$argument") ;;
  esac
done

case "$advisory" in
  --frontend-advisory)
    scan_arguments+=(--config ../.semgrep/frontend-advisory.yml)
    default_targets=(frontend/src)
    ;;
  --python-advisory)
    scan_arguments+=(--config ../.semgrep/python-advisory.yml)
    default_targets=(..)
    ;;
  *)
    scan_arguments+=(
      --config ../.semgrep.yml
      --config ../.semgrep/production-design.yml
      --config ../.semgrep/test-correctness.yml
      --error
    )
    default_targets=(.)
    ;;
esac

check_boundaries=false
if [[ ${#targets[@]} -eq 0 ]]; then
  if [[ -z "$advisory" ]]; then
    check_boundaries=true
  fi
  targets=("${default_targets[@]}")
fi

cd -- "$app_directory"
uv run --locked --only-group dev semgrep scan "${scan_arguments[@]}" "${targets[@]}"
if [[ "$check_boundaries" == true ]]; then
  uv run --locked --only-group dev python scripts/check_test_boundaries.py
fi
