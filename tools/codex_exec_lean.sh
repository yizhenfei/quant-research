#!/usr/bin/env bash
set -eu
if (( $# < 2 || $# > 3 )); then
  echo 'Usage: codex_exec_lean.sh <out_dir_or_prefix> <prompt_file> [reasoning_effort]' >&2
  exit 2
fi
root=/Volumes/TI600/projects/quant-research
prefix=$1
prompt=$2
EFFORT=${3:-medium}
if [[ -d "$prefix" || "$prefix" == */ ]]; then
  prefix="${prefix%/}/run"
fi
[[ -r "$prompt" ]] || { echo "Unreadable prompt: $prompt" >&2; exit 2; }
mkdir -p "$(dirname "$prefix")"
status=0
codex exec --ephemeral --dangerously-bypass-approvals-and-sandbox -C "$root" \
  --disable plugins --disable apps --disable computer_use --disable browser_use \
  --disable in_app_browser --disable image_generation --disable goals --disable daemon_auto_start \
  -c 'notify=[]' -c 'mcp_servers.node_repl.enabled=false' \
  -c 'mcp_servers.chrome-devtools.enabled=false' -c 'mcp_servers.playwright.enabled=false' \
  -c 'mcp_servers.playwright-headless.enabled=false' -c "model_reasoning_effort=\"${EFFORT}\"" \
  --json -o "$prefix.report.md" - < "$prompt" > "$prefix.events.jsonl" 2> "$prefix.stderr.log" || status=$?
python3 "$root/tools/codex_trace_audit.py" "$prefix.events.jsonl" "$prefix.stderr.log" || {
  if (( status == 0 )); then status=1; fi
}
exit "$status"
