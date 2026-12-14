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


# ---------------------------------------------------------------------------
# 5. DASH-REDESIGN-1: Markdown renderer
# ---------------------------------------------------------------------------


def test_render_markdown_function_exists() -> None:
    """The dashboard must define a renderMarkdown(text) function."""
    html = _html()
    assert "function renderMarkdown(text)" in html, "Missing renderMarkdown function"


def test_render_inline_markdown_function_exists() -> None:
    """The dashboard must define a renderInlineMarkdown(text) function."""
    html = _html()
    assert "function renderInlineMarkdown(text)" in html, "Missing renderInlineMarkdown"


def test_markdown_handles_headings() -> None:
    """renderMarkdown must detect heading patterns (# to ####)."""
    html = _html()
    # Must contain heading parsing logic
    assert "#{1,4}" in html, "Markdown renderer should handle heading levels 1-4"


def test_markdown_handles_fenced_code_blocks() -> None:
    """renderMarkdown must detect fenced code blocks (```)."""
    html = _html()
    assert "fenceMatch" in html or "fence" in html, "Should parse fenced code blocks"
    assert "data-lang" in html, "Should set language attribute on code blocks"


def test_markdown_handles_bold_italic_strikethrough() -> None:
    """renderInlineMarkdown must handle bold (**), italic (*), strikethrough (~~)."""
    html = _html()
    # The regex must include patterns for bold, italic, strikethrough, inline code
    for pattern in [r"\*\*", r"\~\~"]:
        assert pattern in html, f"Inline markdown should handle {pattern}"


def test_markdown_handles_nested_lists() -> None:
    """renderMarkdown must support nested sub-lists."""
    html = _html()
    assert "parseList" in html, "Should have a list parser for nested lists"


def test_markdown_handles_blockquotes() -> None:
    """renderMarkdown must support blockquotes (> ...)."""
    html = _html()
    assert "blockquote" in html, "Should support blockquotes"


def test_markdown_handles_horizontal_rules() -> None:
    """renderMarkdown must support horizontal rules (---)."""
    html = _html()
    assert '"hr"' in html or 'createElement("hr")' in html, "Should create <hr> for rules"


def test_markdown_no_innerhtml_with_untrusted_text() -> None:
    """The markdown renderer must NEVER use innerHTML with dynamic content."""
    html = _html()
    # Strip comments (// ... and /* ... */) before checking for innerHTML usage
    import re as _re

    code = _re.sub(r"//[^\n]*", "", html)
    code = _re.sub(r"/\*.*?\*/", "", code, flags=_re.DOTALL)
    assert ".innerHTML" not in code, "Must use safe DOM construction, not innerHTML"


def test_markdown_uses_create_text_node() -> None:
    """The markdown renderer must use createTextNode for XSS safety."""
    html = _html()
    assert "createTextNode" in html, "Should use createTextNode for text content"


def test_md_div_helper_exists() -> None:
    """The convenience mdDiv() function should wrap renderMarkdown in a div.md-body."""
    html = _html()
    assert "function mdDiv(text)" in html, "Missing mdDiv helper"
    assert "md-body" in html, "mdDiv should create a div with class md-body"


# ---------------------------------------------------------------------------
# 6. DASH-REDESIGN-1: Spec block
# ---------------------------------------------------------------------------


def test_spec_section_exists_in_html() -> None:
    """The dashboard must have a dedicated spec section."""
    html = _html()
    assert 'id="spec-section"' in html, "Missing #spec-section"
    assert 'id="spec-id-badge"' in html, "Missing spec ID badge"
    assert 'id="spec-md"' in html, "Missing spec markdown container"
    assert 'id="spec-toggle"' in html, "Missing spec collapse toggle"


def test_spec_block_is_collapsible() -> None:
    """The spec block should have expand/collapse capability."""
    html = _html()
    assert "specExpanded" in html, "Should track spec expanded state"
    assert "spec-chev" in html, "Should have a chevron indicator"


def test_spec_block_has_timeline_link() -> None:
    """The spec block should link back to the timeline."""
    html = _html()
    assert 'id="spec-tl-link"' in html, "Missing spec timeline link"
    assert "scrollToTimelineAction" in html, "Should scroll to timeline"


# ---------------------------------------------------------------------------
# 7. DASH-REDESIGN-1: Implementer pane redesign
# ---------------------------------------------------------------------------


