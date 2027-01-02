'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-30
Purpose: Pin the phone-only collapsible header of the im_web page.

The header is one row on a desktop and two rows on a phone. On a phone the
session filter and the Ledger button move into #header-details, which the
toggle opens; the desktop layout must keep the same flex row, so the details
group is `display: contents` outside the mobile media query.
'''

import im_web_page
from im_web_page_harness import probe


def test_the_header_toggle_is_a_real_button_with_an_expanded_state():
    """The toggle is a button that names the group it controls."""
    document = im_web_page.render_page()

    assert '<header id="header">' in document
    assert 'id="header-toggle"' in document
    assert 'type="button"' in document
    assert 'aria-expanded="false"' in document
    assert 'aria-controls="header-details"' in document
    assert 'aria-label="Show header details"' in document
    assert 'id="header-details"' in document


def test_the_header_details_group_holds_the_session_filter_and_the_ledger_button():
    """The session filter and the Ledger button live inside #header-details."""
    document = im_web_page.render_page()
    start = document.index('<div id="header-details">')
    end = document.index("</div></header>", start)
    details = document[start:end]

    assert 'id="session-filter"' in details
    assert 'id="session-clear"' in details
    assert 'id="ledger-toggle"' in details


def test_the_header_starts_collapsed_and_the_toggle_opens_and_closes_it():
    """A tap flips the header class, the aria-expanded state and the label."""
    result = probe(
        """
  var toggle = elements["header-toggle"];
  var header = elements["header"];
  __imweb.setHeaderOpen(false);
  var before = {
    className: header.className,
    expanded: toggle.getAttribute("aria-expanded"),
    label: toggle.getAttribute("aria-label"),
    glyph: toggle.textContent
  };
  toggle.dispatch("click");
  var opened = {
    className: header.className,
    expanded: toggle.getAttribute("aria-expanded"),
    label: toggle.getAttribute("aria-label"),
    glyph: toggle.textContent
  };
  toggle.dispatch("click");
  var closed = {
    className: header.className,
    expanded: toggle.getAttribute("aria-expanded"),
    label: toggle.getAttribute("aria-label"),
    glyph: toggle.textContent
  };
  process.stdout.write(JSON.stringify({ before: before, opened: opened, closed: closed }));
"""
    )

    assert result["before"]["className"] == ""
    assert result["before"]["expanded"] == "false"
    assert result["before"]["label"] == "Show header details"
    assert result["before"]["glyph"] == "▾"
    assert result["opened"]["className"] == "open"
    assert result["opened"]["expanded"] == "true"
    assert result["opened"]["label"] == "Hide header details"
    assert result["opened"]["glyph"] == "▴"
    assert result["closed"]["className"] == ""
    assert result["closed"]["expanded"] == "false"
    assert result["closed"]["label"] == "Show header details"
    assert result["closed"]["glyph"] == "▾"


def test_the_collapse_is_gated_on_the_mobile_media_query():
    """The desktop keeps `display: contents`; only the phone hides the details."""
    document = im_web_page.render_page()
    style = document[document.index("<style>") + len("<style>"):document.index("</style>")]
    media_start = style.index("@media (max-width: 800px)")
    desktop = style[:media_start]
    mobile = style[media_start:]

    assert "#header-details { display: contents; }" in desktop
    assert "#header-toggle { display: none; }" in desktop
    assert "#header-details { display: none; }" in mobile
    assert "header.open #header-details" in mobile
    assert "#header-toggle {" in mobile


def test_the_header_details_group_holds_the_destination_selector():
    """The destination selector lives inside #header-details with the session filter."""
    document = im_web_page.render_page()
    start = document.index('<div id="header-details">')
    end = document.index("</div></header>", start)
    details = document[start:end]

    assert 'id="destination-filter"' in details
