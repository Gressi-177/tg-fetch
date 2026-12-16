from __future__ import annotations

from types import SimpleNamespace

from tg_fetch.client import _extract_reactions, _extract_topic_and_reply
from tg_fetch.mcp_server import build_mcp_server


def test_extract_topic_and_reply_semantics():
    # Forum message directly in topic 42 (NOT a reply to another message)
    m_topic_msg = SimpleNamespace(
        reply_to=SimpleNamespace(forum_topic=True, reply_to_top_id=None, reply_to_msg_id=42)
    )
    assert _extract_topic_and_reply(m_topic_msg, is_forum=True, forced_topic=None) == (42, None)

    # Forum message replying to msg 500 inside topic 42
    m_topic_reply = SimpleNamespace(
        reply_to=SimpleNamespace(forum_topic=True, reply_to_top_id=42, reply_to_msg_id=500)
    )
    assert _extract_topic_and_reply(m_topic_reply, is_forum=True, forced_topic=None) == (42, 500)

    # Forum message in General topic (no reply_to)
    m_general = SimpleNamespace(reply_to=None)
    assert _extract_topic_and_reply(m_general, is_forum=True, forced_topic=None) == (1, None)

    # Normal group reply
    m_normal_reply = SimpleNamespace(
        reply_to=SimpleNamespace(forum_topic=False, reply_to_top_id=None, reply_to_msg_id=88)
    )
    assert _extract_topic_and_reply(m_normal_reply, is_forum=False, forced_topic=None) == (None, 88)


def test_extract_reactions():
    msg = SimpleNamespace(
        reactions=SimpleNamespace(
            results=[
                SimpleNamespace(count=3, reaction=SimpleNamespace(emoticon="👍")),
                SimpleNamespace(count=1, reaction=SimpleNamespace(document_id=987654)),
            ]
        )
    )
    assert _extract_reactions(msg) == {"👍": 3, "custom:987654": 1}


def test_mcp_server_builds_cleanly():
    server = build_mcp_server()
    assert server is not None
