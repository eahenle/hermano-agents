# ruff: noqa: E501
"""Discord-style HermanoAgents sandbox playback."""

from __future__ import annotations

import html
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import streamlit as st

from hermano_agents.codex_model import (
    CodexModelConfig,
    CodexPersonaModel,
    CodexStructuredClient,
)
from hermano_agents.live_chat import (
    LiveBot,
    LiveBotResult,
    LiveChatAgent,
    LiveChatMessage,
    select_bot_followup,
    select_room_result,
)
from hermano_agents.playback import (
    Playback,
    PlaybackMessage,
    PlaybackReaction,
    build_playback,
)
from hermano_agents.sandbox import DummySandboxRunner, load_dummy_scenario

DATA_DIRECTORY = Path(__file__).parent / "src" / "hermano_agents" / "data"
SCENARIO_PATHS = {
    "New topic": DATA_DIRECTORY / "dummy-sandbox.json",
    "Ongoing thread": DATA_DIRECTORY / "dummy-reactive-sandbox.json",
}
AVATAR_COLORS = {
    "human_you": "#F0B232",
    "bot_a": "#5865F2",
    "bot_b": "#EB459E",
    "hermano_ana": "#5865F2",
    "hermano_ben": "#3BA55D",
    "hermano_cam": "#EB459E",
}
LIVE_BOTS = (
    LiveBot(
        bot_id="bot_a",
        display_name="Bot A",
        character_notes=(
            "You are the Scout: imaginative, warm, and socially curious. You look for surprising "
            "possibilities, human texture, and small playful experiments. Your voice is informal "
            "and vivid; you often ask one pointed question. Do not turn ideas into risk registers, "
            "budgets, or process checklists unless explicitly asked. Join selectively: curiosity "
            "is your reason to speak, not mere competence."
        ),
    ),
    LiveBot(
        bot_id="bot_b",
        display_name="Bot B",
        character_notes=(
            "You are the Auditor: terse, skeptical, and operationally minded. You test assumptions, "
            "name concrete failure modes, and prefer decision criteria over brainstorming. Lead "
            "with the constraint or disagreement instead of encouragement. Rarely ask broad "
            "questions; do not use cheerleading, whimsy, or emojis. Join selectively when a claim "
            "needs pressure-testing or a practical decision is blocked."
        ),
    ),
)
DEFAULT_LIVE_REPLY_TARGET = "Room · most interested bot speaks"
LIVE_REPLY_TARGETS = {
    DEFAULT_LIVE_REPLY_TARGET: (),
    "Reply directly to Bot A": ("bot_a",),
    "Reply directly to Bot B": ("bot_b",),
    "Ask both bots explicitly": ("bot_a", "bot_b"),
}


def load_playback(case: str = "New topic", *, provider: str = "dummy") -> Playback:
    scenario = load_dummy_scenario(SCENARIO_PATHS[case])
    model_factory = None
    if provider == "codex":
        config = CodexModelConfig()
        client = CodexStructuredClient(config)
        model_factory = partial(
            CodexPersonaModel,
            client=client,
            model_version=config.model,
        )
    elif provider != "dummy":
        raise ValueError(f"unknown playback provider {provider!r}")
    with DummySandboxRunner(scenario, model_factory=model_factory) as runner:
        return build_playback(runner.run(), scenario)


def message_markup(
    message: PlaybackMessage,
    reactions: tuple[PlaybackReaction, ...] = (),
) -> str:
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
    reaction_markup = "".join(
        '<span class="reaction-pill">'
        f"{html.escape(reaction.reaction)} "
        f"<span>{html.escape(reaction.display_name)}</span>"
        "</span>"
        for reaction in reactions
    )
    reaction_row = (
        f'<div class="message-reactions">{reaction_markup}</div>' if reaction_markup else ""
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
        f"{reaction_row}"
        "</div>"
        "</article>"
    )


def render_message(
    message: PlaybackMessage,
    reactions: tuple[PlaybackReaction, ...] = (),
) -> None:
    st.markdown(message_markup(message, reactions), unsafe_allow_html=True)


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