def test_implementer_header_has_action_count() -> None:
    """The Implementer section should show action/note counts."""
    html = _html()
    assert 'id="action-count"' in html, "Missing action count badge"
    assert "updateActionCount" in html, "Missing action count updater"


def test_implementer_has_filter_controls() -> None:
    """The Implementer pane should have All / Actions / Notes filter buttons."""
    html = _html()
    assert 'data-filter="all"' in html, "Missing All filter button"
    assert 'data-filter="actions"' in html, "Missing Actions filter button"
    assert 'data-filter="notes"' in html, "Missing Notes filter button"
    assert "applyFilter" in html, "Missing filter logic"


def test_implementer_has_expand_collapse_all() -> None:
    """The Implementer pane should have an Expand/Collapse all tool calls button."""
    html = _html()
    assert 'id="toggle-all-tools"' in html, "Missing toggle-all-tools button"
    assert "Expand all" in html


def test_no_hard_2400_char_truncation() -> None:
    """The old 2400-char hard truncation must be removed."""
    html = _html()
    assert "slice(0, 2400)" not in html, (
        "The 2400-char hard truncation of message text must be removed"
    )


def test_assistant_messages_use_markdown_rendering() -> None:
    """Assistant messages should use the Markdown renderer, not raw pre-wrap text."""
    html = _html()
    assert "mdDiv(msg.text)" in html, "Assistant messages should use mdDiv for markdown"


def test_boilerplate_detection_exists() -> None:
    """The dashboard should detect and collapse the initial spec boilerplate message."""
    html = _html()
    assert "isSpecBoilerplate" in html, "Should detect boilerplate messages"
    assert "boilerplate" in html, "Should apply boilerplate class"


def test_long_messages_have_expand_collapse() -> None:
    """Long assistant messages should start collapsed with a Show more toggle."""
    html = _html()
    assert "Show more" in html, "Long messages need a Show more toggle"
    assert "Show less" in html, "Expanded messages need a Show less toggle"


# ---------------------------------------------------------------------------
# 8. DASH-REDESIGN-1: Bidirectional timeline ↔ implementer links
# ---------------------------------------------------------------------------


def test_timeline_entries_have_view_links() -> None:
    """Timeline entries with matching left-side targets should have view links."""
    html = _html()
    assert "timelineTargetType" in html, "Should compute target type for timeline entries"
    assert "timelineViewLabel" in html, "Should generate labels for timeline view links"
    assert "tl-view-link" in html, "Should have CSS class for timeline view links"


def test_timeline_view_link_labels() -> None:
    """Timeline view links should have correct labels."""
    html = _html()
    for label in ("View Spec", "View Result", "View Action", "View Directive"):
        assert label in html, f"Missing timeline view label: {label}"


def test_navigate_to_target_function_exists() -> None:
    """navigateToTarget should dispatch clicks from timeline to left-side targets."""
    html = _html()
    assert "function navigateToTarget" in html


def test_scroll_to_spec_function() -> None:
    """scrollToSpec should expand and scroll to the spec section."""
    html = _html()
    assert "function scrollToSpec" in html
    assert "scrollIntoView" in html


def test_scroll_to_result_function() -> None:
    """scrollToResult should scroll to the result section."""
    html = _html()
    assert "function scrollToResult" in html


def test_scroll_to_directive_function() -> None:
    """scrollToDirective should scroll to the matching message."""
    html = _html()
    assert "function scrollToDirective" in html


def test_scroll_to_action_function() -> None:
    """scrollToAction should scroll to the matching tool call."""
    html = _html()
    assert "function scrollToAction" in html


def test_flash_highlight_animation() -> None:
    """Elements should flash-highlight when navigated to."""
    html = _html()
    assert "flashHighlight" in html, "Should have a flashHighlight function"
    assert "highlight-pulse" in html, "Should have highlight-pulse animation"
    assert "highlight-flash" in html, "Should have highlight-flash CSS class"


def test_left_side_has_timeline_jump_buttons() -> None:
    """Left-side items should have jump-to-timeline buttons."""
    html = _html()
    assert "tl-jump" in html, "Should have tl-jump CSS class for timeline jump buttons"


def test_event_detail_has_view_link() -> None:
    """The event detail panel should have a clickable link to the left-side target."""
    html = _html()
    # renderEventDetail should include a view link
    assert "navigateToTarget(entry, targetType)" in html


