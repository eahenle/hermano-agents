# ruff: noqa: E501
"""Discord-style HermanoAgents sandbox playback."""

from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from hermano_agents.playback import Playback, PlaybackMessage, build_playback
from hermano_agents.sandbox import DummySandboxRunner, load_dummy_scenario

DATA_DIRECTORY = Path(__file__).parent / "src" / "hermano_agents" / "data"
SCENARIO_PATHS = {
    "New topic": DATA_DIRECTORY / "dummy-sandbox.json",
    "Ongoing thread": DATA_DIRECTORY / "dummy-reactive-sandbox.json",
}
AVATAR_COLORS = {
    "hermano_ana": "#5865F2",
    "hermano_ben": "#3BA55D",
    "hermano_cam": "#EB459E",
}


def load_playback(case: str = "New topic") -> Playback:
    scenario = load_dummy_scenario(SCENARIO_PATHS[case])
    with DummySandboxRunner(scenario) as runner:
        return build_playback(runner.run(), scenario)


def message_markup(message: PlaybackMessage) -> str:
    color = AVATAR_COLORS.get(message.hermano_id, "#5865F2")
    provenance = "".join(
        f'<span class="provenance-pill">✓ {html.escape(identifier)}</span>'
        for identifier in message.provenance_ids
    )
    reply_context = ""
    if message.reply_to_message_id:
        reply_context = (
            '<div class="reply-context">↳ replying to '
            f"{html.escape(message.reply_to_display_name or message.reply_to_message_id)}"
            f" · {html.escape(message.thread_id or 'thread')}</div>"
        )
    return (
        f'<article class="discord-message">'
        f'<div class="avatar" style="background:{color}">'
        f"{html.escape(message.display_name[0].upper())}"
        "</div>"
        '<div class="message-body">'
        f"{reply_context}"
        '<div class="message-meta">'
        f'<span class="author">{html.escape(message.display_name)}</span>'
        '<span class="timestamp">'
        f"{message.emitted_at.strftime('%-I:%M:%S %p')} UTC"
        "</span>"
        "</div>"
        f'<div class="message-text">{html.escape(message.text)}</div>'
        f'<div class="provenance-row">{provenance}</div>'
        "</div>"
        "</article>"
    )


def render_message(message: PlaybackMessage) -> None:
    st.markdown(message_markup(message), unsafe_allow_html=True)


