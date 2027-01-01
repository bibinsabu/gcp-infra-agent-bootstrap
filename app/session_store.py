"""Firestore-backed Shared Showcase Session Store (with in-memory fallback for local dev)."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from google.cloud import firestore

COLLECTION = "sessions"
_LOCAL_STORE: dict[str, dict] = {}
_DB_CLIENT: firestore.Client | None = None
_DB_FAILED = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_db() -> firestore.Client | None:
    global _DB_CLIENT, _DB_FAILED
    if _DB_FAILED or os.getenv("DISABLE_FIRESTORE") == "1":
        return None
    if _DB_CLIENT is not None:
        return _DB_CLIENT
    try:
        project_id = os.getenv("GCP_PROJECT_ID", "gen-lang-client-0518948364")
        _DB_CLIENT = firestore.Client(project=project_id)
        return _DB_CLIENT
    except Exception:
        _DB_FAILED = True
        return None


def _make_title(first_message: str) -> str:
    clean = " ".join(first_message.strip().split())
    return (clean[:48] + "...") if len(clean) > 48 else (clean or "Untitled Session")


def list_sessions(limit: int = 30) -> list[dict]:
    """Return recent sessions sorted by updated_at descending."""
    db = _get_db()
    if db is None:
        items = sorted(
            _LOCAL_STORE.values(),
            key=lambda s: s.get("updated_at", ""),
            reverse=True,
        )[:limit]
        return [
            {
                "id": s["id"],
                "title": s["title"],
                "updated_at": s["updated_at"],
                "message_count": len(s.get("messages", [])),
            }
            for s in items
        ]

    docs = (
        db.collection(COLLECTION)
        .order_by("updated_at", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    results = []
    for doc in docs:
        data = doc.to_dict() or {}
        results.append(
            {
                "id": doc.id,
                "title": data.get("title", "Untitled Session"),
                "updated_at": data.get("updated_at", ""),
                "message_count": len(data.get("messages", [])),
            }
        )
    return results


def get_session(session_id: str) -> dict | None:
    """Return a single session document including all messages."""
    db = _get_db()
    if db is None:
        return _LOCAL_STORE.get(session_id)

    doc = db.collection(COLLECTION).document(session_id).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    data["id"] = doc.id
    return data


def append_turn(
    session_id: str | None,
    user_text: str,
    agent_payload: dict,
) -> tuple[str, str]:
    """Append a user + agent turn to an existing or newly created session."""
    now = _now_iso()
    user_entry = {"role": "user", "text": user_text, "ts": now}
    agent_entry = {
        "role": "model",
        "ts": now,
        "explanation": agent_payload.get("explanation", ""),
        "estimated_cost": agent_payload.get("estimated_cost", ""),
        "cost_breakdown": agent_payload.get("cost_breakdown"),
        "mermaid": agent_payload.get("mermaid", ""),
        "diagram_image": agent_payload.get("diagram_image", ""),
        "files": agent_payload.get("files"),
        "guardrail": agent_payload.get("guardrail"),
        "validation": agent_payload.get("validation"),
    }

    db = _get_db()
    if db is None:
        sid = session_id or uuid.uuid4().hex[:12]
        if sid not in _LOCAL_STORE:
            _LOCAL_STORE[sid] = {
                "id": sid,
                "title": _make_title(user_text),
                "created_at": now,
                "updated_at": now,
                "messages": [],
            }
        _LOCAL_STORE[sid]["messages"].extend([user_entry, agent_entry])
        _LOCAL_STORE[sid]["updated_at"] = now
        return sid, _LOCAL_STORE[sid]["title"]

    sid = session_id or uuid.uuid4().hex[:12]
    doc_ref = db.collection(COLLECTION).document(sid)
    snap = doc_ref.get()
    if snap.exists:
        data = snap.to_dict() or {}
        title = data.get("title") or _make_title(user_text)
        messages = data.get("messages", [])
        messages.extend([user_entry, agent_entry])
        doc_ref.update({"messages": messages, "updated_at": now})
    else:
        title = _make_title(user_text)
        doc_ref.set(
            {
                "title": title,
                "created_at": now,
                "updated_at": now,
                "messages": [user_entry, agent_entry],
            }
        )
    return sid, title


def append_event(session_id: str | None, event_payload: dict) -> None:
    """Append a Plan/Apply/Destroy/PR summary event to an existing session."""
    if not session_id:
        return
    now = _now_iso()
    entry = {"role": "event", "ts": now, **event_payload}
    db = _get_db()
    if db is None:
        if session_id in _LOCAL_STORE:
            _LOCAL_STORE[session_id]["messages"].append(entry)
            _LOCAL_STORE[session_id]["updated_at"] = now
        return

    doc_ref = db.collection(COLLECTION).document(session_id)
    snap = doc_ref.get()
    if snap.exists:
        data = snap.to_dict() or {}
        messages = data.get("messages", [])
        messages.append(entry)
        doc_ref.update({"messages": messages, "updated_at": now})


def delete_session(session_id: str) -> bool:
    """Delete a session by ID."""
    db = _get_db()
    if db is None:
        return _LOCAL_STORE.pop(session_id, None) is not None

    doc_ref = db.collection(COLLECTION).document(session_id)
    if not doc_ref.get().exists:
        return False
    doc_ref.delete()
    return True