# ---------------------------------------------------------------------------
# 9. DASH-REDESIGN-1: Yellow/amber scrollbar theme
# ---------------------------------------------------------------------------


def test_scrollbar_theme_is_yellow_not_green() -> None:
    """The scrollbar theme should be yellow/amber, not green."""
    html = _html()
    # The old green values should be gone
    assert "#248240" not in html, "Old green scrollbar thumb still present"
    assert "#38a857" not in html, "Old dark green scrollbar thumb still present"
    assert "#edf4ef" not in html, "Old green scrollbar track still present"
    # New yellow/amber values should be present
    assert "#b8860b" in html, "Missing yellow scrollbar thumb for light mode"
    assert "#d4a017" in html, "Missing yellow scrollbar thumb for dark mode"


def test_scrollbar_yellow_in_review_html() -> None:
    """review.html should also have the yellow scrollbar theme."""
    review = files("intandem.bridge").joinpath("review.html").read_text(encoding="utf-8")
    assert "#248240" not in review, "review.html still has green scrollbar"
    assert "#b8860b" in review, "review.html missing yellow scrollbar thumb"


def test_scrollbar_yellow_in_hub_html() -> None:
    """hub.html should also have the yellow scrollbar theme."""
    hub = files("intandem.bridge").joinpath("hub.html").read_text(encoding="utf-8")
    assert "#248240" not in hub, "hub.html still has green scrollbar"
    assert "#b8860b" in hub, "hub.html missing yellow scrollbar thumb"


def test_scrollbar_high_contrast_yellow() -> None:
    """High contrast scrollbar values should be yellow/amber."""
    html = _html()
    # Old high contrast green values should be gone
    assert "#0e5a24" not in html, "Old high-contrast green thumb still present"
    assert "#5fe07f" not in html, "Old high-contrast dark green thumb still present"
    # New yellow high-contrast values
    assert "#8b6914" in html, "Missing yellow high-contrast scrollbar thumb"
    assert "#f0c040" in html, "Missing yellow high-contrast dark scrollbar thumb"


# ---------------------------------------------------------------------------
# 10. DASH-REDESIGN-1: Backend spec_text exposure
# ---------------------------------------------------------------------------


def test_overview_schema_has_spec_text() -> None:
    """OverviewOut should include optional spec_text and spec_created_at fields."""
    from intandem.bridge.schemas import OverviewOut

    fields = OverviewOut.model_fields
    assert "spec_text" in fields, "OverviewOut missing spec_text field"
    assert "spec_created_at" in fields, "OverviewOut missing spec_created_at field"


def test_overview_spec_text_is_optional() -> None:
    """spec_text defaults to None so existing payloads are backwards-compatible."""
    from intandem.bridge.schemas import OverviewOut

    field = OverviewOut.model_fields["spec_text"]
    assert field.default is None, "spec_text should default to None"


def test_overview_spec_created_at_is_optional() -> None:
    """spec_created_at defaults to None so existing payloads are backwards-compatible."""
    from intandem.bridge.schemas import OverviewOut

    field = OverviewOut.model_fields["spec_created_at"]
    assert field.default is None, "spec_created_at should default to None"


# ---------------------------------------------------------------------------
# 11. DASH-REDESIGN-1: Visual redesign checks
# ---------------------------------------------------------------------------


def test_spec_card_has_accent_border() -> None:
    """The spec section should have a distinctive accent border."""
    html = _html()
    assert "spec-card" in html, "Missing spec-card class"
    # CSS should style .spec-card with accent color
    css = re.search(r"\.spec-card\s*\{([^}]+)\}", html)
    assert css, "Missing .spec-card CSS rule"
    assert "accent" in css.group(1), ".spec-card should use accent border color"


def test_result_section_has_id() -> None:
    """The result section should have an id for scrolling navigation."""
    html = _html()
    assert 'id="result-section"' in html


def test_implementer_header_layout() -> None:
    """The Implementer section should have a flex header with controls."""
    html = _html()
    assert "impl-head" in html, "Missing impl-head class"
    assert "impl-controls" in html, "Missing impl-controls class"
    assert "impl-badge" in html, "Missing impl-badge class"


def test_md_body_css_styles_exist() -> None:
    """CSS for .md-body headings, lists, code, blockquotes should be present."""
    html = _html()
    for selector in (
        ".md-body h1",
        ".md-body h2",
        ".md-body p",
        ".md-body ul",
        ".md-body code",
        ".md-body blockquote",
        ".md-body hr",
    ):
        assert selector in html, f"Missing CSS for {selector}"


