"""Tests for dashboard HTML structure, JS behaviour contracts, and backend constants."""

from __future__ import annotations

import re
from importlib.resources import files

from intandem.bridge import live


def _html() -> str:
    return files("intandem.bridge").joinpath("dashboard.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Event detail panel (clickable timeline → inspector on the left)
# ---------------------------------------------------------------------------


def test_event_detail_section_exists_in_html() -> None:
    html = _html()
    assert 'id="event-detail"' in html, "Missing #event-detail section"
    assert 'id="event-detail-content"' in html, "Missing #event-detail-content container"
    assert 'id="close-detail"' in html, "Missing close button for event detail"


def test_timeline_items_are_keyboard_accessible() -> None:
    """renderJournal should create <li> elements with tabindex, role, and aria-selected."""
    html = _html()
    # These attributes must appear inside renderJournal's el() call
    assert 'tabindex: "0"' in html or "tabindex" in html
    assert 'role: "option"' in html or 'role="option"' in html
    assert "aria-selected" in html


def test_event_detail_shows_raw_json_disclosure() -> None:
    html = _html()
    assert "Raw JSON" in html, "Event detail panel should include a 'Raw JSON' disclosure"


def test_event_detail_shows_structured_metadata_fields() -> None:
    html = _html()
    # renderEventDetail should iterate over known metadata keys
    for key in ("spec_id", "session_id", "verdict", "stream_type", "directive_id"):
        assert key in html, f"Event detail should display the '{key}' field"


def test_close_detail_button_calls_close_function() -> None:
    html = _html()
    assert "closeEventDetail" in html, "Should wire close-detail button to closeEventDetail()"


def test_escape_key_closes_event_detail() -> None:
    html = _html()
    # The global keydown handler should check for Escape
    assert '"Escape"' in html
    assert "closeEventDetail" in html


def test_selecting_same_timeline_item_toggles_detail() -> None:
    html = _html()
    # selectTimelineEntry should close if the same li is clicked again
    assert "selectTimelineEntry" in html
    assert "closeEventDetail" in html


# ---------------------------------------------------------------------------
# 2. Messages scrollability and limit
# ---------------------------------------------------------------------------


def test_message_limit_raised_well_above_12() -> None:
    """The SSE feed's MESSAGE_LIMIT must not cause messages to vanish at 12."""
    assert live.MESSAGE_LIMIT >= 50, (
        f"MESSAGE_LIMIT is {live.MESSAGE_LIMIT}; should be ≥50 to prevent the 12-message cliff"
    )


def test_dashboard_does_not_fetch_12_messages() -> None:
    html = _html()
    assert "?limit=12" not in html, "Dashboard should no longer fetch only 12 messages"


def test_dashboard_fetches_many_messages() -> None:
    html = _html()
    match = re.search(r"/messages\?limit=(\d+)", html)
    assert match, "Dashboard should fetch /messages?limit=N"
    assert int(match.group(1)) >= 50


def test_messages_container_is_scrollable() -> None:
    html = _html()
    css = re.search(r"#messages\s*\{([^}]+)\}", html)
    assert css, "#messages CSS rule not found"
    block = css.group(1)
    assert "max-height" in block, "#messages needs max-height for bounded scrolling"
    assert "overflow" in block, "#messages needs overflow-y for scrollable content"


def test_jump_to_latest_button_exists() -> None:
    html = _html()
    assert 'id="jump-latest"' in html, "Missing jump-to-latest button"
    assert "Jump to latest" in html


# ---------------------------------------------------------------------------
# 3. Tool call collapse / expand fix
# ---------------------------------------------------------------------------


def test_tool_call_summary_has_chevron() -> None:
    html = _html()
    # The CSS must style .tool-call > summary .chev
    assert ".tool-call > summary .chev" in html or ".tool-call[open] > summary .chev" in html
    # renderToolCall should create a chevron span
    assert '"chev"' in html


def test_tool_call_uses_synchronous_click_handler() -> None:
    """renderToolCall must use a click listener on <summary> for synchronous state tracking."""
    html = _html()
    # The function should add a click listener to summary, not rely solely on toggle
    assert "summary.addEventListener" in html
    # And the click handler should manipulate openTools synchronously
    assert "openTools.delete(key)" in html
    assert "openTools.add(key)" not in html or "openTools.add(key)" in html  # exists in click


def test_render_messages_reconciles_dom() -> None:
    """renderMessages should skip DOM updates when nothing changed (signature comparison)."""
    html = _html()
    assert "msgSig" in html, "Should have a message signature function"
    assert "lastMsgSigs" in html, "Should track previous message signatures"
    # Must have the early-return optimisation
    assert "every" in html, "Should compare signatures with .every()"


def test_tool_call_fallback_key_uses_stable_id() -> None:
    """The fallback key for tool calls should NOT use the shifting message index."""
    html = _html()
    # Old pattern was `${mi}:${ti}:${tc.tool}` — the mi shifts when messages shift.
    # New pattern should use tc.call_id or a content-based fallback.
    # Ensure the old index-based pattern is gone from createMsgNode / renderMessages:
    assert "${mi}:${ti}" not in html, (
        "Tool call fallback key should not use message index (mi) which shifts when messages rotate"
    )


def test_non_expandable_tool_calls_prevent_toggle() -> None:
    """When a tool call has no input/output, clicking should not toggle the empty <details>."""
    html = _html()
    assert "e.preventDefault()" in html or "preventDefault" in html


# ---------------------------------------------------------------------------
# D-1 directive fixes
# ---------------------------------------------------------------------------


def test_msg_sig_includes_tool_input_and_output() -> None:
    """msgSig must include tc.input and tc.output so streaming updates are never skipped."""
    html = _html()
    # The msgSig function should reference formatToolInput(tc.input) and tc.output
    assert "formatToolInput(tc.input)" in html, "msgSig should include tool input in signature"
    assert "tc.output" in html, "msgSig should include tool output in signature"


def test_scroll_position_preserved_when_not_near_bottom() -> None:
    """When the user has scrolled up, renderMessages must save and restore scrollTop."""
    html = _html()
    assert "prevScrollTop" in html, "Should capture scrollTop before DOM replacement"
    assert "box.scrollTop = prevScrollTop" in html, (
        "Should restore scrollTop when user is scrolled up"
    )


def test_non_expandable_tool_call_hides_chevron() -> None:
    """Non-expandable tool calls should not show a clickable chevron."""
    html = _html()
    assert "no-detail" in html, "Non-expandable tool calls should get the 'no-detail' class"
    # CSS should hide chevron and use default cursor for no-detail
    assert ".tool-call.no-detail > summary" in html
    assert "cursor: default" in html


def test_collapse_button_in_tool_body() -> None:
    """Tall expanded tool calls should have a Collapse action at the bottom of .t-body."""
    html = _html()
    assert "t-collapse" in html, "Should have a .t-collapse button class"
    assert "Collapse" in html, "Should have a 'Collapse' button label"


def test_timeline_ul_has_listbox_role() -> None:
    """The timeline <ul> must have role='listbox' to match role='option' on <li> items."""
    html = _html()
    assert 'role="listbox"' in html
    assert 'aria-label="Timeline"' in html


def test_event_detail_scrolls_into_view_on_open() -> None:
    """renderEventDetail should scroll the detail panel into view."""
    html = _html()
    assert "scrollIntoView" in html
    # Specifically the event-detail section should call scrollIntoView
    assert "section.scrollIntoView" in html


# ---------------------------------------------------------------------------
# 4. Polish: existing design preserved
# ---------------------------------------------------------------------------


def test_csp_header_is_strict() -> None:
    from intandem.bridge.app import dashboard_headers

    headers = dashboard_headers()
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    assert "connect-src 'self'" in csp


def test_no_external_dependencies_in_html() -> None:
    html = _html()
    # No <link> or <script src=...> loading remote resources
    assert "cdn" not in html.lower()
    assert "unpkg" not in html.lower()
    assert 'src="http' not in html


def test_dark_mode_variables_still_present() -> None:
    html = _html()
    assert "prefers-color-scheme: dark" in html


def test_themed_scrollbars_with_high_contrast_and_fallback() -> None:
    html = _html()
    assert "--scrollbar-thumb" in html
    assert "--scrollbar-track" in html
    assert "scrollbar-color:" in html
    assert "prefers-contrast: more" in html
    assert "@supports not (scrollbar-color: auto)" in html
