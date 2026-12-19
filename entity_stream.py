"""EntitySports stream normalizer for desktop main.py and VPS server.py.

Performance improvements:
  * orjson fast path — 5-10x faster JSON decode on large payloads, and
    (importantly) skips the intermediate UTF-8 decode step for bytes input.
  * _slim_comm early exit — skips loop entirely if no commentaries present.
  * time.time() cached once per message — single clock read per frame.
  * Reordered batting_team_id resolution — avoids second str() compare
    when team_a already matched.
"""
import gzip
import re
import time

# ── Fast JSON decode (orjson preferred, stdlib fallback) ──
try:
    import orjson as _orjson

    def _decode(raw):
        """Decode an EntitySports frame. orjson handles bytes natively —
        skips the intermediate UTF-8 decode step for the bytes path."""
        if isinstance(raw, (bytes, bytearray)):
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return _orjson.loads(raw)
        return _orjson.loads(raw)
except ImportError:
    import json

    def _decode(raw):
        if isinstance(raw, (bytes, bytearray)):
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            raw = raw.decode("utf-8", errors="replace")
        return json.loads(raw)


STATUS_MAP = {1: "not_started", 2: "completed", 3: "started", 4: "cancelled"}
_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_W_RE = re.compile(r"^\d*w$", re.I)