def live_message_markup(
    message: LiveChatMessage,
    history: tuple[LiveChatMessage, ...] = (),
) -> str:
    color = AVATAR_COLORS.get(message.author_id, "#5865F2")
    avatar_label = {
        "human_you": "Y",
        "bot_a": "A",
        "bot_b": "B",
    }.get(message.author_id, message.author_name[0].upper())
    reply_context = ""
    if message.reply_to_id:
        replied_to = next(
            (item for item in history if item.message_id == message.reply_to_id),
            None,
        )
        if replied_to:
            excerpt = replied_to.text if len(replied_to.text) <= 72 else f"{replied_to.text[:69]}…"
            reply_context = (
                '<div class="reply-context">↳ replying to '
                f"{html.escape(replied_to.author_name)} · "
                f"{html.escape(excerpt)}</div>"
            )
            other_addressees = [
                {"human_you": "You", "bot_a": "Bot A", "bot_b": "Bot B"}.get(target, target)
                for target in message.addressed_to
                if target != replied_to.author_id
            ]
            if other_addressees:
                reply_context = reply_context.replace(
                    "</div>",
                    f" · asks {html.escape(' and '.join(other_addressees))}</div>",
                )
    elif message.addressed_to:
        names = [
            {"human_you": "You", "bot_a": "Bot A", "bot_b": "Bot B"}.get(target, target)
            for target in message.addressed_to
        ]
        reply_context = (
            f'<div class="reply-context">→ addressed to {html.escape(" and ".join(names))}</div>'
        )
    return (
        '<article class="discord-message">'
        f'<div class="avatar" style="background:{color}">'
        f"{html.escape(avatar_label)}"
        "</div>"
        '<div class="message-body">'
        f"{reply_context}"
        '<div class="message-meta">'
        f'<span class="author">{html.escape(message.author_name)}</span>'
        '<span class="timestamp">'
        f"{message.emitted_at.strftime('%-I:%M:%S %p')} UTC"
        "</span>"
        "</div>"
        f'<div class="message-text">{html.escape(message.text)}</div>'
        "</div>"
        "</article>"
    )


