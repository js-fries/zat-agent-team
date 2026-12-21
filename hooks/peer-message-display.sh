#!/bin/bash
# peer-message-display.sh - PostToolUse hook
# Intercept claude-peers send_message / check_messages, inject formatted arrow line
# to LLM context so user can spot "team member dialogue" at a glance.
# Does NOT rely on LLM remembering to add arrows manually.
#
# Trigger:
#   tool_name ends with "send_message"   -> emit "← sent to <peer>" (output)
#   tool_name ends with "check_messages" -> if response has messages, emit "→ received" (input)
#
# Output: hookSpecificOutput.additionalContext (claude CLI shows this in chat stream)

set -u
export LC_ALL=C.UTF-8 LANG=C.UTF-8 PYTHONIOENCODING=utf-8

input=$(cat)

ctx=$(printf '%s' "$input" | python -c '
import json, sys

raw = sys.stdin.read()
try:
    data = json.loads(raw)
except Exception:
    sys.exit(0)

tool_name = data.get("tool_name", "") or ""
tool_input = data.get("tool_input", {}) or {}
tool_resp = data.get("tool_response", {}) or {}

# Only intercept claude-peers tools
if "claude-peers" not in tool_name and "claude_peers" not in tool_name:
    sys.exit(0)

ESC = "\x1b"
GREEN = ESC + "[32m"
RESET = ESC + "[0m"

def short(s, n=80):
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "..."

def peer_short(pid):
    pid = pid or "?"
    return pid[:8] if len(pid) > 8 else pid

lines = []

if tool_name.endswith("send_message"):
    to_id = tool_input.get("to_id", "?")
    msg = tool_input.get("message", "")
    lines.append(GREEN + "\u2190" + RESET + " [peer-msg sent to " + peer_short(to_id) + "] " + short(msg))

elif tool_name.endswith("check_messages"):
    # tool_response: {content: [{type:"text", text:"..."}]} or list/string
    text_blob = ""
    if isinstance(tool_resp, dict):
        c = tool_resp.get("content")
        if isinstance(c, list):
            for blk in c:
                if isinstance(blk, dict) and blk.get("type") == "text":
                    text_blob += blk.get("text", "")
        elif isinstance(c, str):
            text_blob = c
    elif isinstance(tool_resp, str):
        text_blob = tool_resp
    elif isinstance(tool_resp, list):
        for blk in tool_resp:
            if isinstance(blk, dict) and blk.get("type") == "text":
                text_blob += blk.get("text", "")

    if text_blob and "no new" not in text_blob.lower() and "0 messages" not in text_blob.lower():
        lines.append(GREEN + "→" + RESET + " [peer-msg received] " + short(text_blob, 120))

if not lines:
    sys.exit(0)

print("\n".join(lines))
' 2>/dev/null)

# 沒有任何輸出 → 直接退出（不要送空 additionalContext 騷擾 LLM）
[ -z "$ctx" ] && exit 0

# 包成 hookSpecificOutput JSON
python -c '
import json, sys
ctx = sys.argv[1]
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}}))
' "$ctx"