def _i(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _slim_comm(live):
    """Normalize the last 30 ball/wicket commentary events.

    Early-exits when there are no commentaries so the loop is skipped
    entirely on empty innings (updates arrive frequently during live
    matches but commentary may be empty between overs).
    """
    commentaries = live.get("commentaries")
    if not commentaries:
        return []

    out = []
    for event in commentaries:
        if not isinstance(event, dict):
            continue
        if event.get("event") not in ("ball", "wicket"):
            continue
        event_id = str(event.get("event_id") or "")
        if not event_id:
            continue

        # Wicket detection: explicit "wicket" event or score ends with "w"
        score = event.get("score")
        if event.get("event") == "wicket":
            is_w = True
        elif score is not None and _W_RE.match(str(score).strip()) is not None:
            is_w = True
        else:
            is_w = False

        out.append({
            "id": event_id,
            "ov": _i(event.get("over")),
            "b": _i(event.get("ball")),
            "x": _i(event.get("xball")),
            "run": _i(event.get("run")),
            "bat": _i(event.get("bat_run")),
            "wd": _i(event.get("wide_run")),
            "nb": _i(event.get("noball_run")),
            "by": _i(event.get("bye_run")),
            "lb": _i(event.get("legbye_run")),
            "four": bool(event.get("four")),
            "six": bool(event.get("six")),
            "w": is_w,
            "dis": str(event.get("dismissal") or ""),
            "fh": bool(event.get("freehit")),
        })
    return out[-30:]


def slim_match(message, now):
    """Convert a raw EntitySports match frame to the compact frontend shape."""
    response = message.get("response") or {}
    match_info = response.get("match_info")
    if not isinstance(match_info, dict):
        match_info = {}
    live = response.get("live") if isinstance(response.get("live"), dict) else {}

    team_a = match_info.get("teama")
    team_a = team_a if isinstance(team_a, dict) else {}
    team_b = match_info.get("teamb")
    team_b = team_b if isinstance(team_b, dict) else {}

    live_inning = live.get("live_inning")
    if not isinstance(live_inning, dict):
        live_inning = {}
    live_score = live.get("live_score")
    if not isinstance(live_score, dict):
        live_score = {}

    inning_number = _i(live.get("live_inning_number"))

    batting_team_id = str(live_inning.get("batting_team_id", ""))
    if not batting_team_id:
        batting = None
    elif batting_team_id == str(team_a.get("team_id")):
        batting = "a"
    elif batting_team_id == str(team_b.get("team_id")):
        batting = "b"
    else:
        batting = None

    max_over = _i(live_inning.get("max_over"))
    if not max_over:
        scorecard = response.get("scorecard")
        innings = scorecard.get("innings") if isinstance(scorecard, dict) else []
        for inning in innings or []:
            if not isinstance(inning, dict):
                continue
            if _i(inning.get("number")) == inning_number or not max_over:
                max_over = _i(inning.get("max_over")) or max_over

    score = None
    if live_score and live_score.get("runs") is not None:
        score = {
            "runs": _i(live_score.get("runs")),
            "wk": _i(live_score.get("wickets")),
            "ov": str(live_score.get("overs", 0)),
            "target": _i(live_score.get("target")),
            "rrr": live_score.get("required_runrate"),
        }

    last_wicket = live_inning.get("last_wicket")
    if not isinstance(last_wicket, dict):
        last_wicket = None

    status = STATUS_MAP.get(_i(match_info.get("status")), "started")
    toss = match_info.get("toss")
    if not isinstance(toss, dict):
        toss = {}
    result = match_info.get("result") or (
        match_info.get("status_note") if status == "completed" else ""
    ) or ""

    def team_data(team):
        return {
            "id": team.get("team_id"),
            "name": team.get("name"),
            "short": team.get("short_name"),
            "sc": team.get("scores_full") or "",
        }

    timestamp = message.get("timestamp")
    match_id = str(
        response.get("match_id") or match_info.get("match_id") or live.get("mid") or ""
    )

    out = {
        "t": "match",
        "id": match_id,
        "ts": timestamp if isinstance(timestamp, (int, float)) else None,
        "_server_ts": now * 1000,
        "status": status,
        "game": str(match_info.get("game_state_str") or live.get("game_state_str") or ""),
        "fmt": match_info.get("format_str") or "",
        "title": match_info.get("title") or "",
        "result": result,
        "toss": toss.get("text") or "",
        "day": match_info.get("day"),
        "session": match_info.get("session"),
        "start": match_info.get("timestamp_start"),
        "a": team_data(team_a),
        "b": team_data(team_b),
        "inn": inning_number,
        "bat": batting,
        "max": max_over,
        "score": score,
        "lw": ({
            "ov": str(last_wicket.get("overs_at_dismissal", "")),
            "dis": str(last_wicket.get("dismissal") or ""),
            "sc": _i(last_wicket.get("score_at_dismissal")),
        } if last_wicket else None),
        "comm": _slim_comm(live),
    }
    if isinstance(timestamp, (int, float)):
        lag = round(now * 1000 - timestamp)
        if 0 <= lag < 60000:
            out["_lag_ms"] = lag
    return out


def normalize_upstream(raw):
    """Normalize one EntitySports frame. Returns None for unusable frames.

    Single time.time() read shared across both branches — avoids two
    syscall-equivalent clock reads per ball event.
    """
    try:
        message = _decode(raw)
    except Exception:
        return None
    if not isinstance(message, dict):
        return None
    response = message.get("response")
    if not isinstance(response, dict):
        return None

    match_info = response.get("match_info")
    if not isinstance(match_info, dict):
        match_info = {}
    live = response.get("live")
    if not isinstance(live, dict):
        live = {}

    match_id = str(
        response.get("match_id") or match_info.get("match_id") or live.get("mid") or ""
    )
    if not match_id or not _KEY_RE.fullmatch(match_id):
        return None

    now = time.time()  # cached once per frame

    # ── Ball-event branch ──
    if response.get("ball_event"):
        data = response.get("data") if isinstance(response.get("data"), dict) else {}
        payload = {
            "t": "ev",
            "id": match_id,
            "ev": str(response.get("ball_event", "")),
            "code": str(response.get("code", "")),
            "over": data.get("over"),
            "ball": data.get("ball"),
            "xball": data.get("xball"),
            "inn": _i(data.get("inn_num")),
            "iid": data.get("iid"),
            "striker": data.get("striker_name") or data.get("striker"),
            "bowler": data.get("bowler_name") or data.get("bowler"),
            "batsman_out": (
                data.get("batsman_out") or data.get("batsman_out_name")
                or data.get("dismissed_batsman") or data.get("out_batsman")
                or data.get("dismissed_player") or response.get("batsman_out")
            ),
            "_server_ts": now * 1000,
        }
        return {"id": match_id, "kind": "event", "match_info": match_info, "payload": payload}

    # ── Match-state branch ──
    if "match_info" not in response and "live" not in response:
        return None
    payload = slim_match(message, now)
    if not payload["id"] or payload["id"] != match_id:
        return None
    return {"id": match_id, "kind": "match", "match_info": match_info, "payload": payload}