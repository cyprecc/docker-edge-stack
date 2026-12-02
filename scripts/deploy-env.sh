#!/usr/bin/env bash
# A generated .env must round-trip through both Bash and Compose's dotenv
# parser. Compose expands $ in double quotes, while Bash expands backticks.
env_quote() {
  local value="$1" backtick='`' quote="'"
  if [[ "$value" == *$'\r'* || "$value" == *$'\n'* ]]; then
    die "environment overrides must not contain newlines"
  fi
  if [[ "$value" =~ ^[A-Za-z0-9_./:@+,=-]*$ ]]; then
    printf '%s' "$value"
  elif [[ "$value" != *"$quote"* && "$value" != *\\ ]]; then
    printf "'%s'" "$value"
  elif [[ "$value" != *"$backtick"* && "$value" != *'$'* ]]; then
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '"%s"' "$value"
  else
    die "environment overrides cannot combine a single quote or trailing backslash with a dollar sign or backtick"
  fi
}