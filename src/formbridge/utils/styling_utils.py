"""Shared utilities for field styling indicators (* and _)."""

RESET_BUTTON_SYMBOL = "↺"
RESET_BUTTON_TOOLTIP = "Reset to inherited/default value"


def get_field_indicators(state, field_id, param_name):
    """Returns (has_star, has_underline) for a field."""
    path = f"{field_id}.{param_name}" if field_id else param_name
    return (path in state.dirty_fields, path in state.signature_diff_fields)


def update_reset_button_styling(button, state, field_id, field_name):
    """Apply compact reset button styling (* and _) from state indicators.

    Every option keeps its own visible compact reset button; ``*`` marks unsaved
    changes and underline marks a local override relative to its reset target.
    """
    has_star, has_underline = get_field_indicators(state, field_id, field_name)

    text = f"*{RESET_BUTTON_SYMBOL}" if has_star else RESET_BUTTON_SYMBOL
    button.setText(text)

    # Apply underline via font (doesn't affect stylesheet)
    font = button.font()
    font.setUnderline(has_underline)
    button.setFont(font)