def render_sidebar(playback: Playback) -> None:
    with st.sidebar:
        st.markdown(
            """
            <div class="server-header">
              <div class="server-icon">H</div>
              <div>
                <div class="server-name">Hermano Lab</div>
                <div class="server-subtitle">Fictional sandbox</div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sidebar-label">TEXT CHANNELS</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="channel active"><span>#</span> project-x</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="channel"><span>#</span> general</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="channel"><span>#</span> playback-notes</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sidebar-label member-label">MEMBERS</div>', unsafe_allow_html=True)
        for participant in playback.participants:
            color = AVATAR_COLORS.get(participant.hermano_id, "#5865F2")
            if participant.message_count:
                status = (
                    "started the topic"
                    if playback.offer_kind == "new_thread"
                    else "responded to the thread"
                )
            elif participant.decision == "pass":
                status = "sat this one out"
            elif participant.granted:
                status = "preparing a response"
            else:
                status = "interested · floor went elsewhere"
            st.markdown(
                f"""
                <div class="member">
                  <span class="member-avatar" style="background:{color}">
                    {html.escape(participant.display_name[0])}
                  </span>
                  <span>
                    <span class="member-name">{html.escape(participant.display_name)}</span>
                    <span class="member-status">{html.escape(status)}</span>
                  </span>
                </div>
                """,
                unsafe_allow_html=True,
            )


def render_activity(playback: Playback, through_seq: int) -> None:
    visible = playback.visible_events(through_seq)
    current = visible[-1]
    st.markdown(
        f"""
        <div class="now-card category-{html.escape(current.category)}">
          <div class="now-eyebrow">EVENT {current.seq} OF {playback.maximum_seq}</div>
          <div class="now-title">{html.escape(current.headline)}</div>
          <div class="now-detail">{html.escape(current.detail)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.expander("System activity", expanded=False):
        for event in reversed(visible):
            st.markdown(
                f"""
                <div class="activity-row">
                  <span class="activity-seq">{event.seq:02d}</span>
                  <span>
                    <span class="activity-title">{html.escape(event.headline)}</span>
                    <span class="activity-detail">{html.escape(event.detail)}</span>
                  </span>
                </div>
                """,
                unsafe_allow_html=True,
            )
            with st.expander(f"Technical record #{event.seq}", expanded=False):
                st.json(event.technical_payload)


def render_page() -> None:
    st.set_page_config(
        page_title="HermanoAgents Playback",
        page_icon="💬",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(STYLES, unsafe_allow_html=True)
    case = st.radio(
        "Playback case",
        tuple(SCENARIO_PATHS),
        horizontal=True,
        key="playback_case",
    )
    playback = load_playback(case)
    render_sidebar(playback)

    st.markdown(
        f"""
        <header class="channel-header">
          <span class="channel-hash">#</span>
          <span class="channel-name">project-x</span>
          <span class="channel-divider"></span>
          <span class="channel-topic">
            Chat playback · fictional participants · {playback.maximum_seq} causal events
          </span>
          <span class="sandbox-badge">SANDBOX</span>
        </header>
        """,
        unsafe_allow_html=True,
    )

    playback_key = f"playback_seq_{playback.offer_kind}"
    if playback_key not in st.session_state:
        st.session_state[playback_key] = playback.maximum_seq
    st.markdown('<div class="playback-label">PLAYBACK POSITION</div>', unsafe_allow_html=True)
    st.slider(
        "Playback position",
        min_value=1,
        max_value=playback.maximum_seq,
        key=playback_key,
        label_visibility="collapsed",
    )
    through_seq = int(st.session_state[playback_key])
    render_activity(playback, through_seq)

    allocation_visible = any(
        event.kind == "conductor.allocation_recorded"
        for event in playback.visible_events(through_seq)
    )
    if allocation_visible:
        grantees = [participant for participant in playback.participants if participant.granted]
        if playback.offer_kind == "new_thread":
            initiator = grantees[0]
            interested_elsewhere = [
                participant.display_name
                for participant in playback.participants
                if participant.decision == "bid" and not participant.granted
            ]
            policy_icon = "1"
            policy_title = "Single-initiator new topic"
            policy_detail = (
                f"{initiator.display_name} had the strongest bid "
                f"({initiator.strength:.2f}) and alone received the floor. "
                f"{', '.join(interested_elsewhere)} expressed interest internally "
                "but cannot open a second message."
            )
        else:
            names = " and ".join(participant.display_name for participant in grantees)
            policy_icon = str(len(grantees))
            policy_title = "Concurrent replies on an ongoing thread"
            policy_detail = (
                f"{names} each received an independent soft grant. "
                "Both began from frozen thread context, so either may finish first "
                "and both messages may appear."
            )
        st.markdown(
            f"""
            <div class="floor-policy-card">
              <span class="floor-policy-icon">{html.escape(policy_icon)}</span>
              <span>
                <strong>{html.escape(policy_title)}</strong>
                <span>{html.escape(policy_detail)}</span>
              </span>
            </div>
            """,
            unsafe_allow_html=True,
        )

    source_kicker = (
        "SCOUT FEED · AUTHORIZED DUMMY SOURCE"
        if playback.offer_kind == "new_thread"
        else f"ONGOING THREAD · {playback.thread_id}"
    )
    st.markdown(
        f"""
        <div class="source-card">
          <div class="source-kicker">{html.escape(source_kicker)}</div>
          <div class="source-title">{html.escape(playback.title)}</div>
          <div class="source-summary">{html.escape(playback.summary)}</div>
        </div>
        <div class="date-divider"><span>July 25, 2026</span></div>
        """,
        unsafe_allow_html=True,
    )

    messages = playback.visible_messages(through_seq)
    if messages:
        for message in messages:
            render_message(message)
    else:
        st.markdown(
            """
            <div class="quiet-state">
              <div class="quiet-icon">•••</div>
              <div>
                <strong>No messages yet</strong>
                <span>The room is deciding whether anyone wants to speak.</span>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.markdown(
        """
        <div class="composer">
          <span class="composer-plus">+</span>
          <span>Playback only — simulated messages are read-only</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


STYLES = """
<style>
:root {
  --discord-bg: #313338;
  --discord-panel: #2b2d31;
  --discord-deep: #1e1f22;
  --discord-hover: #35373c;
  --discord-text: #f2f3f5;
  --discord-muted: #949ba4;
  --discord-blue: #5865f2;
  --discord-green: #23a559;
  --discord-border: rgba(255,255,255,.08);
}
html, body, [data-testid="stAppViewContainer"] { background: var(--discord-bg); }
[data-testid="stAppViewContainer"] > .main { background: var(--discord-bg); }
[data-testid="stHeader"], [data-testid="stToolbar"], #MainMenu, footer { display: none; }
[data-testid="stMainBlockContainer"] {
  max-width: 1100px;
  padding: 1.25rem 2.3rem 3rem;
}
section[data-testid="stSidebar"] {
  width: 270px !important;
  background: var(--discord-panel);
  border-right: 1px solid var(--discord-deep);
}
section[data-testid="stSidebar"] [data-testid="stSidebarContent"] {
  padding: .85rem .65rem;
}
.server-header { display:flex; align-items:center; gap:12px; padding:10px 8px 19px; border-bottom:1px solid var(--discord-border); }
.server-icon { width:40px; height:40px; display:grid; place-items:center; border-radius:14px; color:white; background:var(--discord-blue); font-weight:800; }
.server-name { color:var(--discord-text); font-weight:750; line-height:1.15; }
.server-subtitle { color:var(--discord-muted); font-size:12px; margin-top:3px; }
.sidebar-label { color:#949ba4; font-size:11px; font-weight:800; letter-spacing:.06em; padding:18px 10px 7px; }
.channel { color:#949ba4; padding:7px 10px; margin:2px 0; border-radius:4px; font-weight:600; }
.channel span { font-size:20px; margin-right:7px; font-weight:400; }
.channel.active { background:#404249; color:#fff; }
.member-label { margin-top:14px; }
.member { display:flex; gap:10px; align-items:center; padding:7px 10px; border-radius:5px; }
.member-avatar { width:30px; height:30px; border-radius:50%; color:#fff; display:grid; place-items:center; font-size:13px; font-weight:800; }
.member-name, .member-status { display:block; line-height:1.15; }
.member-name { color:#dbdee1; font-size:14px; font-weight:650; }
.member-status { color:#80848e; font-size:11px; margin-top:3px; }
.channel-header { min-height:45px; display:flex; align-items:center; gap:9px; border-bottom:1px solid var(--discord-deep); margin:-1.25rem -2.3rem 1rem; padding:0 2.3rem; box-shadow:0 1px 2px rgba(0,0,0,.2); }
.channel-hash { color:#80848e; font-size:25px; }
.channel-name { color:var(--discord-text); font-weight:750; }
.channel-divider { height:22px; width:1px; background:var(--discord-border); margin:0 4px; }
.channel-topic { color:#b5bac1; font-size:13px; flex:1; }
.sandbox-badge { color:#c7d2fe; background:rgba(88,101,242,.18); border:1px solid rgba(88,101,242,.35); padding:3px 8px; border-radius:999px; font-size:10px; font-weight:800; letter-spacing:.08em; }
.playback-label { color:#949ba4; font-size:10px; font-weight:800; letter-spacing:.09em; margin-top:4px; }
[data-testid="stRadio"] { margin:-2px 0 9px; }
[data-testid="stRadio"] label { color:var(--discord-text); }
[data-testid="stSlider"] { margin-top:-7px; margin-bottom:-5px; }
.now-card { border:1px solid var(--discord-border); border-left:3px solid var(--discord-blue); background:#2b2d31; padding:12px 14px; border-radius:5px; margin-bottom:10px; }
.category-message { border-left-color:var(--discord-green); }
.category-decision { border-left-color:#f0b232; }
.category-generation { border-left-color:#eb459e; }
.now-eyebrow { color:#949ba4; font-size:10px; font-weight:800; letter-spacing:.08em; }
.now-title { color:#f2f3f5; font-size:15px; font-weight:750; margin-top:3px; }
.now-detail { color:#b5bac1; font-size:13px; margin-top:3px; }
.floor-policy-card { display:flex; align-items:center; gap:12px; background:rgba(35,165,89,.10); border:1px solid rgba(35,165,89,.28); color:#b5bac1; border-radius:6px; padding:10px 13px; margin:10px 0 14px; font-size:12px; }
.floor-policy-card strong, .floor-policy-card span span { display:block; }
.floor-policy-card strong { color:#dcfce7; font-size:13px; margin-bottom:2px; }
.floor-policy-icon { flex:0 0 30px; height:30px; display:grid; place-items:center; border-radius:50%; color:white; background:var(--discord-green); font-size:14px; font-weight:850; }
.source-card { border-left:4px solid var(--discord-blue); background:#2b2d31; padding:14px 16px; border-radius:4px; margin:18px 0 20px; max-width:720px; }
.source-kicker { color:#a5b4fc; font-size:10px; font-weight:850; letter-spacing:.08em; }
.source-title { color:#fff; font-size:17px; font-weight:750; margin-top:6px; }
.source-summary { color:#b5bac1; font-size:13px; margin-top:4px; }
.date-divider { border-top:1px solid var(--discord-border); height:1px; text-align:center; margin:20px 0 18px; }
.date-divider span { position:relative; top:-10px; background:var(--discord-bg); padding:0 10px; color:#949ba4; font-size:11px; font-weight:650; }
.discord-message { display:flex; gap:14px; padding:9px 10px; margin:0 -10px; border-radius:4px; }
.discord-message:hover { background:rgba(0,0,0,.06); }
.avatar { flex:0 0 42px; height:42px; border-radius:50%; color:white; display:grid; place-items:center; font-size:18px; font-weight:800; }
.message-body { min-width:0; flex:1; }
.reply-context { color:#949ba4; font-size:11px; margin-bottom:2px; }
.message-meta { display:flex; align-items:baseline; gap:8px; }
.author { color:#fff; font-size:15px; font-weight:750; }
.timestamp { color:#949ba4; font-size:10px; }
.message-text { color:#dbdee1; font-size:15px; line-height:1.45; margin-top:2px; }
.provenance-row { margin-top:7px; }
.provenance-pill { display:inline-block; color:#a7f3d0; background:rgba(35,165,89,.13); border:1px solid rgba(35,165,89,.28); border-radius:999px; font-size:10px; padding:2px 7px; margin-right:5px; }
.quiet-state { display:flex; align-items:center; gap:13px; color:#b5bac1; padding:20px 14px; border:1px dashed rgba(255,255,255,.12); border-radius:7px; }
.quiet-state strong, .quiet-state span { display:block; }
.quiet-state strong { color:#f2f3f5; }
.quiet-state span { font-size:13px; margin-top:3px; }
.quiet-icon { background:#404249; border-radius:50%; width:42px; height:42px; display:grid; place-items:center; color:#b5bac1; font-weight:800; }
.composer { margin-top:25px; height:46px; border-radius:8px; background:#383a40; color:#949ba4; display:flex; align-items:center; padding:0 15px; font-size:13px; }
.composer-plus { width:24px; height:24px; background:#b5bac1; color:#383a40; display:grid; place-items:center; border-radius:50%; margin-right:12px; font-size:18px; font-weight:800; }
.activity-row { display:flex; gap:11px; padding:7px 2px; border-bottom:1px solid rgba(255,255,255,.05); }
.activity-seq { color:#80848e; font-family:monospace; font-size:11px; padding-top:2px; }
.activity-title, .activity-detail { display:block; }
.activity-title { color:#dbdee1; font-size:13px; font-weight:700; }
.activity-detail { color:#949ba4; font-size:11px; margin-top:2px; }
@media (max-width: 760px) {
  [data-testid="stMainBlockContainer"] { padding:1rem 1rem 2rem; }
  .channel-header { margin:-1rem -1rem 1rem; padding:0 1rem; }
  .channel-topic { display:none; }
}
</style>
"""


if __name__ == "__main__":
    render_page()