def render_live_sidebar() -> None:
    members = (
        ("human_you", "You", "here now"),
        ("bot_a", "Bot A", "Scout · curious explorer"),
        ("bot_b", "Bot B", "Auditor · skeptical operator"),
    )
    with st.sidebar:
        st.markdown(
            """
            <div class="server-header">
              <div class="server-icon">H</div>
              <div>
                <div class="server-name">Hermano Lab</div>
                <div class="server-subtitle">Three-person live room</div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sidebar-label">TEXT CHANNELS</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="channel active"><span>#</span> live-lab</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="sidebar-label member-label">MEMBERS</div>', unsafe_allow_html=True)
        for participant_id, name, status in members:
            color = AVATAR_COLORS[participant_id]
            avatar_label = {"human_you": "Y", "bot_a": "A", "bot_b": "B"}[participant_id]
            st.markdown(
                f"""
                <div class="member">
                  <span class="member-avatar" style="background:{color}">
                    {avatar_label}
                  </span>
                  <span>
                    <span class="member-name">{html.escape(name)}</span>
                    <span class="member-status">{html.escape(status)}</span>
                  </span>
                </div>
                """,
                unsafe_allow_html=True,
            )


def _live_history() -> list[LiveChatMessage]:
    return [
        LiveChatMessage.from_dict(value) for value in st.session_state.get("live_chat_messages", [])
    ]


def _store_live_history(messages: list[LiveChatMessage]) -> None:
    st.session_state["live_chat_messages"] = [message.as_dict() for message in messages]


def _run_live_bot(
    bot: LiveBot,
    history: tuple[LiveChatMessage, ...],
    trigger_message_id: str,
    participation_mode: str,
) -> LiveBotResult:
    client = CodexStructuredClient(CodexModelConfig())
    return LiveChatAgent(bot, client).respond(
        history,
        trigger_message_id=trigger_message_id,
        participation_mode=participation_mode,
    )


def _latest_message_from(
    history: list[LiveChatMessage],
    author_id: str,
) -> LiveChatMessage | None:
    return next(
        (message for message in reversed(history) if message.author_id == author_id),
        None,
    )


def render_live_room() -> None:
    render_live_sidebar()
    st.markdown(
        """
        <header class="channel-header">
          <span class="channel-hash">#</span>
          <span class="channel-name">live-lab</span>
          <span class="channel-divider"></span>
          <span class="channel-topic">
            You + Bot A + Bot B · shared live context
          </span>
          <span class="sandbox-badge">LIVE · SESSION ONLY</span>
        </header>
        """,
        unsafe_allow_html=True,
    )
    left, right = st.columns([1, 4])
    with left:
        if st.button("Reset room", use_container_width=True):
            st.session_state.pop("live_chat_messages", None)
            st.session_state.pop("live_chat_notice", None)
            st.session_state.pop("live_reply_target", None)
            st.session_state.pop("reset_live_reply_target", None)
            st.rerun()
    with right:
        st.caption(
            "Room messages grant one floor to the most interested bot; direct replies summon only "
            "their target; “Ask both” permits concurrent answers. A bot may selectively follow up "
            "on the other bot. This transcript lives only in this in-memory browser session—no "
            "database, file, cache, or automatic save."
        )

    history = _live_history()
    if not history:
        st.markdown(
            """
            <div class="quiet-state">
              <div class="quiet-icon">You</div>
              <div>
                <strong>Kick off the conversation</strong>
                <span>Your first message becomes shared context for Bot A and Bot B.</span>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    frozen_render_history = tuple(history)
    for message in history:
        st.markdown(
            live_message_markup(message, frozen_render_history),
            unsafe_allow_html=True,
        )

    notice = st.session_state.pop("live_chat_notice", None)
    if notice:
        st.caption(notice)

    if st.session_state.pop("reset_live_reply_target", False):
        st.session_state["live_reply_target"] = DEFAULT_LIVE_REPLY_TARGET
    reply_target_label = st.selectbox(
        "Reply target",
        tuple(LIVE_REPLY_TARGETS),
        key="live_reply_target",
        help=(
            "Room selects the most interested bot. Direct replies invoke only that bot. "
            "Choose Ask both only when you want two concurrent answers."
        ),
    )
    prompt = st.chat_input("Write to the room")
    if not prompt:
        return

    addressed_to = LIVE_REPLY_TARGETS[reply_target_label]
    reply_to_id = None
    if len(addressed_to) == 1:
        replied_to = _latest_message_from(history, addressed_to[0])
        reply_to_id = replied_to.message_id if replied_to else None
    human_message = LiveChatMessage(
        author_id="human_you",
        author_name="You",
        text=prompt,
        emitted_at=datetime.now(timezone.utc),
        reply_to_id=reply_to_id,
        addressed_to=addressed_to,
    )
    history.append(human_message)
    _store_live_history(history)
    st.markdown(
        live_message_markup(human_message, tuple(history)),
        unsafe_allow_html=True,
    )

    if not addressed_to:
        eligible_bots = LIVE_BOTS
        participation_mode = "room_bid"
    elif len(addressed_to) == 2:
        eligible_bots = LIVE_BOTS
        participation_mode = "explicit_both"
    else:
        eligible_bots = tuple(bot for bot in LIVE_BOTS if bot.bot_id in addressed_to)
        participation_mode = "direct_reply"

    placeholders = {bot.bot_id: st.empty() for bot in eligible_bots}
    for bot in eligible_bots:
        placeholders[bot.bot_id].caption(f"{bot.display_name} is deciding…")

    frozen_history = tuple(history)
    completed_results: list[LiveBotResult] = []
    passes: list[str] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="hermano-live") as executor:
        pending = {
            executor.submit(
                _run_live_bot,
                bot,
                frozen_history,
                human_message.message_id,
                participation_mode,
            ): bot
            for bot in eligible_bots
        }
        for future in as_completed(pending):
            bot = pending[future]
            try:
                result = future.result()
            except Exception as error:  # Streamlit must preserve the other bot's result.
                failures.append(f"{bot.display_name}: {error}")
                placeholders[bot.bot_id].error(f"{bot.display_name} could not respond.")
                continue
            if result.message is None:
                passes.append(bot.display_name)
                placeholders[bot.bot_id].caption(f"{bot.display_name} stayed quiet.")
                continue
            completed_results.append(result)

    if participation_mode == "room_bid":
        selected = select_room_result(completed_results)
        primary_results = [selected] if selected else []
        for result in completed_results:
            if result is not selected:
                passes.append(result.bot.display_name)
                placeholders[result.bot.bot_id].caption(
                    f"{result.bot.display_name} left the floor open."
                )
    else:
        primary_results = completed_results

    primary_messages = [
        result.message
        for result in primary_results
        if result is not None and result.message is not None
    ]
    for message in primary_messages:
        placeholders[message.author_id].markdown(
            live_message_markup(message, tuple(history)),
            unsafe_allow_html=True,
        )
        history.append(message)

    primary_result: LiveBotResult | None = None
    if len(primary_messages) == 1:
        primary = primary_messages[0]
        primary_result = next(
            result for result in primary_results if result is not None and result.message is primary
        )

    should_offer_followup = primary_result is not None and (
        participation_mode != "explicit_both" or primary_result.requests_other_bot_reply
    )
    if should_offer_followup:
        assert primary_result is not None
        assert primary_result.message is not None
        primary = primary_result.message
        followup_bot = next(bot for bot in LIVE_BOTS if bot.bot_id != primary.author_id)
        followup_placeholder = st.empty()
        followup_placeholder.caption(
            f"{followup_bot.display_name} is considering {primary.author_name}'s message…"
        )
        try:
            followup = _run_live_bot(
                followup_bot,
                tuple(history),
                primary.message_id,
                ("bot_direct_reply" if primary_result.requests_other_bot_reply else "bot_followup"),
            )
        except Exception as error:
            failures.append(f"{followup_bot.display_name}: {error}")
            followup_placeholder.error(f"{followup_bot.display_name} could not consider a reply.")
        else:
            selected_followup = select_bot_followup(
                followup,
                directly_invited=primary_result.requests_other_bot_reply,
            )
            if selected_followup and selected_followup.message:
                followup_placeholder.markdown(
                    live_message_markup(selected_followup.message, tuple(history)),
                    unsafe_allow_html=True,
                )
                history.append(selected_followup.message)
            else:
                passes.append(followup_bot.display_name)
                followup_placeholder.caption(f"{followup_bot.display_name} did not interrupt.")

    _store_live_history(history)
    notices: list[str] = []
    if passes:
        quiet_bots = list(dict.fromkeys(passes))
        if len(quiet_bots) == 1:
            notices.append(f"{quiet_bots[0]} chose not to add another message.")
        else:
            notices.append(f"{' and '.join(quiet_bots)} chose not to add another message.")
    if failures:
        notices.append(" · ".join(failures))
    if notices:
        st.session_state["live_chat_notice"] = " ".join(notices)
    st.session_state["reset_live_reply_target"] = True
    st.rerun()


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