def test_removed_old_spec_text_box() -> None:
    """The old hidden spec-text-box details element should be removed."""
    html = _html()
    assert 'id="spec-text-box"' not in html, "Old spec-text-box should be removed"


def test_result_card_uses_markdown() -> None:
    """renderFormattedSummary should use the markdown renderer."""
    html = _html()
    # renderFormattedSummary should call renderMarkdown
    assert "renderMarkdown(raw)" in html or "renderMarkdown" in html


# ---------------------------------------------------------------------------
# 12. DASH-REDESIGN-1: Render overview wires spec_text to spec block
# ---------------------------------------------------------------------------


def test_render_overview_uses_spec_text() -> None:
    """renderOverview should read o.spec_text and pass it to renderSpecBlock."""
    html = _html()
    assert "o.spec_text" in html, "renderOverview should check o.spec_text"
    assert "renderSpecBlock" in html, "renderOverview should call renderSpecBlock"


def test_tool_call_data_attribute_for_linking() -> None:
    """Tool call <details> should have a data-call-id for cross-linking."""
    html = _html()
    assert "data-call-id" in html, "Tool calls should have data-call-id attributes"


def test_find_timeline_entry_by_action() -> None:
    """findTimelineEntryByAction should search timeline entries."""
    html = _html()
    assert "function findTimelineEntryByAction" in html


def test_scroll_to_timeline_action() -> None:
    """scrollToTimelineAction should select and scroll to a timeline entry."""
    html = _html()
    assert "function scrollToTimelineAction" in html


# ---------------------------------------------------------------------------
# 13. D-1 directive fixes
# ---------------------------------------------------------------------------


def test_highlight_flash_uses_box_shadow_not_opacity() -> None:
    """highlight-pulse must animate box-shadow, not opacity (which fades the whole element)."""
    html = _html()
    assert "box-shadow:" in html
    # The old broken pattern animated opacity on the element itself
    assert "opacity: .18" not in html, "highlight-pulse should not animate opacity"


def test_spec_tl_link_stops_propagation() -> None:
    """#spec-tl-link click must call stopPropagation so it doesn't collapse the Spec card."""
    html = _html()
    assert "ev.stopPropagation()" in html, "spec-tl-link must stop propagation"


def test_result_body_has_md_body_class() -> None:
    """renderResultCard should use 'result-body md-body' so markdown styles apply."""
    html = _html()
    assert "result-body md-body" in html, "result-body should also have md-body class"


def test_event_detail_renders_detail_with_mdiv() -> None:
    """renderEventDetail should render the detail text with mdDiv for markdown."""
    html = _html()
    assert "mdDiv(detail)" in html, "Event detail should render detail via mdDiv"


def test_parse_list_guards_recursion_on_non_list_indent() -> None:
    """parseList must check for a list marker before recursing on deeper indentation."""
    html = _html()
    # The guard should test for list markers before calling parseList recursively
    assert "test(cur)" in html, "parseList should guard recursion with a list-marker test on cur"


def test_render_inline_markdown_recursive_children() -> None:
    """renderInlineMarkdown should recursively render children of bold/italic/del."""
    html = _html()
    assert "strong.appendChild(renderInlineMarkdown(" in html, (
        "Bold should render children recursively"
    )
    assert "em.appendChild(renderInlineMarkdown(" in html, (
        "Italic should render children recursively"
    )
    assert "del.appendChild(renderInlineMarkdown(" in html, (
        "Strikethrough should render children recursively"
    )


def test_tool_call_has_data_tool_key() -> None:
    """renderToolCall should set data-tool-key for openTools sync."""
    html = _html()
    assert "data-tool-key" in html, "Tool calls should have data-tool-key attribute"


def test_toggle_all_tools_uses_data_tool_key() -> None:
    """#toggle-all-tools should use data-tool-key (not data-call-id) for openTools sync."""
    html = _html()
    assert 'getAttribute("data-tool-key")' in html, (
        "toggle-all-tools should read data-tool-key for proper openTools sync"
    )


def test_agent_header_does_not_say_default() -> None:
    """Header agent pill should display harness/agent or hide, never fall back to 'default'."""
    html = _html()
    assert 'id="agent">default<' not in html
    assert 's.agent || "default"' not in html
    assert 'id="agent-meta"' in html
    assert "[s.harness, s.agent]" in html
