#!/usr/bin/env python3
"""CLI that lets Claude Code (or any script) call the Studio agent API. Stdlib only.

Env: STUDIO_URL (e.g. https://your-site.onrender.com), STUDIO_AGENT_TOKEN (= server AGENT_SHARED_SECRET)

  python tools/claude_client.py ping
  python tools/claude_client.py channels
  python tools/claude_client.py idea --channel <id> --title "..." --type short --key idea-2026-12-20-001
  python tools/claude_client.py task --key produce-123 --kind produce --title "Render X" --video <id> --status running
  python tools/claude_client.py progress <task_id> --progress 60 --message "Rendering" [--status done|failed] [--error "..."]
  python tools/claude_client.py video-update <video_id> --json '{"title":"..","description":".."}'
  python tools/claude_client.py link-youtube <video_id> --yt <youtube_video_id>   (Claude tự upload bằng pipeline riêng)
  python tools/claude_client.py request-upload <video_id> --key up-<video_id>-1
  python tools/claude_client.py request-schedule <video_id> --at 2026-12-25T09:00:00+07:00 --key sch-<video_id>-1
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call(method, path, body=None):
    base, tok = os.environ.get("STUDIO_URL", "").rstrip("/"), os.environ.get("STUDIO_AGENT_TOKEN", "")
    if not base or not tok:
        sys.exit("Thiếu STUDIO_URL hoặc STUDIO_AGENT_TOKEN trong biến môi trường.")
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json", "X-Agent-Name": os.environ.get("STUDIO_AGENT_NAME", "claude-code")})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode()[:500]}")


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("ping"); sp.add_parser("channels")
    a = sp.add_parser("idea"); a.add_argument("--channel", required=True); a.add_argument("--title", required=True); a.add_argument("--type", default="short")
    a.add_argument("--key", required=True); a.add_argument("--description", default="")
    a = sp.add_parser("task"); a.add_argument("--key", required=True); a.add_argument("--kind", required=True); a.add_argument("--title", required=True)
    a.add_argument("--video"); a.add_argument("--channel"); a.add_argument("--status", default="queued")
    a = sp.add_parser("progress"); a.add_argument("task_id"); a.add_argument("--progress", type=int); a.add_argument("--message"); a.add_argument("--status"); a.add_argument("--error")
    a = sp.add_parser("video-update"); a.add_argument("video_id"); a.add_argument("--json", required=True)
    a = sp.add_parser("request-upload"); a.add_argument("video_id"); a.add_argument("--key", required=True)
    a = sp.add_parser("link-youtube"); a.add_argument("video_id"); a.add_argument("--yt", required=True)
    a = sp.add_parser("request-schedule"); a.add_argument("video_id"); a.add_argument("--at", required=True); a.add_argument("--key", required=True)
    x = p.parse_args()
    if x.cmd == "ping": r = call("GET", "/api/agent/ping")
    elif x.cmd == "channels": r = call("GET", "/api/agent/channels")
    elif x.cmd == "idea": r = call("POST", "/api/agent/videos", {"idempotency_key": x.key, "channel_id": x.channel, "title": x.title, "content_type": x.type, "description": x.description})
    elif x.cmd == "task":
        b = {"idempotency_key": x.key, "kind": x.kind, "title": x.title, "status": x.status}
        if x.video: b["video_id"] = x.video
        if x.channel: b["channel_id"] = x.channel
        r = call("POST", "/api/agent/tasks", b)
    elif x.cmd == "progress":
        b = {k: v for k, v in {"progress": x.progress, "message": x.message, "status": x.status, "error": x.error}.items() if v is not None}
        r = call("PATCH", f"/api/agent/tasks/{x.task_id}", b)
    elif x.cmd == "video-update": r = call("PATCH", f"/api/agent/videos/{x.video_id}", json.loads(x.json))
    elif x.cmd == "link-youtube": r = call("POST", f"/api/agent/videos/{x.video_id}/link-youtube", {"youtube_video_id": x.yt})
    elif x.cmd == "request-upload": r = call("POST", f"/api/agent/videos/{x.video_id}/request-upload", {"idempotency_key": x.key})
    else: r = call("POST", f"/api/agent/videos/{x.video_id}/request-schedule", {"idempotency_key": x.key, "scheduled_at": x.at})
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
