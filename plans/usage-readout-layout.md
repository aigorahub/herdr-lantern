---
type: Explanation
title: "Split readouts and service table"
description: "Describe the split readout layout and service table."
generated: { by: codex/gpt-6.1-terra, at: "2026-12-19T18:52:46Z" }
---

# Split readouts and service table

This follow on change replaces the three tab layout from version 0.17.0.
The development tab stays as one pane. Lantern Home uses three panes in one
product tab. Chat fills the left half. Plan Usage fills the top right.
Field Status fills the bottom right. The right column starts with a 60/40
height split. Later opens preserve existing sizes and chat focus.

Setup moves only exact readout watchers or recorded idle readout shells.
It preserves each watcher during a move. Unrelated panes and agents receive
no input. Saved ownership, server identity, and shell checks still apply. Setup waits for shells before layout repair.
It uses pane move with --no-focus through a temporary owned tab.
The second move closes that empty tab. Native same tab moves do not reorder
panes. The native swap command changes focus. Pending move records support
recovery after a lost response.
A lost split response must not cause another split on retry. A lost move
response can recover the exact running watcher. A failed setup does not stop
chat startup.

Plan Usage shows one logical row per service. Each row contains all verified
allowance windows, reset times, credits, and data age. Multiple verified
accounts keep separate values within that row. Unknown scopes stay visible.
Collection still checks provider and account identity. Display grouping does
not combine balances or assign measured values to unknown accounts.

The table has aligned Service, Left, and Reset columns. Narrow panes use a
combined allowance and reset column. Compact allowance bars help compare
short limit labels. Text shows all percentages and error states. Terminal
watch output uses warning colors. NO_COLOR disables color. Snapshot output
stays plain. The display omits agents and tab counts.

Tests cover startup, reuse, stopped watchers, closed readouts, migration,
uncertain responses, identity checks, account distinctions, unknown scopes,
color output, and narrow widths. The full smoke and team suites run before
review. Independent reviewers inspect the final commit. The follow on PR
stays open until the user approves a merge.

Both watchers use a terminal viewport. It keeps titles visible in small panes.
Up/Down and Page Up/Page Down scroll. Home and End select the first or last
page. Press q to exit. Terminal settings and cursor state restore on exit.