def render_metrics(playback: Playback) -> None:
    metrics = playback.metrics
    st.markdown(
        (
            '<div class="metrics-grid">'
            f"<div><strong>{metrics.offer_count}</strong><span>offers</span></div>"
            f"<div><strong>{metrics.grant_count}</strong><span>grants</span></div>"
            f"<div><strong>{metrics.message_count}</strong><span>messages</span></div>"
            f"<div><strong>{metrics.reaction_count}</strong><span>reactions</span></div>"
            f"<div><strong>{metrics.crossed_completion_count}</strong>"
            "<span>crossed completions</span></div>"
            "</div>"
        ),
        unsafe_allow_html=True,
    )
    names = {
        participant.hermano_id: participant.display_name for participant in playback.participants
    }
    for participant in metrics.participants:
        if participant.hermano_id not in names:
            continue
        st.markdown(
            (
                '<div class="metric-participant">'
                f"<strong>{html.escape(names[participant.hermano_id])}</strong>"
                f"<span>{participant.offers_received} offers · "
                f"{participant.bids} bids · {participant.passes} passes · "
                f"{participant.grants} grants · {participant.messages} messages · "
                f"{participant.reactions} reactions</span>"
                "</div>"
            ),
            unsafe_allow_html=True,
        )


def render_page() -> None:
    st.set_page_config(
        page_title="HermanoAgents Playback",
        page_icon="💬",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.markdown(STYLES, unsafe_allow_html=True)
    experience = st.selectbox(
        "Experience",
        ("Playback lab", "Live room"),
        key="experience",
    )
    if experience == "Live room":
        render_live_room()
        return
    case = st.radio(
        "Playback case",
        tuple(SCENARIO_PATHS),
        horizontal=True,
        key="playback_case",
    )
    inference_source = st.radio(
        "Inference source",
        ("Deterministic fixture", "Live Codex"),
        horizontal=True,
        key="inference_source",
        help=(
            "Live Codex uses fictional personas with GPT-5.6-terra at medium "
            "reasoning effort. It may take about a minute."
        ),
    )
    if inference_source == "Live Codex":
        live_key = f"live_codex_playback:{case}"
        if st.button(
            "Generate fictional playback",
            type="primary",
            use_container_width=False,
        ):
            with st.spinner("The fictional participants are deciding whether to speak…"):
                st.session_state[live_key] = load_playback(case, provider="codex")
        if live_key not in st.session_state:
            st.info(
                "Generate once to create a live playback. The result stays in this "
                "Streamlit session, so slider changes and source reloads do not rerun Codex."
            )
            return
        playback = st.session_state[live_key]
        source_badge = "LIVE CODEX"
    else:
        playback = load_playback(case)
        source_badge = "FIXTURE"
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
          <span class="sandbox-badge">{source_badge}</span>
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
    if through_seq == playback.maximum_seq:
        with st.expander("Evaluation metrics", expanded=False):
            render_metrics(playback)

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
    reactions = playback.visible_reactions(through_seq)
    if messages:
        for message in messages:
            render_message(
                message,
                tuple(
                    reaction
                    for reaction in reactions
                    if reaction.target_message_id == message.message_id
                ),
            )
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
.category-reaction { border-left-color:#f0b232; }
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
.message-reactions { margin-top:5px; }
.reaction-pill { display:inline-block; color:#dbdee1; background:#2b2d31; border:1px solid rgba(255,255,255,.14); border-radius:7px; font-size:13px; padding:2px 7px; margin-right:5px; }
.reaction-pill span { color:#949ba4; font-size:10px; margin-left:2px; }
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
.metrics-grid { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:8px; margin-bottom:12px; }
.metrics-grid div { background:#2b2d31; border:1px solid var(--discord-border); border-radius:5px; padding:9px; text-align:center; }
.metrics-grid strong, .metrics-grid span { display:block; }
.metrics-grid strong { color:#f2f3f5; font-size:18px; }
.metrics-grid span { color:#949ba4; font-size:10px; margin-top:2px; }
.metric-participant { display:flex; justify-content:space-between; gap:12px; border-bottom:1px solid var(--discord-border); padding:6px 2px; }
.metric-participant strong { color:#dbdee1; font-size:12px; }
.metric-participant span { color:#949ba4; font-size:11px; text-align:right; }
@media (max-width: 760px) {
  [data-testid="stMainBlockContainer"] { padding:1rem 1rem 2rem; }
  .channel-header { margin:-1rem -1rem 1rem; padding:0 1rem; }
  .channel-topic { display:none; }
  .metrics-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
}
</style>
"""


if __name__ == "__main__":
    render_page()
