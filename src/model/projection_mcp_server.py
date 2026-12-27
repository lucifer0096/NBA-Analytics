"""Read-only MCP/JSON-RPC stdio server for committed projection snapshots.

No new dependencies. Serves files from data/projections/ and
data/dashboard_*_projections.json.

Run:
  python src/model/projection_mcp_server.py

Methods (JSON-RPC 2.0 over stdio, one message per line):
- initialize
- tools/list
- tools/call  (name: list_projection_snapshots, get_projection_snapshot)
"""

from __future__ import annotations

import glob
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA = os.path.join(ROOT, "data")


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def list_projection_snapshots(league: str = "nba"):
    league = "wnba" if str(league).lower() == "wnba" else "nba"
    files = sorted(glob.glob(os.path.join(DATA, "projections", league, "*.json")))
    items = []
    for p in files[-30:]:
        try:
            d = _read_json(p)
        except Exception:
            continue
        items.append({
            "file": os.path.relpath(p, ROOT).replace("\\", "/"),
            "season": d.get("season"),
            "snapshot_date": d.get("_generated_utc", "")[:10],
            "games": d.get("games"),
            "rows": len(d.get("projections") or []),
            "generated_utc": d.get("_generated_utc"),
        })
    return {"league": league, "snapshots": items}


def get_projection_snapshot(league: str = "nba", date: str | None = None):
    league = "wnba" if str(league).lower() == "wnba" else "nba"
    if date:
        path = os.path.join(DATA, "projections", league, f"{date}.json")
        if not os.path.exists(path):
            return {"error": f"No snapshot for {league} on {date}"}
        return _read_json(path)
    # latest committed dashboard projection payload
    name = "dashboard_wnba_projections.json" if league == "wnba" else "dashboard_projections.json"
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return {"error": f"No projection payload for {league}"}
    return _read_json(path)


TOOLS = [
    {
        "name": "list_projection_snapshots",
        "description": "List committed daily projection snapshot files for NBA or WNBA.",
        "inputSchema": {"type": "object", "properties": {"league": {"type": "string", "enum": ["nba", "wnba"]}}, "required": []},
    },
    {
        "name": "get_projection_snapshot",
        "description": "Get a projection snapshot (latest dashboard payload or a specific date YYYY-MM-DD).",
        "inputSchema": {"type": "object", "properties": {"league": {"type": "string", "enum": ["nba", "wnba"]}, "date": {"type": "string"}}, "required": []},
    },
]


def handle(msg):
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "nba-analytics-projections", "version": "0.1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "list_projection_snapshots":
                out = list_projection_snapshots(args.get("league", "nba"))
            elif name == "get_projection_snapshot":
                out = get_projection_snapshot(args.get("league", "nba"), args.get("date"))
            else:
                return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": json.dumps(out)}]}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": json.dumps({"error": str(e)})}], "isError": True}}
    if method == "notifications/initialized":
        return None
    if msg_id is not None:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        resp = handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
